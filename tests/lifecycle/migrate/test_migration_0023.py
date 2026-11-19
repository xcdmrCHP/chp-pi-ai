"""0023 迁移（P0.5 运行账本 + `rooms.uuid`）的生命周期测试。

本迁移建 7 张账本表，并给 `rooms` 加不可变 `uuid`。本文件钉住六件事：

1. **空库一次到位**：跑完整迁移链就有全部表与 `rooms.uuid`；
2. **升级路径**：先到 0022、插入存量房间与业务数据，再升 0023，存量行不丢且补上 uuid；
3. **`rooms.uuid` 逐行不同**：回填用 `randomblob()` 逐行求值，写成同一个值就失去
   "身份标识"的意义（所有房间共用一个 uuid 等于没有标识）；
4. **同一作用域只能有一条 ACTIVE**：这是防"一个 Agent 挂两个当前会话"的结构约束；
5. **换代与归档仍然可行**：旧代归档后新代可插入，说明约束是部分唯一索引而不是
   把作用域本身设成唯一（后者会让换代直接失败）；
6. **`scope_id` 不能用 NULL 代替空串**：SQLite 唯一索引不比较 NULL，用 NULL 表达
   "Agent 级作用域"会让同一 Agent 无限插入重复 ACTIVE 而约束毫无察觉。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

import db

MIGRATIONS_DIR = Path(__file__).resolve().parents[3] / "assets/migrate"
MIGRATION_0023 = "0023_pi_run_ledger.sql"

#: 本迁移应建出的账本表；顺序无关，只用于集合比对。
LEDGER_TABLES = {
    "pi_sessions",
    "task_attempts",
    "task_runs",
    "agent_run_leases",
    "tool_invocations",
    "task_effects",
    "run_events",
}


def _migrate_up_to_0022(db_path: Path) -> None:
    """迁移到 0022 为止（`up_to` 是前缀开区间，23 表示 < 0023）。"""
    db.migrate_database(db_path, migrations_dir=MIGRATIONS_DIR, up_to="23")


def _tables(db_path: Path) -> set[str]:
    with sqlite3.connect(str(db_path)) as conn:
        return {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }


def _columns(db_path: Path, table: str) -> dict[str, bool]:
    """{列名: 是否 NOT NULL}。"""
    with sqlite3.connect(str(db_path)) as conn:
        return {
            row[1]: bool(row[3])
            for row in conn.execute(f"PRAGMA table_info({table})")
        }


def _indexes(db_path: Path, table: str) -> set[str]:
    with sqlite3.connect(str(db_path)) as conn:
        return {
            row[1]
            for row in conn.execute(f"PRAGMA index_list('{table}')")
            if row[1]
        }


def _insert_room(conn: sqlite3.Connection, name: str, team_id: int = 1) -> int:
    """插入一个房间；uuid 由迁移回填，这里刻意不传。"""
    cursor = conn.execute(
        "INSERT INTO rooms (team_id, name, type, updated_at) VALUES (?, ?, 'GROUP', datetime('now'))",
        (team_id, name),
    )
    return int(cursor.lastrowid or 0)


def test_fresh_database_has_all_ledger_tables(tmp_path: Path) -> None:
    """空库跑完整迁移链：7 张账本表与 rooms.uuid 都直接存在。"""
    db_path = tmp_path / "test.db"

    db.migrate_database(db_path, migrations_dir=MIGRATIONS_DIR)

    assert LEDGER_TABLES <= _tables(db_path)
    assert "uuid" in _columns(db_path, "rooms")


def test_upgrade_backfills_room_uuid_without_touching_existing_rows(tmp_path: Path) -> None:
    """存量库升级：房间数据不变，uuid 逐行补齐且互不相同。"""
    db_path = tmp_path / "test.db"
    _migrate_up_to_0022(db_path)
    assert "uuid" not in _columns(db_path, "rooms"), "0022 及以前不该有 uuid 列"

    with sqlite3.connect(str(db_path)) as conn:
        alpha = _insert_room(conn, "alpha")
        beta = _insert_room(conn, "beta")
        before = list(conn.execute("SELECT id, team_id, name, type FROM rooms ORDER BY id"))

    applied = db.migrate_database(db_path, migrations_dir=MIGRATIONS_DIR)

    assert MIGRATION_0023 in applied
    with sqlite3.connect(str(db_path)) as conn:
        after = list(conn.execute("SELECT id, team_id, name, type FROM rooms ORDER BY id"))
        uuids = dict(conn.execute("SELECT id, uuid FROM rooms"))

    assert after == before, "回填 uuid 不该改动房间的其它列"
    assert set(uuids) == {alpha, beta}
    assert all(uuid for uuid in uuids.values()), "存量房间必须都被回填"
    assert len(set(uuids.values())) == 2, "每个房间必须拿到不同的 uuid，否则标识无意义"


def test_room_uuid_is_unique_when_present(tmp_path: Path) -> None:
    """`rooms.uuid` 部分唯一索引生效；NULL 仍可并存（回填前的兼容窗口）。

    注意：迁移只回填**存量**房间，新建房间的 uuid 由 `gtRoomManager.save_room` 生成。
    这里用显式值模拟"已生成 uuid 的房间"，因为迁移本身不负责新行默认值。
    """
    db_path = tmp_path / "test.db"
    db.migrate_database(db_path, migrations_dir=MIGRATIONS_DIR)

    with sqlite3.connect(str(db_path)) as conn:
        alpha = _insert_room(conn, "alpha")
        _insert_room(conn, "beta")
        conn.execute("UPDATE rooms SET uuid='11111111-1111-4111-8111-111111111111' WHERE id=?", (alpha,))
        taken = conn.execute("SELECT uuid FROM rooms WHERE name='alpha'").fetchone()[0]
        assert taken is not None

        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO rooms (team_id, name, type, uuid, updated_at)"
                " VALUES (1, 'gamma', 'GROUP', ?, datetime('now'))",
                (taken,),
            )
        # NULL 不参与唯一：preset 导入等尚未生成 uuid 的路径不会被索引挡住。
        conn.execute(
            "INSERT INTO rooms (team_id, name, type, uuid, updated_at)"
            " VALUES (1, 'delta', 'GROUP', NULL, datetime('now'))"
        )


def test_only_one_active_session_per_scope(tmp_path: Path) -> None:
    """同一作用域同时只能有一条 ACTIVE；第二条直接违反约束。"""
    db_path = tmp_path / "test.db"
    db.migrate_database(db_path, migrations_dir=MIGRATIONS_DIR)

    with sqlite3.connect(str(db_path)) as conn:
        conn.execute(
            "INSERT INTO pi_sessions (session_ref, team_id, agent_id, scope_type, scope_id)"
            " VALUES ('pisess-a', 1, 7, 'AGENT', '')"
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO pi_sessions (session_ref, team_id, agent_id, scope_type, scope_id)"
                " VALUES ('pisess-b', 1, 7, 'AGENT', '')"
            )


def test_generation_switch_requires_archiving_previous_one(tmp_path: Path) -> None:
    """换代：旧代归档后可插入新代，且同一代次不能重复。"""
    db_path = tmp_path / "test.db"
    db.migrate_database(db_path, migrations_dir=MIGRATIONS_DIR)

    with sqlite3.connect(str(db_path)) as conn:
        old_id = int(
            conn.execute(
                "INSERT INTO pi_sessions (session_ref, team_id, agent_id, scope_type, scope_id)"
                " VALUES ('pisess-a', 1, 7, 'AGENT', '')"
            ).lastrowid or 0
        )
        conn.execute("UPDATE pi_sessions SET status='ARCHIVED' WHERE id=?", (old_id,))
        conn.execute(
            "INSERT INTO pi_sessions (session_ref, team_id, agent_id, scope_type, scope_id, generation, parent_session_id)"
            " VALUES ('pisess-b', 1, 7, 'AGENT', '', 1, ?)",
            (old_id,),
        )
        # 同一代次重复插入必须失败：否则"第 N 代"不再唯一，血缘也就无从判断。
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO pi_sessions (session_ref, team_id, agent_id, scope_type, scope_id, generation)"
                " VALUES ('pisess-c', 1, 7, 'AGENT', '', 1)"
            )
        active = conn.execute("SELECT COUNT(*) FROM pi_sessions WHERE status='ACTIVE'").fetchone()[0]

    assert active == 1


def test_scope_id_rejects_null(tmp_path: Path) -> None:
    """`scope_id` 不能为 NULL。

    Agent 级作用域用空串而不是 NULL：SQLite 的唯一索引不比较 NULL，
    一旦允许 NULL，同一 Agent 就能插入任意多条"当前会话"，部分唯一索引完全失效。
    """
    db_path = tmp_path / "test.db"
    db.migrate_database(db_path, migrations_dir=MIGRATIONS_DIR)

    assert _columns(db_path, "pi_sessions")["scope_id"] is True
    with sqlite3.connect(str(db_path)) as conn:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO pi_sessions (session_ref, team_id, agent_id, scope_type, scope_id)"
                " VALUES ('pisess-a', 1, 7, 'AGENT', NULL)"
            )


def test_run_and_tool_invocation_uniqueness(tmp_path: Path) -> None:
    """运行与工具调用的幂等键：`run_id` 唯一、`(job, attempt)` 唯一、`(run, call)` 唯一。"""
    db_path = tmp_path / "test.db"
    db.migrate_database(db_path, migrations_dir=MIGRATIONS_DIR)

    with sqlite3.connect(str(db_path)) as conn:
        conn.execute(
            "INSERT INTO task_runs (run_id, job_id, agent_id, team_id, job_attempt_no)"
            " VALUES ('job-1-a1', 1, 7, 1, 1)"
        )
        with pytest.raises(sqlite3.IntegrityError):
            # 同一个 job attempt 不允许有第二个 run：1:N 必须先定义触发语义。
            conn.execute(
                "INSERT INTO task_runs (run_id, job_id, agent_id, team_id, job_attempt_no)"
                " VALUES ('job-1-a1-other', 1, 7, 1, 1)"
            )

        conn.execute(
            "INSERT INTO tool_invocations (run_id, tool_call_id, tool_name)"
            " VALUES ('job-1-a1', 'call-1', 'send_chat_msg')"
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO tool_invocations (run_id, tool_call_id, tool_name)"
                " VALUES ('job-1-a1', 'call-1', 'send_chat_msg')"
            )


def test_0023_is_idempotent_when_already_recorded(tmp_path: Path) -> None:
    """已记账后再跑是空操作；不会因重复建表/重复加列报错。"""
    db_path = tmp_path / "test.db"
    db.migrate_database(db_path, migrations_dir=MIGRATIONS_DIR)

    applied = db.migrate_database(db_path, migrations_dir=MIGRATIONS_DIR)

    assert applied == []
    with sqlite3.connect(str(db_path)) as conn:
        recorded = [
            row[0]
            for row in conn.execute("SELECT name FROM _migrations WHERE name LIKE '0023%'")
        ]
    assert recorded == [MIGRATION_0023]
