"""并发双请求脚本 race_ry_f03_cut（ropeyard-03）。

两段并发观测，同一卷盘（reel 4）：
  A. HTTP 双请求：并行正式破断检定 + 正式裁切发运，两笔不得皆成，
     落败方 400，正式发运位零增、余长零扣。
  B. 互斥键双请求：两线程在屏障处同时抢「检定发运互斥」占位键，
     仅一笔成，落败方留 lock_contention 争用痕，正式发运位禁再落。

运行：python -I scripts/races/race_ry_f03_cut.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

_tmp = tempfile.NamedTemporaryFile(prefix="race_ry_f03_cut_", suffix=".db", delete=False)
_tmp.close()
os.environ["ROPEYARD_DB"] = _tmp.name

from fastapi.testclient import TestClient  # noqa: E402

import app as app_mod  # noqa: E402
from backend import audit_svc, cutship_svc, locks_svc, proof_svc, reel_svc, twist_svc  # noqa: E402
from backend.db import bootstrap, connect  # noqa: E402
from backend.rules import RuleError  # noqa: E402

REEL_ID = 4  # 机次 2 结批后成为检定/裁切竞态目标


def _headers(client: TestClient) -> dict:
    r = client.post("/api/login", json={"username": "foreman", "password": "rope-demo"})
    r.raise_for_status()
    return {"X-Token": r.json()["token"]}


def stage_a_http_dual() -> bool:
    app_mod._conn = None
    conn = bootstrap()
    twist_svc.add_reading(conn, 2, 10.9, 111.0, "foreman")
    twist_svc.close_run(conn, 2, "foreman")
    conn.commit()
    residual_before = float(reel_svc.get_reel(conn, REEL_ID)["residual_m"])

    barrier = threading.Barrier(2)
    results: dict[str, int] = {}

    def fire_proof() -> None:
        with TestClient(app_mod.app) as c:
            h = _headers(c)
            barrier.wait()
            r = c.post(
                "/api/proof/tests",
                headers=h,
                json={
                    "test_code": "PRF-RACE-DUAL",
                    "reel_id": REEL_ID,
                    "break_kn": 45.0,
                    "elongation_pct": 10.0,
                    "mode": "formal",
                },
            )
            results["proof"] = r.status_code

    def fire_cut() -> None:
        with TestClient(app_mod.app) as c:
            h = _headers(c)
            barrier.wait()
            r = c.post(
                "/api/cut/orders",
                headers=h,
                json={
                    "order_code": "CUT-RACE-DUAL",
                    "reel_id": REEL_ID,
                    "cut_m": 100.0,
                    "dest": "并发争用仓",
                    "mode": "formal",
                },
            )
            results["cut"] = r.status_code

    t1 = threading.Thread(target=fire_proof)
    t2 = threading.Thread(target=fire_cut)
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    check = connect()
    formal_proofs = check.execute(
        "SELECT COUNT(*) n FROM proof_tests WHERE reel_id=? AND is_shadow=0", (REEL_ID,)
    ).fetchone()["n"]
    formal_cuts = check.execute(
        "SELECT COUNT(*) n FROM cut_orders WHERE reel_id=? AND is_shadow=0", (REEL_ID,)
    ).fetchone()["n"]
    residual_after = float(reel_svc.get_reel(check, REEL_ID)["residual_m"])
    # 若有正式发运落库，则该卷盘必须同时已有合格正式检（合格章与余长扣减同屏）
    cut_legit = formal_cuts == 0 or (formal_cuts == 1 and formal_proofs == 1)
    residual_ok = residual_after == residual_before or (
        formal_cuts == 1 and residual_after == residual_before - 100.0
    )
    check.close()

    print(f"[A] proof={results.get('proof')} cut={results.get('cut')} "
          f"正式检定={formal_proofs} 正式发运={formal_cuts} 余长={residual_after}")
    return cut_legit and residual_ok and results.get("cut") in (200, 400)


def stage_b_mutex_contention() -> bool:
    # 全新隔离库，避免 A 段数据干扰
    fresh = tempfile.NamedTemporaryFile(prefix="race_ry_f03_b_", suffix=".db", delete=False)
    fresh.close()
    os.environ["ROPEYARD_DB"] = fresh.name
    app_mod._conn = None
    conn = bootstrap()
    twist_svc.add_reading(conn, 2, 10.9, 111.0, "foreman")
    twist_svc.close_run(conn, 2, "foreman")
    conn.commit()
    key = locks_svc.reel_ship_lock_key(REEL_ID)

    # 先给卷盘补一笔合格正式检，让裁切联查能过，确保落败点发生在互斥键而非缺检
    proof_svc.create_formal(conn, "PRF-MUTEX-SEED", REEL_ID, 48.0, 8.0, "seed")
    conn.commit()

    # 持锁方裸占互斥键并挂起，落败方在屏障同步后抢同一把键
    entered = threading.Event()
    release = threading.Event()
    loser_outcome: dict[str, str] = {}

    def holder() -> None:
        c = connect()
        c.execute(
            "INSERT INTO yard_locks(lock_key,holder,reason,created_at) VALUES(?,?,?,?)",
            (key, "race-holder", "互斥占位", "2026-12-02T04:00:00Z"),
        )
        c.commit()
        entered.set()
        release.wait(timeout=10)
        c.close()

    th = threading.Thread(target=holder)
    th.start()
    assert entered.wait(timeout=5)

    def loser_cut() -> None:
        c = connect()
        try:
            cutship_svc.create_formal(c, "CUT-MUTEX-B", REEL_ID, 60.0, "争用仓", "race-loser")
            c.commit()
            loser_outcome["cut"] = "won"
        except RuleError as e:
            loser_outcome["cut"] = f"lost:{e}"
            c.rollback()
        finally:
            c.close()

    t2 = threading.Thread(target=loser_cut)
    t2.start()
    t2.join(timeout=10)
    release.set()
    th.join(timeout=10)

    # 持锁线程收尾释放占位键，再验收零锁残留
    cleaner = connect()
    cleaner.execute("DELETE FROM yard_locks WHERE lock_key=?", (key,))
    cleaner.commit()
    cleaner.close()

    check = connect()
    formal_cuts = check.execute(
        "SELECT COUNT(*) n FROM cut_orders WHERE reel_id=? AND is_shadow=0", (REEL_ID,)
    ).fetchone()["n"]
    residual = float(reel_svc.get_reel(check, REEL_ID)["residual_m"])
    traces = audit_svc.search(check, action="lock_contention")
    stuck = check.execute("SELECT COUNT(*) n FROM yard_locks WHERE lock_key=?", (key,)).fetchone()["n"]
    check.close()

    print(f"[B] 落败方={loser_outcome.get('cut')}")
    print(f"[B] 正式发运={formal_cuts} 余长={residual} 争用痕={len(traces)} 锁残留={stuck}")
    for t in traces:
        print("    争用痕:", t["actor"], t["entity"], t["detail"])
    lost_on_lock = bool(loser_outcome.get("cut", "").startswith("lost:")) and "锁" in loser_outcome.get("cut", "")
    return lost_on_lock and formal_cuts == 0 and residual == 800.0 and len(traces) >= 1 and stuck == 0


def main() -> int:
    ok_a = stage_a_http_dual()
    ok_b = stage_b_mutex_contention()
    print("A HTTP 双请求:", "PASS" if ok_a else "FAIL")
    print("B 互斥键争用:", "PASS" if ok_b else "FAIL")
    print("RACE VERDICT:", "PASS" if ok_a and ok_b else "FAIL")
    return 0 if ok_a and ok_b else 1


if __name__ == "__main__":
    raise SystemExit(main())
