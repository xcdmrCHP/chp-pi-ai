# 任务级 Worktree：技术设计与边界

> 状态：plan（批次 3-B 已实现：宿主持久执行与临时容器两种路径、仓库级跨进程锁；审查与集成见 `review_integration_design.md`）。

## 1. 目标与范围

让「绑定了仓库的任务」在独立的 Git Worktree 里改代码，而不是直接动 Agent 目录或用户的工作目录。这样：

- 每个任务有干净、隔离的工作副本；
- 用户的主工作区与未提交修改天然不受影响；
- 后续审查与集成有明确的目录与分支可用。

本批只做**宿主执行**路径。容器开启时明确拒绝（见 §4）。

## 2. 数据模型（迁移 `0028_task_worktrees.sql`）

```text
task_worktrees
  id PK | task_id | project_id | repository_id | path | branch | status | created_at | updated_at
  UNIQUE(task_id, repository_id) | INDEX(repository_id)
```

`path` 与 `branch` 落库而非每次现算：分支名一旦生成就应稳定，重启后要能复用同一目录与同一分支，否则会出现两份互不相干的分支。

## 3. 目录与分支约定

- 目录：`<workspace_root>/worktrees/<project_name>/task-<task_id>/<repo_name>`，放在 team/agent 目录与项目目录之外，避免出现在 `git status` 里。
- 项目名、仓库名来自用户输入，拼接前用 `workspaceUtil.validate_dir_name` 校验，含 `/`、`..` 等一律拒绝。
- 分支：`chp/task-<task_id>`。带任务号保证唯一，不占用用户常用分支名；同一任务多个仓库时各仓库内分支同名互不影响。
- 起点：仓库的 `default_branch`，为空则用仓库当前 HEAD。

## 4. 关键行为

| 情形 | 行为 |
|---|---|
| 任务未绑定仓库 | 不开 worktree，沿用 Agent 工作目录，行为与 3-A 之前一致 |
| 房间轮次（非 TODO_TASK） | 永远用 Agent 工作目录 |
| 已有 ACTIVE 记录且目录存在 | 复用，不重复创建（重复会分化改动） |
| 记录在但目录丢失 | 先 `git worktree prune`，分支存在则复用分支、否则 `-b` 新建，再重建目录 |
| 创建失败 | 清理半成品目录并抛 `worktree_create_failed`，本轮失败 |
| Agent 容器开启 | 为该 run 创建临时容器挂 worktree，跑完删除；不碰 Agent 持久容器 |
| 任务非终态清理 | 拒绝：`worktree_task_not_terminal` |
| 终态清理 | `git worktree remove --force` 后标记 REMOVED，不删行（保留分支与路径事实） |

## 5. cwd 注入

`piDriver.run_task_turn` 在**取会话之前**解析工作目录：

```python
run_cwd = await worktreeService.resolve_cwd_for_job(job)
session_cwd = run_cwd or self.host.agent_workdir
```

顺序不能反：Pi 的会话与工作目录绑定，先取会话再换目录，之后打开的会话会指向错误位置。会话作用域保持不变（任务仍 `task:<agent_task_id>`）。

## 6. 接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/tasks/<id>/worktree.json` | 列出任务 worktree 记录 |
| DELETE | `/tasks/<id>/worktree.json` | 清理（仅终态），返回 `removed` 数量 |

## 7. 验证

- `tests/lifecycle/migrate/test_migration_0028.py`：新表、唯一键、0027 升级保留数据。
- `tests/unit/service/test_worktree_service_paths.py`：分支命名、目录布局、名称逃逸拒绝。
- `tests/integration/test_worktree/test.py`：真实 git 下创建/复用/重建/清理、cwd 选择、容器拒绝、未绑定回退、非终态拒绝。
- 真实 HTTP + git 冒烟：项目中建仓库→绑定任务→驱动解析到 worktree→运行中清理被拒→终态清理成功→目录消失、记录 REMOVED。

## 8. 已知边界

- **容器不挂 worktree**：容器开启时拒绝任务级 Worktree，而不是降级。3-B-2 会改成按 run 挂载。
- **仓库锁的范围**：同一仓库的 worktree 创建/删除已用进程内互斥锁串行化（单实例部署足够）。跨进程或多实例的仓库锁要等集成批次（真正合并到同一目标分支时才有必要），不能把进程内锁当成跨进程保证。
- **容器执行（已实现）**：容器开启且任务有 worktree 时，为该 run 创建一个**临时容器**，把 worktree 挂到 `CONTAINER_SELF_MOUNT_PATH`，跑完即 `rm -f`。不使用 Agent 持久容器（其挂载在创建时固化，重建会毁容器内未提交产物）。临时容器带 `run_id` 标签，便于按运行清理残留；资源与网络限制与持久容器一致。
- **空间**：每个 worktree 是一份完整工作副本，大仓库占空间；本批终态保留，3-B-2 再定回收策略。
- **数据漂移**：项目/仓库路径在创建时校验；之后目录被搬走或 `.git` 被删，本批不会自动察觉。
