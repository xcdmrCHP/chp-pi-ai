-- 0027: 项目（Project）与代码仓库（Repository）元数据，以及团队/任务的项目绑定。
--
-- 为什么先只做元数据：
-- 工作台的产品入口是“项目”，但真正按任务分配 Worktree、审查与本地集成要动执行目录与
-- git 操作，风险高。先把“项目 → 仓库 → 任务绑定”这层事实建起来，后续批次才有依据，
-- 且本迁移不改变任何现有执行行为。
--
-- 为什么这些列全部允许 NULL：
-- 存量团队与任务没有项目概念，NULL 表示“未归属”，行为与升级前完全一致；
-- 若设 NOT NULL 就必须为历史行伪造一个默认项目，反而污染数据。
CREATE TABLE IF NOT EXISTS projects (
    id          INTEGER  PRIMARY KEY AUTOINCREMENT,
    name        TEXT     NOT NULL UNIQUE,          -- 项目名，全局唯一，便于命令行/日志引用
    root_path   TEXT     NOT NULL,                 -- 项目根目录，普通目录即可，不要求是 git 仓库
    description TEXT     NOT NULL DEFAULT '',
    created_at  DATETIME NOT NULL DEFAULT (datetime('now')),
    updated_at  DATETIME NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS repositories (
    id             INTEGER  PRIMARY KEY AUTOINCREMENT,
    project_id     INTEGER  NOT NULL,              -- 归属项目；删除项目前必须无绑定任务
    name           TEXT     NOT NULL,              -- 仓库在项目内的标识，不要求等于目录名
    path           TEXT     NOT NULL,              -- 仓库路径，须位于项目 root_path 之内
    default_branch TEXT,                          -- 集成基线分支；留空表示沿用仓库当前分支
    enabled        INTEGER  NOT NULL DEFAULT 1,
    created_at     DATETIME NOT NULL DEFAULT (datetime('now')),
    updated_at     DATETIME NOT NULL DEFAULT (datetime('now'))
);

-- 同一项目内仓库名唯一：跨项目允许重名（不同项目的 frontend 是两回事）。
CREATE UNIQUE INDEX IF NOT EXISTS idx_repositories_project_name
    ON repositories (project_id, name);
CREATE INDEX IF NOT EXISTS idx_repositories_project
    ON repositories (project_id);

-- 团队归属项目：一个团队属于一个项目，NULL 表示尚未归属（兼容存量）。
ALTER TABLE teams ADD COLUMN project_id INTEGER;

-- 任务绑定项目与仓库：两者都可空。为空时任务沿用现有 Agent 工作目录，不做 Worktree 分配。
ALTER TABLE agent_tasks ADD COLUMN project_id INTEGER;
ALTER TABLE agent_tasks ADD COLUMN repository_id INTEGER;
-- (project_id, repository_id) 组合索引：后面按项目筛任务、删除前统计绑定任务都要用。
CREATE INDEX IF NOT EXISTS idx_agent_tasks_project
    ON agent_tasks (project_id, repository_id);
