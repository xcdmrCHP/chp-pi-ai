"""钉住 0024 的可空审计列、无损升级与迁移记账幂等性。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import db

# 使用仓库真实迁移链，避免测试建表绕过升级兼容问题。
MIGRATIONS_DIR = Path(__file__).resolve().parents[3] / "assets/migrate"
# 用精确文件名核对记账，防止只验证列却漏掉迁移重复执行。
MIGRATION_0024 = "0024_reconciliation_resolution.sql"
# 历史运行没有人工核查记录，四列都必须兼容 NULL。
RECONCILIATION_COLUMNS = {
    "reconciliation_resolution",
    "reconciliation_note",
    "reconciled_by",
    "reconciled_at",
}


def _columns(db_path: Path) -> dict[str, bool]:
    """同时保留列名和非空约束，防止升级悄悄改变旧列的兼容性。"""
    with sqlite3.connect(str(db_path)) as conn:
        return {
            row[1]: bool(row[3])
            for row in conn.execute("PRAGMA table_info(task_runs)")
        }


def test_fresh_database_has_nullable_reconciliation_columns(tmp_path: Path) -> None:
    """防止全新部署漏跑 0024，或把无核查记录的历史语义误设为非空。"""
    db_path = tmp_path / "test.db"

    applied = db.migrate_database(db_path, migrations_dir=MIGRATIONS_DIR)

    assert MIGRATION_0024 in applied
    columns = _columns(db_path)
    assert RECONCILIATION_COLUMNS <= columns.keys()
    assert all(columns[name] is False for name in RECONCILIATION_COLUMNS)


def test_upgrade_preserves_existing_run_and_initializes_audit_to_null(tmp_path: Path) -> None:
    """防止升级丢失原运行的任一列、数据或唯一索引，或伪造已核查记录。"""
    db_path = tmp_path / "test.db"
    # up_to 是前缀开区间，24 保证存量行确实由 0023 的表结构接收。
    applied_before = db.migrate_database(db_path, migrations_dir=MIGRATIONS_DIR, up_to="24")
    assert "0023_pi_run_ledger.sql" in applied_before
    assert MIGRATION_0024 not in applied_before
    before_columns = _columns(db_path)
    assert RECONCILIATION_COLUMNS.isdisjoint(before_columns)

    with sqlite3.connect(str(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        # 显式给出唯一的 job/attempt，并填充可空业务列，防止只保住主键也能过关。
        conn.execute(
            "INSERT INTO task_runs ("
            "run_id, job_id, task_attempt_id, agent_id, team_id, session_id, job_attempt_no, "
            "status, lease_epoch, room_id, room_uuid, room_key_snapshot, message_range, "
            "model_snapshot_json, config_version, error_category, started_at, finished_at, "
            "created_at, updated_at) VALUES ("
            "'job-24-a1', 24, 3, 7, 1, 4, 1, 'NEEDS_RECONCILIATION', 8, 5, "
            "'room-uuid-24', '核查房间@测试团队', '10:12', '{\"model\":\"test-model\"}', "
            "'config-24', 'effect_unknown', '2026-01-01 10:00:00', "
            "'2026-01-01 10:01:00', '2026-01-01 09:59:00', '2026-01-01 10:01:00')"
        )
        before = [dict(row) for row in conn.execute("SELECT * FROM task_runs ORDER BY id")]
        before_indexes = list(conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='index' AND tbl_name='task_runs' ORDER BY name"
        ))

    applied = db.migrate_database(db_path, migrations_dir=MIGRATIONS_DIR, up_to="25")

    assert applied == [MIGRATION_0024]
    after_columns = _columns(db_path)
    assert after_columns.keys() == before_columns.keys() | RECONCILIATION_COLUMNS
    assert {name: after_columns[name] for name in before_columns} == before_columns
    assert all(after_columns[name] is False for name in RECONCILIATION_COLUMNS)
    with sqlite3.connect(str(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        after = [dict(row) for row in conn.execute("SELECT * FROM task_runs ORDER BY id")]
        after_indexes = list(conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='index' AND tbl_name='task_runs' ORDER BY name"
        ))

    assert after == [{**before[0], **dict.fromkeys(RECONCILIATION_COLUMNS)}]
    assert after_indexes == before_indexes


def test_0024_is_idempotent_when_already_recorded(tmp_path: Path) -> None:
    """防止重复启动因重复加列失败，或重复记账篡改已有迁移历史。"""
    db_path = tmp_path / "test.db"
    db.migrate_database(db_path, migrations_dir=MIGRATIONS_DIR)
    before_columns = _columns(db_path)
    with sqlite3.connect(str(db_path)) as conn:
        before_ledger = list(conn.execute("SELECT * FROM _migrations ORDER BY id"))

    applied = db.migrate_database(db_path, migrations_dir=MIGRATIONS_DIR)

    assert applied == []
    assert _columns(db_path) == before_columns
    with sqlite3.connect(str(db_path)) as conn:
        after_ledger = list(conn.execute("SELECT * FROM _migrations ORDER BY id"))
        recorded = list(conn.execute("SELECT name FROM _migrations WHERE name LIKE '0024%'"))
    assert after_ledger == before_ledger
    assert recorded == [(MIGRATION_0024,)]
