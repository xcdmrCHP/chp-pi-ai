"""验证 0030 建立集成批次与条目表，并保留既有数据。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import db

MIGRATIONS_DIR = Path(__file__).resolve().parents[3] / "assets/migrate"
MIGRATION_0030 = "0030_integration_batches.sql"


def _tables(conn: sqlite3.Connection) -> set[str]:
    """库内表名集合。"""
    return {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _indexes(conn: sqlite3.Connection, table: str) -> set[str]:
    """表上的索引名集合。"""
    return {row[1] for row in conn.execute(f"PRAGMA index_list('{table}')")}


def test_creates_tables_and_indexes(tmp_path: Path) -> None:
    """新表与去重索引存在：同批次同任务同仓库只能有一条。"""
    db_path = tmp_path / "fresh.db"
    db.migrate_database(db_path, migrations_dir=MIGRATIONS_DIR)

    with sqlite3.connect(str(db_path)) as conn:
        tables = _tables(conn)
        assert {"integration_batches", "integration_items"} <= tables
        assert "idx_integration_items_batch_task_repo" in _indexes(conn, "integration_items")

        conn.execute(
            "INSERT INTO integration_batches (project_id, status, target_branch, created_at, updated_at) "
            "VALUES (1, 'PENDING', 'integration/p/b1', datetime('now'), datetime('now'))"
        )
        base = (
            "INSERT INTO integration_items (batch_id, task_id, repository_id, source_branch, target_branch, "
            "created_at, updated_at) VALUES (1, 2, 3, 'chp/task-2', 'integration/p/b1', datetime('now'), datetime('now'))"
        )
        conn.execute(base)
        try:
            conn.execute(base)
        except sqlite3.IntegrityError:
            pass
        else:  # pragma: no cover
            raise AssertionError("(batch_id, task_id, repository_id) 应唯一")


def test_upgrade_after_0029_keeps_locks(tmp_path: Path) -> None:
    """从 0029 升级：既有锁表数据保留，新表出现。"""
    db_path = tmp_path / "upgrade.db"
    applied_before = db.migrate_database(db_path, migrations_dir=MIGRATIONS_DIR, up_to="30")
    assert "0029_repository_locks.sql" in applied_before
    assert MIGRATION_0030 not in applied_before

    with sqlite3.connect(str(db_path)) as conn:
        assert "integration_batches" not in _tables(conn)
        conn.execute(
            "INSERT INTO repository_locks (repository_id, owner, expires_at) "
            "VALUES (7, 'h:1', datetime('now', '+600 seconds'))"
        )

    applied = db.migrate_database(db_path, migrations_dir=MIGRATIONS_DIR)
    assert MIGRATION_0030 in applied
    with sqlite3.connect(str(db_path)) as conn:
        assert "integration_batches" in _tables(conn)
        assert conn.execute("SELECT owner FROM repository_locks WHERE repository_id=7").fetchone() == ("h:1",)
