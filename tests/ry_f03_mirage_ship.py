"""ropeyard-03 失败测乙：裁切发运页不得把缺检映成可发假绿。

钉发运页服务（cutship desk/eligibility 视图）——与写口服分属不同见红点：
写口假绿在 cutship_svc.create_formal，发运页假绿在 desk 资格视图，
两处必须分别见红、分别修，禁止同构一个判断糊弄。
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ROPEYARD_DB", str(tmp_path / "f03_mirage.db"))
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


def _eligibility(client: TestClient) -> dict[int, dict]:
    r = client.get("/api/cut/eligibility", headers=_headers(client))
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    return {int(x["reel_id"]): x for x in items}


def test_desk_exposes_per_reel_ship_eligibility(client):
    """desk 必须带每卷盘发运资格，前端不得自行臆造绿灯。"""
    r = client.get("/api/cut/desk", headers=_headers(client))
    assert r.status_code == 200
    data = r.json()["data"]
    assert "eligibility" in data
    by_reel = {int(x["reel_id"]): x for x in data["eligibility"]}
    reels = client.get("/api/reels", headers=_headers(client)).json()["items"]
    for reel in reels:
        assert int(reel["id"]) in by_reel


def test_reel_without_formal_proof_is_red_not_green(client):
    """reel 2 无检定：可发运必须为假，并给出缺检理由（禁止假绿）。"""
    view = _eligibility(client)
    row = view[2]
    assert row["can_ship_formal"] is False
    assert row["has_formal_proof"] is False
    assert "检定" in row["reason"]
    # 余长与合格章同屏：资格行必须同时携带余长，避免错位只亮章
    assert "residual_m" in row


def test_shadow_only_proof_stays_red(client):
    """影子草案不是合格章：只有影子检的卷盘仍须红灯。"""
    h = _headers(client)
    r = client.post(
        "/api/proof/tests",
        headers=h,
        json={
            "test_code": "PRF-F03-MIRAGE-SHADOW",
            "reel_id": 4,
            "break_kn": 44,
            "elongation_pct": 11,
            "mode": "shadow",
        },
    )
    assert r.status_code == 200, r.text
    row = _eligibility(client)[4]
    assert row["can_ship_formal"] is False
    assert row["has_formal_proof"] is False
    assert "检定" in row["reason"]


def test_qualified_reel_is_green_with_badge_fields(client):
    """reel 1 有合格正式检：绿灯，且合格章与余长字段同屏齐备。"""
    row = _eligibility(client)[1]
    assert row["can_ship_formal"] is True
    assert row["has_formal_proof"] is True
    assert row["grade"] in {"特级", "一级", "合格"}
    assert float(row["residual_m"]) >= 0
    assert row["reason"] == ""


def test_bad_grade_formal_proof_is_red(client):
    """不合格正式检亮红章，不得进入可发绿区。"""
    from backend.db import connect

    conn = connect()
    conn.execute(
        "INSERT INTO proof_tests(test_code,reel_id,run_id,break_kn,elongation_pct,grade,status,is_shadow,created_at,operator) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        ("PRF-F03-MIRAGE-BAD", 2, 1, 8.0, 40.0, "不合格", "正式", 0, "2026-12-02T01:00:00Z", "foreman"),
    )
    conn.commit()
    conn.close()
    row = _eligibility(client)[2]
    assert row["has_formal_proof"] is True
    assert row["can_ship_formal"] is False
    assert row["grade"] == "不合格"
    assert "不合格" in row["reason"]
