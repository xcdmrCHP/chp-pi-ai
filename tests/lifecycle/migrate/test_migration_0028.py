"""验证 0028 建立任务 worktree 记录表与唯一约束。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import db

MIGRATIONS_DIR = Path(__file__).resolve().parents[3] / "assets/migrate"
MIGRATION_0028 = "0028_task_worktrees.sql"


def _tables(conn: sqlite3.Connection) -> set[str]:
    """库内表名集合。"""
    return {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _index_names(conn: sqlite3.Connection, table: str) -> set[str]:
    """表上的索引名集合，确认唯一键与普通索引都建了。"""
    return {row[1] for row in conn.execute(f"PRAGMA index_list('{table}')")}


def test_creates_table_and_indexes(tmp_path: Path) -> None:
    """全新安装后表与索引存在，status 有默认值。"""
    db_path = tmp_path / "fresh.db"
    db.migrate_database(db_path, migrations_dir=MIGRATIONS_DIR)

    with sqlite3.connect(str(db_path)) as conn:
        assert "task_worktrees" in _tables(conn)
        indexes = _index_names(conn, "task_worktrees")
        assert "idx_task_worktrees_task_repo" in indexes
        assert "idx_task_worktrees_repository" in indexes
        # status 默认 ACTIVE，避免插入时漏填导致后续查询不到。
        conn.execute(
            "INSERT INTO task_worktrees (task_id, project_id, repository_id, path, branch, created_at, updated_at) "
            "VALUES (1, 1, 1, '/tmp/wt', 'chp/task-1', datetime('now'), datetime('now'))"
        )
        row = conn.execute("SELECT status FROM task_worktrees WHERE task_id=1").fetchone()
        assert row == ("ACTIVE",)


def test_task_repo_unique(tmp_path: Path) -> None:
    """同一 (task_id, repository_id) 只能有一行：重复分配会产生两份分叉改动。"""
    db_path = tmp_path / "unique.db"
    db.migrate_database(db_path, migrations_dir=MIGRATIONS_DIR)

    with sqlite3.connect(str(db_path)) as conn:
        base = (
            "INSERT INTO task_worktrees (task_id, project_id, repository_id, path, branch, created_at, updated_at) "
            "VALUES (2, 1, 3, '/tmp/wt2', 'chp/task-2', datetime('now'), datetime('now'))"
        )
        conn.execute(base)
        try:
            conn.execute(base.replace("'/tmp/wt2'", "'/tmp/wt2b'"))
        except sqlite3.IntegrityError:
            pass
        else:  # pragma: no cover
            raise AssertionError("(task_id, repository_id) 应唯一")


def test_upgrade_after_0027_keeps_existing_rows(tmp_path: Path) -> None:
    """从 0027 有数据的库升级：既有项目/仓库数据保留，新表出现。"""
    db_path = tmp_path / "upgrade.db"
    applied_before = db.migrate_database(db_path, migrations_dir=MIGRATIONS_DIR, up_to="28")
    assert "0027_projects_and_repositories.sql" in applied_before
    assert MIGRATION_0028 not in applied_before

    with sqlite3.connect(str(db_path)) as conn:
        assert "task_worktrees" not in _tables(conn)
        conn.execute(
            "INSERT INTO projects (name, root_path, description, created_at, updated_at) "
            "VALUES ('p', '/tmp/p', '', datetime('now'), datetime('now'))"
        )

    applied = db.migrate_database(db_path, migrations_dir=MIGRATIONS_DIR)
    assert MIGRATION_0028 in applied

    with sqlite3.connect(str(db_path)) as conn:
        assert "task_worktrees" in _tables(conn)
        assert conn.execute("SELECT name FROM projects WHERE name='p'").fetchone() == ("p",)
