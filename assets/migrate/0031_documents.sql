-- 0031: 项目文档知识（版本化）。
--
-- 为什么文档与版本分两张表：
-- 「文档」是稳定身份（标题、所属项目），「版本」是不可变的正文快照。任何一次编辑都新增
-- 一版而不是覆盖，否则无法回答"这条结论是什么时候由谁改的"。版本号在文档内单调递增。
--
-- 为什么不落 Markdown 文件/Git：产品边界要求文档默认存库、需要时显式导出，
-- 避免把 Agent 产物混进用户的代码仓库。
CREATE TABLE IF NOT EXISTS documents (
    id         INTEGER  PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER  NOT NULL,
    title      TEXT     NOT NULL,
    created_by TEXT     NOT NULL DEFAULT '',
    created_at DATETIME NOT NULL DEFAULT (datetime('now')),
    updated_at DATETIME NOT NULL DEFAULT (datetime('now'))
);
-- 同一项目内标题唯一：否则检索与引用会出现两个同名文档，无法判断以哪个为准。
CREATE UNIQUE INDEX IF NOT EXISTS idx_documents_project_title
    ON documents (project_id, title);

CREATE TABLE IF NOT EXISTS document_versions (
    id           INTEGER  PRIMARY KEY AUTOINCREMENT,
    document_id  INTEGER  NOT NULL,
    version_no   INTEGER  NOT NULL,      -- 文档内自增，从 1 开始
    content      TEXT     NOT NULL DEFAULT '',
    note         TEXT     NOT NULL DEFAULT '',   -- 本次修改说明
    created_by   TEXT     NOT NULL DEFAULT '',
    created_at   DATETIME NOT NULL DEFAULT (datetime('now')),
    -- 基类 DbModelBase 要求 updated_at 存在（自动时间戳），保持表结构一致。
    updated_at   DATETIME NOT NULL DEFAULT (datetime('now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_document_versions_doc_no
    ON document_versions (document_id, version_no);
CREATE INDEX IF NOT EXISTS idx_document_versions_doc
    ON document_versions (document_id);