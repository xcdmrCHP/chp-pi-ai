"""验证 0029 建立仓库锁表。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import db

MIGRATIONS_DIR = Path(__file__).resolve().parents[3] / "assets/migrate"
MIGRATION_0029 = "0029_repository_locks.sql"


def _tables(conn: sqlite3.Connection) -> set[str]:
    """库内表名集合。"""
    return {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def test_creates_table_with_pk(tmp_path: Path) -> None:
    """新表存在，repository_id 是主键：一个仓库只能有一把锁。"""
    db_path = tmp_path / "fresh.db"
    db.migrate_database(db_path, migrations_dir=MIGRATIONS_DIR)

    with sqlite3.connect(str(db_path)) as conn:
        assert "repository_locks" in _tables(conn)
        pk_cols = [row[1] for row in conn.execute("PRAGMA table_info('repository_locks')") if row[5] == 1]
        assert pk_cols == ["repository_id"]

        conn.execute(
            "INSERT INTO repository_locks (repository_id, owner, expires_at) "
            "VALUES (1, 'h:1', datetime('now', '+600 seconds'))"
        )
        try:
            conn.execute(
                "INSERT INTO repository_locks (repository_id, owner, expires_at) "
                "VALUES (1, 'h:2', datetime('now', '+600 seconds'))"
            )
        except sqlite3.IntegrityError:
            pass
        else:  # pragma: no cover
            raise AssertionError("repository_id 主键应拒绝第二把锁")


def test_upgrade_after_0028_keeps_data(tmp_path: Path) -> None:
    """从 0028 升级：worktree 数据保留，新表出现。"""
    db_path = tmp_path / "upgrade.db"
    applied_before = db.migrate_database(db_path, migrations_dir=MIGRATIONS_DIR, up_to="29")
    assert "0028_task_worktrees.sql" in applied_before
    assert MIGRATION_0029 not in applied_before

    with sqlite3.connect(str(db_path)) as conn:
        assert "repository_locks" not in _tables(conn)
        conn.execute(
            "INSERT INTO task_worktrees (task_id, project_id, repository_id, path, branch, created_at, updated_at) "
            "VALUES (1, 1, 1, '/w', 'chp/task-1', datetime('now'), datetime('now'))"
        )

    applied = db.migrate_database(db_path, migrations_dir=MIGRATIONS_DIR)
    assert MIGRATION_0029 in applied

    with sqlite3.connect(str(db_path)) as conn:
        assert "repository_locks" in _tables(conn)
        assert conn.execute("SELECT branch FROM task_worktrees WHERE task_id=1").fetchone() == ("chp/task-1",)
