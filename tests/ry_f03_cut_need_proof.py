"""ropeyard-03 失败测甲：无合格正式破断检，禁止正式发运与余长扣减。

钉「无合格正式检禁裁切发运扣余长」——写口服（cutship 服务）。
路径甲口径：合格正式检联查与正式发运写入必须在同一互斥事务内，
未过则正式发运区与余长同败，零脏增。
"""
from __future__ import annotations

import os
import tempfile

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db_file = tmp_path / "f03_cut.db"
    monkeypatch.setenv("ROPEYARD_DB", str(db_file))
    import app as app_mod
    from backend.db import bootstrap

    monkeypatch.setattr(app_mod, "_conn", None)
    bootstrap()
    with TestClient(app_mod.app) as c:
        yield c
    monkeypatch.setattr(app_mod, "_conn", None)


def _headers(client: TestClient) -> dict:
    r = client.post("/api/login", json={"username": "foreman", "password": "rope-demo"})
    assert r.status_code == 200, r.text
    return {"X-Token": r.json()["token"]}


def _formal_cut_count(client: TestClient, reel_id: int) -> int:
    r = client.get("/api/cut/desk", headers=_headers(client))
    assert r.status_code == 200
    return sum(1 for o in r.json()["data"]["formal"] if int(o["reel_id"]) == reel_id)


def _residual(client: TestClient, reel_id: int) -> float:
    r = client.get("/api/reels", headers=_headers(client))
    assert r.status_code == 200
    for item in r.json()["items"]:
        if int(item["id"]) == reel_id:
            return float(item["residual_m"])
    raise AssertionError("卷盘不存在")


def test_no_proof_formal_cut_rejected_zero_dirty(client):
    """reel 2 无任何破断检：正式发运必须 400，发运区与余长零脏增。"""
    h = _headers(client)
    reel_id = 2
    residual_before = _residual(client, reel_id)
    cuts_before = _formal_cut_count(client, reel_id)

    r = client.post(
        "/api/cut/orders",
        headers=h,
        json={
            "order_code": "CUT-F03-NOPROOF",
            "reel_id": reel_id,
            "cut_m": 50,
            "dest": "事故复现仓",
            "mode": "formal",
        },
    )
    assert r.status_code == 400, r.text
    assert "检定" in r.json()["error"]

    # 同次验收：正式发运位零增、余长零扣
    assert _formal_cut_count(client, reel_id) == cuts_before
    assert _residual(client, reel_id) == residual_before


def test_shadow_proof_cannot_unlock_formal_cut(client):
    """只有影子检定（未升正）时，正式发运同样禁止。"""
    h = _headers(client)
    reel_id = 2
    r = client.post(
        "/api/proof/tests",
        headers=h,
        json={
            "test_code": "PRF-F03-SHADOW-ONLY",
            "reel_id": reel_id,
            "break_kn": 45,
            "elongation_pct": 10,
            "mode": "shadow",
        },
    )
    assert r.status_code == 200, r.text

    residual_before = _residual(client, reel_id)
    r = client.post(
        "/api/cut/orders",
        headers=h,
        json={
            "order_code": "CUT-F03-SHADOW-PROOF",
            "reel_id": reel_id,
            "cut_m": 30,
            "dest": "事故复现仓",
            "mode": "formal",
        },
    )
    assert r.status_code == 400, r.text
    assert "检定" in r.json()["error"]
    assert _residual(client, reel_id) == residual_before


def test_unqualified_formal_proof_blocks_formal_cut(client):
    """正式检定判不合格：禁止正式发运，余长不动，锁不残留。"""
    from backend import cutship_svc, reel_svc
    from backend.db import connect
    from backend.rules import RuleError

    conn = connect()
    # 直接插一笔不合格正式检定到 reel 2（其机次 1 已结批；同卷盘无正式检）
    conn.execute(
        "INSERT INTO proof_tests(test_code,reel_id,run_id,break_kn,elongation_pct,grade,status,is_shadow,created_at,operator) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        ("PRF-F03-BADGRADE", 2, 1, 10.0, 30.0, "不合格", "正式", 0, "2026-12-02T00:00:00Z", "foreman"),
    )
    conn.commit()
    residual_before = float(reel_svc.get_reel(conn, 2)["residual_m"])
    with pytest.raises(RuleError):
        cutship_svc.create_formal(conn, "CUT-F03-BADGRADE", 2, 20.0, "事故仓", "foreman")
    assert float(reel_svc.get_reel(conn, 2)["residual_m"]) == residual_before
    stuck = conn.execute(
        "SELECT COUNT(*) c FROM yard_locks WHERE lock_key=?", ("reel-ship:2",)
    ).fetchone()["c"]
    assert stuck == 0
    conn.close()


def test_proof_check_inside_cut_mutex_window(client):
    """TOCTOU 钉：合格联查必须在卷盘互斥锁取得之后进行。

    模拟并发会话持锁：若合格联查仍在锁外，会先报检定类错误；
    正确实现应先被互斥锁挡回（锁争用），证明检查点已移入锁内事务。
    """
    from backend import cutship_svc, locks_svc
    from backend.db import connect
    from backend.rules import RuleError

    conn = connect()
    key = locks_svc.reel_ship_lock_key(2)
    locks_svc.acquire(conn, key, "racer-other", "并发检定占位")
    conn.commit()

    probe = connect()
    with pytest.raises(RuleError) as ei:
        cutship_svc.create_formal(probe, "CUT-F03-LOCKED", 2, 10.0, "争用仓", "racer-cut")
    # 必须先撞互斥锁，而不是先做锁外检合格联查
    assert "锁" in str(ei.value)
    probe.close()
    locks_svc.release(conn, key, "racer-other")
    conn.commit()
    conn.close()
