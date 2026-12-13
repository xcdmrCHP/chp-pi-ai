"""验证 0031 建立文档与版本表。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import db

MIGRATIONS_DIR = Path(__file__).resolve().parents[3] / "assets/migrate"
MIGRATION_0031 = "0031_documents.sql"


def _tables(conn: sqlite3.Connection) -> set[str]:
    return {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _indexes(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA index_list('{table}')")}


def test_creates_tables_with_version_uniqueness(tmp_path: Path) -> None:
    """版本表同文档同版本号唯一，文档表同项目同标题唯一。"""
    db_path = tmp_path / "fresh.db"
    db.migrate_database(db_path, migrations_dir=MIGRATIONS_DIR)

    with sqlite3.connect(str(db_path)) as conn:
        assert {"documents", "document_versions"} <= _tables(conn)
        assert "idx_documents_project_title" in _indexes(conn, "documents")
        assert "idx_document_versions_doc_no" in _indexes(conn, "document_versions")

        conn.execute(
            "INSERT INTO documents (project_id, title, created_at, updated_at) "
            "VALUES (1, '架构说明', datetime('now'), datetime('now'))"
        )
        try:
            conn.execute(
                "INSERT INTO documents (project_id, title, created_at, updated_at) "
                "VALUES (1, '架构说明', datetime('now'), datetime('now'))"
            )
        except sqlite3.IntegrityError:
            pass
        else:  # pragma: no cover
            raise AssertionError("同项目同标题应唯一")

        base = (
            "INSERT INTO document_versions (document_id, version_no, content, created_at) "
            "VALUES (1, 1, 'v1', datetime('now'))"
        )
        conn.execute(base)
        try:
            conn.execute(base)
        except sqlite3.IntegrityError:
            pass
        else:  # pragma: no cover
            raise AssertionError("同文档同版本号应唯一")


def test_upgrade_after_0030_keeps_data(tmp_path: Path) -> None:
    """从 0030 升级：既有集成批次保留，新表出现。"""
    db_path = tmp_path / "upgrade.db"
    applied_before = db.migrate_database(db_path, migrations_dir=MIGRATIONS_DIR, up_to="31")
    assert "0030_integration_batches.sql" in applied_before
    assert MIGRATION_0031 not in applied_before

    with sqlite3.connect(str(db_path)) as conn:
        assert "documents" not in _tables(conn)
        conn.execute(
            "INSERT INTO integration_batches (project_id, status, target_branch, created_at, updated_at) "
            "VALUES (1, 'SUCCEEDED', 'integration/p/x', datetime('now'), datetime('now'))"
        )

    applied = db.migrate_database(db_path, migrations_dir=MIGRATIONS_DIR)
    assert MIGRATION_0031 in applied
    with sqlite3.connect(str(db_path)) as conn:
        assert "documents" in _tables(conn)
        assert conn.execute("SELECT status FROM integration_batches").fetchone() == ("SUCCEEDED",)
