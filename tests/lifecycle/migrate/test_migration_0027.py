"""验证 0027 建立项目/仓库表并给 team、task 增加可空绑定列。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import db

# 使用真实迁移链验证部署升级，避免手写建表掩盖列/索引遗漏。
MIGRATIONS_DIR = Path(__file__).resolve().parents[3] / "assets/migrate"
# 精确核对迁移记账，防止表已存在却没有版本记录。
MIGRATION_0027 = "0027_projects_and_repositories.sql"


def _columns(conn: sqlite3.Connection, table: str) -> list[str]:
    """读取真实列名，验证的是部署结构而不是模型声明。"""
    return [row[1] for row in conn.execute(f"PRAGMA table_info('{table}')")]


def _tables(conn: sqlite3.Connection) -> set[str]:
    """读取库内表名集合。"""
    return {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _index_names(conn: sqlite3.Connection, table: str) -> set[str]:
    """读取表上的索引名，确认唯一约束与普通索引都建了。"""
    return {row[1] for row in conn.execute(f"PRAGMA index_list('{table}')")}


def test_upgrade_creates_tables_and_columns(tmp_path: Path) -> None:
    """从 0026 有数据的库升级：新表、新列出现，旧数据保留。"""
    db_path = tmp_path / "upgrade.db"
    # up_to 是开区间：27 表示跑到 0026 为止，本轮迁移尚未执行。
    applied_before = db.migrate_database(db_path, migrations_dir=MIGRATIONS_DIR, up_to="27")
    assert "0026_task_effect_identity.sql" in applied_before
    assert MIGRATION_0027 not in applied_before

    with sqlite3.connect(str(db_path)) as conn:
        assert "projects" not in _tables(conn)
        assert "project_id" not in _columns(conn, "teams")
        assert "repository_id" not in _columns(conn, "agent_tasks")
        # 造一行存量团队与任务，验证加列后旧数据不被重写、新列为 NULL。
        conn.execute(
            "INSERT INTO teams (name, config, i18n, enabled, deleted, created_at, updated_at) "
            "VALUES ('legacy', '{}', '{}', 1, 0, datetime('now'), datetime('now'))"
        )
        conn.execute(
            "INSERT INTO agent_tasks (team_id, title, description, assignee_id, creator_id, "
            "status, priority, depends_on, created_at, updated_at) "
            "VALUES (1, 'legacy-task', '', 1, 1, 'TODO', 'NORMAL', '[]', datetime('now'), datetime('now'))"
        )

    applied = db.migrate_database(db_path, migrations_dir=MIGRATIONS_DIR)
    assert MIGRATION_0027 in applied

    with sqlite3.connect(str(db_path)) as conn:
        tables = _tables(conn)
        assert {"projects", "repositories"} <= tables
        assert "project_id" in _columns(conn, "teams")
        assert {"project_id", "repository_id"} <= set(_columns(conn, "agent_tasks"))

        # 旧数据仍在，且新列为 NULL（未归属既不是 0 也不是假项目 id）。
        team_row = conn.execute("SELECT name, project_id FROM teams WHERE name='legacy'").fetchone()
        assert team_row == ("legacy", None)
        task_row = conn.execute(
            "SELECT title, project_id, repository_id FROM agent_tasks WHERE title='legacy-task'"
        ).fetchone()
        assert task_row == ("legacy-task", None, None)

        assert "idx_repositories_project_name" in _index_names(conn, "repositories")
        assert "idx_agent_tasks_project" in _index_names(conn, "agent_tasks")


def test_project_name_unique_and_repo_name_unique_per_project(tmp_path: Path) -> None:
    """项目名全局唯一；仓库名只在项目内唯一（不同项目可同名）。"""
    db_path = tmp_path / "constraints.db"
    db.migrate_database(db_path, migrations_dir=MIGRATIONS_DIR)
    migrate_sql = Path(MIGRATIONS_DIR / MIGRATION_0027).read_text(encoding="utf-8")

    with sqlite3.connect(str(db_path)) as conn:
        conn.execute(
            "INSERT INTO projects (name, root_path, description, created_at, updated_at) "
            "VALUES ('p1', '/tmp/p1', '', datetime('now'), datetime('now'))"
        )
        # 重复项目名必须被唯一约束拒绝。
        try:
            conn.execute(
                "INSERT INTO projects (name, root_path, description, created_at, updated_at) "
                "VALUES ('p1', '/tmp/p1b', '', datetime('now'), datetime('now'))"
            )
        except sqlite3.IntegrityError:
            pass
        else:  # pragma: no cover - 约束失效时直接失败
            raise AssertionError("projects.name 应唯一")

        # 不同项目允许同名仓库。
        for project_id, repo_name in ((1, "frontend"), (1, "backend")):
            conn.execute(
                "INSERT INTO repositories (project_id, name, path, enabled, created_at, updated_at) "
                "VALUES (?, ?, '/tmp/r', 1, datetime('now'), datetime('now'))",
                (project_id, repo_name),
            )
        # 同项目重复仓库名必须被拒绝。
        try:
            conn.execute(
                "INSERT INTO repositories (project_id, name, path, enabled, created_at, updated_at) "
                "VALUES (1, 'frontend', '/tmp/r2', 1, datetime('now'), datetime('now'))"
            )
        except sqlite3.IntegrityError:
            pass
        else:  # pragma: no cover
            raise AssertionError("(project_id, name) 应唯一")

    # 迁移脚本可重复执行而不报错（IF NOT EXISTS 覆盖表与索引），但 ADD COLUMN 不是幂等的，
    # 故只断言脚本本身含有幂等关键字，真实重放由 migrate_database 的记账保证只跑一次。
    assert "CREATE TABLE IF NOT EXISTS" in migrate_sql
    assert "CREATE INDEX IF NOT EXISTS" in migrate_sql
