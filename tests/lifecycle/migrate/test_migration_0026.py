"""验证 0026 为 task_effects 补充业务身份与核查证据列。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import db

# 使用真实迁移链验证部署升级，避免手写建表掩盖列/索引遗漏。
MIGRATIONS_DIR = Path(__file__).resolve().parents[3] / "assets/migrate"
# 精确核对迁移记账，防止列已存在却没有版本记录。
MIGRATION_0026 = "0026_task_effect_identity.sql"
# 0026 新增的列；顺序与 SQL 保持一致，便于断言"全部加上了"。
NEW_COLUMNS = ("status_version", "from_status", "to_status", "run_id", "reconciled_by", "reconciled_at")


def _columns(conn: sqlite3.Connection, table: str) -> list[str]:
    """读取真实列名，验证的是部署结构而不是模型声明。"""
    return [row[1] for row in conn.execute(f"PRAGMA table_info('{table}')")]


def _index_names(conn: sqlite3.Connection, table: str) -> list[str]:
    """读取表上的索引名，确认升级没有丢约束。"""
    return [row[1] for row in conn.execute(f"PRAGMA index_list('{table}')")]


def test_upgrade_adds_identity_columns_and_preserves_constraints(tmp_path: Path) -> None:
    """从 0025 有数据的库升级：新增列可空、数据与两个索引都保留。"""
    db_path = tmp_path / "upgrade.db"
    # up_to 用开区间：26 表示跑到 0025 为止，本轮迁移尚未执行。
    applied_before = db.migrate_database(db_path, migrations_dir=MIGRATIONS_DIR, up_to="26")
    assert "0025_task_effect_status_index.sql" in applied_before
    assert MIGRATION_0026 not in applied_before

    with sqlite3.connect(str(db_path)) as conn:
        assert "status_version" not in _columns(conn, "task_effects")
        # 存量行只带旧字段，验证升级不会因为新列 NOT NULL 而失败。
        conn.execute(
            "INSERT INTO task_effects (task_id, effect_key, effect_status, created_at, updated_at) "
            "VALUES (1, 'notify:room-12:msg-88', 'SUCCEEDED', datetime('now'), datetime('now'))"
        )

    applied = db.migrate_database(db_path, migrations_dir=MIGRATIONS_DIR)
    assert MIGRATION_0026 in applied

    with sqlite3.connect(str(db_path)) as conn:
        columns = _columns(conn, "task_effects")
        for name in NEW_COLUMNS:
            assert name in columns, f"缺少列 {name}"
        row = conn.execute(
            "SELECT effect_key, effect_status, status_version, reconciled_at FROM task_effects"
        ).fetchone()
        assert row is not None
        assert row[0] == "notify:room-12:msg-88"
        assert row[1] == "SUCCEEDED"
        # 历史行没有业务身份：必须是 NULL（未记录），不能伪造 0 或空串。
        assert row[2] is None and row[3] is None

        indexes = _index_names(conn, "task_effects")
        assert "idx_task_effects_task_key" in indexes, "唯一效果键约束不能丢"
        assert "idx_task_effects_task_status" in indexes, "0025 的状态查询索引不能丢"


def test_new_columns_default_to_null_without_backfill(tmp_path: Path) -> None:
    """升级后再插入的行默认为 NULL：这些信息只能由业务写入，迁移不得猜值。"""
    db_path = tmp_path / "fresh.db"
    db.migrate_database(db_path, migrations_dir=MIGRATIONS_DIR)

    with sqlite3.connect(str(db_path)) as conn:
        conn.execute(
            "INSERT INTO task_effects (task_id, effect_key, effect_status, created_at, updated_at) "
            "VALUES (2, 'v1:2:0:TODO->IN_PROGRESS', 'PENDING', datetime('now'), datetime('now'))"
        )
        row = conn.execute(
            "SELECT status_version, from_status, to_status, run_id, reconciled_by, reconciled_at "
            "FROM task_effects WHERE task_id = 2"
        ).fetchone()
        assert row == (None, None, None, None, None, None)


def test_unique_effect_key_still_rejects_duplicates(tmp_path: Path) -> None:
    """唯一键语义不变：同一 (task, effect_key) 只能有一行，幂等仍由数据库兜底。"""
    db_path = tmp_path / "unique.db"
    db.migrate_database(db_path, migrations_dir=MIGRATIONS_DIR)

    with sqlite3.connect(str(db_path)) as conn:
        base = (
            "INSERT INTO task_effects (task_id, effect_key, effect_status, created_at, updated_at) "
            "VALUES (3, 'v1:3:0:TODO->IN_PROGRESS', 'PENDING', datetime('now'), datetime('now'))"
        )
        conn.execute(base)
        try:
            conn.execute(base.replace("'PENDING'", "'SUCCEEDED'"))
        except sqlite3.IntegrityError:
            pass
        else:  # pragma: no cover - 约束失效时直接失败
            raise AssertionError("同一 (task_id, effect_key) 不应允许两条记录")
        count = conn.execute("SELECT COUNT(*) FROM task_effects WHERE task_id = 3").fetchone()[0]
        assert count == 1
