"""ropeyard-03 争用失败测：占位键「检定发运互斥」。

两笔并行（一笔正式破断检定、一笔正式裁切发运）不得皆成；
落败会话只留发运争用痕（审计），正式发运位禁再落。
"""
from __future__ import annotations

import threading

import pytest

from backend import audit_svc, cutship_svc, locks_svc, proof_svc, reel_svc, twist_svc  # noqa: E402
from backend.db import bootstrap, connect  # noqa: E402
from backend.rules import RuleError  # noqa: E402


@pytest.fixture()
def conn(tmp_path, monkeypatch):
    monkeypatch.setenv("ROPEYARD_DB", str(tmp_path / "f03_race.db"))
    bootstrap()
    c = connect()
    # 让机次 2 达到可结批：补第二笔读数并结批，reel 4 成为检定/裁切竞态目标
    twist_svc.add_reading(c, 2, 10.9, 111.0, "foreman")
    twist_svc.close_run(c, 2, "foreman")
    c.commit()
    return c


def _mutex_key(reel_id: int) -> str:
    """占位键「检定发运互斥」：检定与裁切必须共用同一把卷盘锁。"""
    return locks_svc.reel_ship_lock_key(reel_id)


def test_mutex_key_is_shared_between_proof_and_cut(conn):
    """锁争用服务必须暴露检定/发运共用的占位键，两边锁键一致。"""
    reel_id = 4
    assert _mutex_key(reel_id) == f"reel-ship:{reel_id}"
    # 正式检定路径也必须引用这把卷盘互斥占位键
    assert hasattr(proof_svc, "REEL_SHIP_MUTEX")
    assert proof_svc.REEL_SHIP_MUTEX in _mutex_key(reel_id)


def test_parallel_proof_and_cut_cannot_both_win(conn):
    """并行两笔：正式检定 + 正式裁切，禁止皆成。

    确定性构造：一方先裸占互斥键并挂起在屏障上，另一方抢锁必须落败；
    再反向一次。任一方向皆成即验收失败。
    """
    reel_id = 4

    # 方向一：裁切持锁，正式检定落败，正式检定位零增
    entered = threading.Event()
    release = threading.Event()
    errors: list[Exception] = []

    def cutter_hold() -> None:
        c = connect()
        try:
            c.execute(
                "INSERT INTO yard_locks(lock_key,holder,reason,created_at) VALUES(?,?,?,?)",
                (_mutex_key(reel_id), "racer-cut", "正式裁切发运", "2026-12-02T02:00:00Z"),
            )
            c.commit()
            entered.set()
            release.wait(timeout=10)
        except Exception as e:  # noqa: BLE001
            errors.append(e)
            c.rollback()
        finally:
            c.close()

    th = threading.Thread(target=cutter_hold)
    th.start()
    assert entered.wait(timeout=5)

    prover = connect()
    proofs_before = prover.execute(
        "SELECT COUNT(*) AS n FROM proof_tests WHERE reel_id=? AND is_shadow=0", (reel_id,)
    ).fetchone()["n"]
    with pytest.raises(RuleError) as ei:
        proof_svc.create_formal(prover, "PRF-RACE-F03-A", reel_id, 45.0, 10.0, "racer-proof")
    assert "锁" in str(ei.value)
    prover.rollback()
    proofs_after = prover.execute(
        "SELECT COUNT(*) AS n FROM proof_tests WHERE reel_id=? AND is_shadow=0", (reel_id,)
    ).fetchone()["n"]
    assert proofs_after == proofs_before
    prover.close()

    release.set()
    th.join(timeout=10)
    assert errors == []
    cleanup = connect()
    cleanup.execute("DELETE FROM yard_locks WHERE lock_key=?", (_mutex_key(reel_id),))
    cleanup.commit()
    cleanup.close()

    # 方向二：检定持锁，正式裁切落败，正式发运位与余长零脏增
    entered2 = threading.Event()
    release2 = threading.Event()
    errors2: list[Exception] = []

    def prover_hold() -> None:
        c = connect()
        try:
            c.execute(
                "INSERT INTO yard_locks(lock_key,holder,reason,created_at) VALUES(?,?,?,?)",
                (_mutex_key(reel_id), "racer-proof2", "正式破断检定", "2026-12-02T03:00:00Z"),
            )
            c.commit()
            entered2.set()
            release2.wait(timeout=10)
        except Exception as e:  # noqa: BLE001
            errors2.append(e)
            c.rollback()
        finally:
            c.close()

    th2 = threading.Thread(target=prover_hold)
    th2.start()
    assert entered2.wait(timeout=5)

    cutter2 = connect()
    before_residual = float(reel_svc.get_reel(cutter2, reel_id)["residual_m"])
    cuts_before = cutter2.execute(
        "SELECT COUNT(*) AS n FROM cut_orders WHERE reel_id=? AND is_shadow=0", (reel_id,)
    ).fetchone()["n"]
    with pytest.raises(RuleError):
        cutship_svc.create_formal(cutter2, "CUT-RACE-F03-B", reel_id, 80.0, "争用仓", "racer-cut2")
    cutter2.rollback()
    cuts_after = cutter2.execute(
        "SELECT COUNT(*) AS n FROM cut_orders WHERE reel_id=? AND is_shadow=0", (reel_id,)
    ).fetchone()["n"]
    assert cuts_after == cuts_before
    assert float(reel_svc.get_reel(cutter2, reel_id)["residual_m"]) == before_residual
    cutter2.close()

    release2.set()
    th2.join(timeout=10)
    assert errors2 == []
    cleanup2 = connect()
    cleanup2.execute("DELETE FROM yard_locks WHERE lock_key=?", (_mutex_key(reel_id),))
    cleanup2.commit()
    cleanup2.close()

    # 互斥期内两笔皆未成：卷盘 4 仍无正式检定、无正式发运
    c = connect()
    formal_proofs = c.execute(
        "SELECT COUNT(*) AS n FROM proof_tests WHERE reel_id=? AND is_shadow=0", (reel_id,)
    ).fetchone()["n"]
    formal_cuts = c.execute(
        "SELECT COUNT(*) AS n FROM cut_orders WHERE reel_id=? AND is_shadow=0", (reel_id,)
    ).fetchone()["n"]
    assert formal_proofs == 0
    assert formal_cuts == 0
    c.close()


def test_loser_leaves_contention_trace_only(conn):
    """落败会话留发运争用痕（审计 lock_contention），且不留正式发运位。"""
    reel_id = 3
    holder = connect()
    locks_svc.acquire(holder, _mutex_key(reel_id), "holder", "占锁")
    holder.commit()

    loser = connect()
    cuts_before = loser.execute(
        "SELECT COUNT(*) AS n FROM cut_orders WHERE reel_id=? AND is_shadow=0", (reel_id,)
    ).fetchone()["n"]
    with pytest.raises(RuleError):
        cutship_svc.create_formal(loser, "CUT-RACE-TRACE", reel_id, 10.0, "争用仓", "racer-loser")
    cuts_after = loser.execute(
        "SELECT COUNT(*) AS n FROM cut_orders WHERE reel_id=? AND is_shadow=0", (reel_id,)
    ).fetchone()["n"]
    assert cuts_after == cuts_before

    traces = audit_svc.search(loser, action="lock_contention")
    assert any("racer-loser" in t["actor"] for t in traces), "落败会话必须留发运争用痕"
    loser.close()
    locks_svc.release(holder, _mutex_key(reel_id), "holder")
    holder.commit()
    holder.close()
