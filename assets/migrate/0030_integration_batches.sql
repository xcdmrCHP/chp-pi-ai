-- 0030: 本地集成批次与条目。
--
-- 为什么按「批次 + 条目」两级：
-- 一次集成可能涉及多个任务、多个仓库。仓库是独立的 git 实体，合并结果必须逐仓记录
-- （前后 commit、状态、失败原因），否则出现 PARTIAL 时无法判断哪几个已经合了、
-- 该回滚哪一个。批次级只存整体状态与目标分支模板。
--
-- baseline_commit 是回滚锚点：集成开始前目标分支（或仓库默认分支）的 commit。
-- 回滚只 reset 到这个 commit，不动任务分支与用户主分支。
CREATE TABLE IF NOT EXISTS integration_batches (
    id            INTEGER  PRIMARY KEY AUTOINCREMENT,
    project_id    INTEGER  NOT NULL,
    status        TEXT     NOT NULL DEFAULT 'PENDING',
                            -- PENDING / RUNNING / SUCCEEDED / PARTIAL / FAILED / ROLLED_BACK
    target_branch TEXT     NOT NULL,          -- 本次集成的目标分支（模板渲染结果）
    created_by    TEXT     NOT NULL DEFAULT '',
    note          TEXT     NOT NULL DEFAULT '',
    created_at    DATETIME NOT NULL DEFAULT (datetime('now')),
    updated_at    DATETIME NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_integration_batches_project
    ON integration_batches (project_id, status);

CREATE TABLE IF NOT EXISTS integration_items (
    id                INTEGER  PRIMARY KEY AUTOINCREMENT,
    batch_id          INTEGER  NOT NULL,
    task_id           INTEGER  NOT NULL,
    repository_id     INTEGER  NOT NULL,
    source_branch     TEXT     NOT NULL,      -- 任务 worktree 分支
    target_branch     TEXT     NOT NULL,      -- 该项目仓库上的集成分支（同名，逐仓库独立）
    baseline_commit   TEXT,                   -- 集成前目标分支 commit（回滚锚点）
    result_commit     TEXT,                   -- 集成后 commit
    backup_branch     TEXT,                   -- 可选的备份分支名
    status            TEXT     NOT NULL DEFAULT 'PENDING',
                            -- PENDING / MERGED / CONFLICT / FAILED / ROLLED_BACK
    error_message     TEXT,
    created_at        DATETIME NOT NULL DEFAULT (datetime('now')),
    updated_at        DATETIME NOT NULL DEFAULT (datetime('now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_integration_items_batch_task_repo
    ON integration_items (batch_id, task_id, repository_id);
CREATE INDEX IF NOT EXISTS idx_integration_items_batch
    ON integration_items (batch_id, status);