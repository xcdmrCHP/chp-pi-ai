"""验证 0025 仅补查询索引，保留已有任务效果及其业务身份约束。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

import db

# 使用真实迁移链验证部署升级，避免手写建表掩盖索引遗漏。
MIGRATIONS_DIR = Path(__file__).resolve().parents[3] / "assets/migrate"
# 精确核对迁移记账，防止索引存在却遗漏版本记录。
MIGRATION_0025 = "0025_task_effect_status_index.sql"
# 使用约定名称读取 SQLite 索引元数据，验证部署结构而非模型声明。
INDEX_NAME = "idx_task_effects_task_status"


def _index_columns(conn: sqlite3.Connection) -> list[str]:
    """核对实际索引的列顺序，避免误建单列索引也通过测试。"""
    return [row[2] for row in conn.execute(f"PRAGMA index_info('{INDEX_NAME}')")]


def test_upgrade_preserves_existing_effect_and_unique_identity(tmp_path: Path) -> None:
    """模拟已有任务效果的 0024 库，保证加索引不丢数据或削弱业务身份。"""
    db_path = tmp_path / "upgrade.db"
    # up_to 使用开区间，25 保证插入存量数据时尚未执行本次迁移。
    applied_before = db.migrate_database(
        db_path, migrations_dir=MIGRATIONS_DIR, up_to="25"
    )
    assert "0024_reconciliation_resolution.sql" in applied_before
    assert MIGRATION_0025 not in applied_before

    with sqlite3.connect(str(db_path)) as conn:
        assert _index_columns(conn) == []
        # 保留非默认状态与核查证据，避免仅比较行数漏掉数据被重写。
        conn.execute(
            "INSERT INTO task_effects (task_id, effect_key, first_invocation_id, "
            "effect_status, verified_at, reconciliation_note, created_at, updated_at) "
            "VALUES (25, 'v1:state:25:review', 7, 'UNKNOWN', NULL, '等待确认', "
            "'2026-01-01 10:00:00', '2026-01-01 10:01:00')"
        )
        before = list(conn.execute("SELECT * FROM task_effects ORDER BY id"))

    # 只升级到 0025：后续迁移（0026）会给同一张表加列，"SELECT *" 的行形状不再可比。
    applied = db.migrate_database(db_path, migrations_dir=MIGRATIONS_DIR, up_to="26")

    assert MIGRATION_0025 in applied
    with sqlite3.connect(str(db_path)) as conn:
        assert _index_columns(conn) == ["task_id", "effect_status"]
        assert list(conn.execute("SELECT * FROM task_effects ORDER BY id")) == before
        assert list(conn.execute(
            "SELECT name FROM _migrations WHERE name = ?", (MIGRATION_0025,)
        )) == [(MIGRATION_0025,)]
        # 同一任务同一业务意图仍须唯一，查询索引不能替代原有唯一约束。
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO task_effects (task_id, effect_key) "
                "VALUES (25, 'v1:state:25:review')"
            )

    # 再次启动不应产生待执行迁移，也不应改动已有迁移历史和业务数据。
    with sqlite3.connect(str(db_path)) as conn:
        ledger_before = list(conn.execute("SELECT * FROM _migrations ORDER BY id"))
    assert db.migrate_database(db_path, migrations_dir=MIGRATIONS_DIR, up_to="26") == []
    with sqlite3.connect(str(db_path)) as conn:
        assert list(conn.execute("SELECT * FROM _migrations ORDER BY id")) == ledger_before
        assert list(conn.execute("SELECT * FROM task_effects ORDER BY id")) == before
        assert _index_columns(conn) == ["task_id", "effect_status"]


def test_fresh_database_has_task_status_index(tmp_path: Path) -> None:
    """确保全新安装与存量升级得到相同的索引结构。"""
    db_path = tmp_path / "fresh.db"

    # 只升级到 0025：后续迁移（0026）会给同一张表加列，"SELECT *" 的行形状不再可比。
    applied = db.migrate_database(db_path, migrations_dir=MIGRATIONS_DIR, up_to="26")

    assert MIGRATION_0025 in applied
    with sqlite3.connect(str(db_path)) as conn:
        assert _index_columns(conn) == ["task_id", "effect_status"]


def test_index_sql_can_be_repeated_without_migration_ledger(tmp_path: Path) -> None:
    """直接重放 SQL，验证中断重试的幂等性不只依赖迁移记账跳过机制。"""
    db_path = tmp_path / "repeat.db"
    db.migrate_database(db_path, migrations_dir=MIGRATIONS_DIR, up_to="25")
    sql = (MIGRATIONS_DIR / MIGRATION_0025).read_text(encoding="utf-8")

    with sqlite3.connect(str(db_path)) as conn:
        conn.executescript(sql)
        conn.executescript(sql)
        assert _index_columns(conn) == ["task_id", "effect_status"]
        assert list(conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index' AND name = ?",
            (INDEX_NAME,),
        )) == [(INDEX_NAME,)]
