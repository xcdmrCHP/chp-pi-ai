# 项目与代码仓库元数据：技术设计

> 状态：plan（批次 3-A 已实现）。当前事实以代码与迁移 0027 为准，本文记录设计与边界。

## 1. 数据模型（迁移 `0027_projects_and_repositories.sql`）

```text
projects
  id PK | name UNIQUE | root_path | description | created_at | updated_at

repositories
  id PK | project_id | name | path | default_branch | enabled | created_at | updated_at
  UNIQUE(project_id, name) | INDEX(project_id)

teams         + project_id  NULL   -- 团队归属项目
agent_tasks   + project_id  NULL    -- 任务绑定的项目
              + repository_id NULL  -- 任务绑定的仓库
              INDEX(project_id, repository_id)
```

**为什么全部可空**：存量团队与任务没有项目概念，`NULL` 表示未归属，行为与升级前完全一致。若设 `NOT NULL` 就得给历史行伪造默认项目，反而污染数据。

**为什么不重建表**：`teams`、`agent_tasks` 已带唯一约束与索引，重建需要逐条复制约束，容易静默丢约束；`ALTER TABLE ADD COLUMN` 保留原表与索引。

## 2. 分层

| 层 | 文件 | 职责 |
|---|---|---|
| model | `model/dbModel/gtProject.py`、`gtRepository.py` | 表结构声明 |
| dal | `dal/db/gtProjectManager.py`、`gtRepositoryManager.py`、`gtAgentTaskManager.set_task_binding/count_tasks_by_binding` | 纯 CRUD，不碰文件系统 |
| service | `service/projectService.py` | 路径与业务校验、删除保护、绑定归属 |
| controller | `controller/projectController.py` | HTTP 入口，复用 BaseHandler 鉴权 |

## 3. 路径安全（本批最容易写错的地方）

仓库路径校验做三道，缺一不可：

1. **存在且是目录**（`_require_dir`），返回 `realpath`；
2. **是 Git 仓库**（目录下有 `.git`，文件形式也接受）；
3. **位于项目根目录内**（`_is_within`）。

`_is_within` 必须用 `realpath` 之后比较，并用 `os.path.commonpath` 而不是字符串前缀：

- 用 `abspath` 不解析软链，`root/link -> /etc` 能让仓库名义在项目内、实际指到项目外；
- 用 `startswith` 会把 `/a/bc` 误判为在 `/a/b` 之内。

实现里对 `commonpath` 抛 `ValueError`（Windows 跨盘符）按“不在范围内”处理。

## 4. 接口契约

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/projects/list.json` | 项目列表，附 `repository_count` |
| POST | `/projects/create.json` | `{name, root_path, description?}` |
| GET | `/projects/<id>.json` | `{project, repositories}` |
| PUT | `/projects/<id>.json` | 字段均可选；改根目录会校验已有仓库仍在新根内 |
| DELETE | `/projects/<id>.json` | 有绑定任务时 `400 project_has_bound_tasks` |
| GET | `/projects/<id>/repositories/list.json` | 仓库列表 |
| POST | `/projects/<id>/repositories/create.json` | `{name, path, default_branch?}` |
| PUT/DELETE | `/projects/<id>/repositories/<repo_id>.json` | 更新/删除，被引用时 `400 repository_has_bound_tasks` |
| PUT | `/tasks/<id>/binding.json` | `{project_id?, repository_id?}`；`project_id=null` 解绑 |

错误码集中在 `projectService`：`project_not_found`、`project_name_taken`、`project_root_invalid`、`project_has_bound_tasks`、`repository_not_found`、`repository_name_taken`、`repository_path_invalid`、`repository_outside_project`、`repository_has_bound_tasks`、`task_not_found`、`task_binding_invalid`。

路由注册顺序：`/projects/<id>/repositories/<repo_id>.json` 必须排在 `/projects/<id>.json` 之前，否则后者会先匹配、把仓库详情吞掉。

## 5. 明确不做

- 不创建 Worktree、不改 Agent 执行目录（`agent_workdir` 保持现状）。
- 不改容器挂载。
- 不改任务状态机、不写任务事件；不触碰 `task_effects`。
- 不做前端页面。

## 6. 验证

- `tests/lifecycle/migrate/test_migration_0027.py`：0026 有数据升级、新表/新列、旧数据保留、唯一约束、索引、幂等关键字。
- `tests/unit/service/test_project_service_paths.py`：`_is_within` 前缀陷阱、`..` 逃逸、软链、`.git` 目录与文件。
- `tests/integration/test_project_repository/test.py`：真实库下的重名、路径校验、删除保护、绑定归属、绑定不改状态。
- 真实 HTTP 冒烟（临时库 + `git init` 目录）：创建项目→登记仓库→绑定任务→删除被拒→解绑→删除成功；项目外仓库与无 `.git` 目录均被拒。

## 7. 已知边界

- 项目根目录与仓库路径是在创建/更新时校验的；之后用户把目录搬走或删掉 `.git`，本批不会自动察觉（下次读取仍返回记录）。这属数据漂移，Worktree 批次会引入启动时的可用性检查。
- 删除项目会一并删除其仓库记录（无独立生命周期）；若仓库被任务引用则整体拒绝。
- 任务绑定不触发任务事件，因此不会出现在任务时间线里；绑定变更目前只有服务日志可追溯。
