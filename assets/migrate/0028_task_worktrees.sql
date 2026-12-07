-- 0028: 任务级 Git Worktree 记录。
--
-- 为什么需要这张表：
-- 一个任务要独立改代码，就不能直接动用户的工作目录。给任务开一个 git worktree 后，
-- 必须记住「哪个任务、哪个仓库、目录在哪、用的什么分支」，否则重启后无法复用、
-- 也无法判断某个目录是回收还是仍在用。
--
-- 唯一键是 (task_id, repository_id)：同一任务在同一仓库上只应有一个 worktree。
-- 重复分配会产生两份可能分叉的改动，后面审查/集成无从判断以哪份为准。
CREATE TABLE IF NOT EXISTS task_worktrees (
    id            INTEGER  PRIMARY KEY AUTOINCREMENT,
    task_id       INTEGER  NOT NULL,              -- agent_tasks.id
    project_id    INTEGER  NOT NULL,              -- projects.id（冗余存储便于按项目清理）
    repository_id INTEGER  NOT NULL,              -- repositories.id
    path          TEXT     NOT NULL,              -- worktree 绝对路径
    branch        TEXT     NOT NULL,              -- 创建时使用的分支名
    status        TEXT     NOT NULL DEFAULT 'ACTIVE',
                                                  -- ACTIVE / REMOVED / FAILED
    created_at    DATETIME NOT NULL DEFAULT (datetime('now')),
    updated_at    DATETIME NOT NULL DEFAULT (datetime('now'))
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_task_worktrees_task_repo
    ON task_worktrees (task_id, repository_id);
CREATE INDEX IF NOT EXISTS idx_task_worktrees_repository
    ON task_worktrees (repository_id);
