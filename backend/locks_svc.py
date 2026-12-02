"""争用锁：机次结批、卷盘裁切、配组锁定互斥。

ropeyard-03：占位键「检定发运互斥」——同一卷盘的正式破断检定与
正式裁切发运共用 reel-ship 互斥键；落败会话只留发运争用痕，
正式发运位禁再落。
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from backend import audit_svc
from backend.db import row_dict, rows_dict
from backend.rules import RuleError


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def acquire(conn: sqlite3.Connection, lock_key: str, holder: str, reason: str) -> dict:
    existing = conn.execute("SELECT * FROM yard_locks WHERE lock_key=?", (lock_key,)).fetchone()
    if existing:
        row = row_dict(existing)
        if row and row["holder"] != holder:
            # 争用痕先行落库并提交：即使外层事务回滚，落败事实仍可审计
            audit_svc.write(
                conn,
                holder,
                "lock_contention",
                lock_key,
                f"reason={reason} blocked_by={row['holder']}",
            )
            conn.commit()
            raise RuleError(f"锁被占用: {lock_key} / {row['holder']}")
        return row  # type: ignore[return-value]
    conn.execute(
        "INSERT INTO yard_locks(lock_key,holder,reason,created_at) VALUES(?,?,?,?)",
        (lock_key, holder, reason, _now()),
    )
    return row_dict(conn.execute("SELECT * FROM yard_locks WHERE lock_key=?", (lock_key,)).fetchone())  # type: ignore[return-value]


def release(conn: sqlite3.Connection, lock_key: str, holder: str) -> None:
    row = conn.execute("SELECT * FROM yard_locks WHERE lock_key=?", (lock_key,)).fetchone()
    if not row:
        return
    if row["holder"] != holder:
        raise RuleError("无权释放他人锁")
    conn.execute("DELETE FROM yard_locks WHERE lock_key=?", (lock_key,))


def list_locks(conn: sqlite3.Connection) -> list[dict]:
    return rows_dict(conn.execute("SELECT * FROM yard_locks ORDER BY id").fetchall())


def run_lock_key(run_id: int) -> str:
    return f"twist-run:{run_id}"


def reel_lock_key(reel_id: int) -> str:
    return f"reel-cut:{reel_id}"


def reel_ship_lock_key(reel_id: int) -> str:
    """占位键「检定发运互斥」：正式检定与正式裁切发运共用。"""
    return f"reel-ship:{reel_id}"


def lot_lock_key(lot_id: int) -> str:
    return f"yarn-lot:{lot_id}"
