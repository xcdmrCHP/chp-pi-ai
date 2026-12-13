# 审查与本地集成：设计与配置

> 状态：plan（3-C-1 锁与 diff、3-C-2 集成引擎与回滚、3-C-3 前端审查与批次页已实现；AI 冲突解决未实现）。
>
> 本文定义 3-C 的策略与全部可配置项，避免把阈值、分支名、模型选择写死在代码里。

## 1. 范围

- 审查：任务分支相对集成基线的 `git diff`（已实现，`GET /tasks/<id>/diff.json`）。
- 集成：把已审查通过的任务分支合并到本地集成目标分支；**支持单个任务，也支持批次**。
- 冲突：可由 AI 自动解决，必须带回滚；失败按配置回退人工。
- 不做：远程 push（任何配置都不会自动推送）、修改用户主分支（除非显式授权且配置允许）。

## 2. 配置（`setting.json` 的 `integration` 块，全部可设置）

| 键 | 默认 | 作用 |
|---|---|---|
| `enabled` | `false` | 是否允许通过接口触发本地集成 |
| `target_branch_template` | `integration/{project}/{timestamp}` | 目标分支名模板；**必须含 `{timestamp}`**，支持 `{project}`/`{repo}` |
| `base_branch` | `""` | 集成基线覆盖；留空用仓库自己的 `default_branch`（不假设叫 main） |
| `cleanup_worktree_after_success` | `true` | 集成成功后清理任务 worktree；失败保留 |
| `create_backup_branch` | `true` | 集成前打 `chp/integration-backup-<timestamp>` 备份分支，回滚双保险 |
| `conflict.enabled` | `false` | 是否允许 AI 自动解决冲突 |
| `conflict.model` | `""` | 解冲突模型（`provider/model`）；留空复用 `default_models.primary` |
| `conflict.max_attempts` | `2` | 单次冲突 AI 最多尝试轮数；超过回退 |
| `conflict.fallback_to_manual` | `true` | AI 未干净解决时暂停保留现场；关闭则整批失败 |

校验：模板缺 `{timestamp}`、`max_attempts<0` 在加载期即报错，不留到运行时。

## 3. 关键语义

1. **安全默认**：`enabled=false`、`conflict.enabled=false`。自动集成与自动改写冲突都是高风险动作，必须显式打开。
2. **回滚边界**：回滚只把本次的 `integration/*` 目标分支 reset 回本次集成前的 baseline commit；**不动任务分支、不动用户 `default_branch`**。baseline 记入批次表，并可另打备份分支。
3. **AI 冲突解决**：只在 `conflict.enabled` 且有可用模型时进行；每次尝试后重新检查冲突标记；仍冲突或超次数按 `fallback_to_manual` 处理。**绝不强行提交未清洁的结果**。
4. **单任务与批次**：批次包含一个或多个任务；每个仓库独立记录前后 commit，部分成功记 `PARTIAL`，不自动回滚已成功的仓库。
5. **push 恒不自动**：`integration` 配置里没有 push 开关；远程推送始终需要单独授权。

## 4. 实施状态

1. 配置项与校验：**已完成**（`IntegrationConfig`）。
2. 集成引擎：**已完成**（迁移 0030、批次/条目、仓库锁、目标分支模板、独立集成 worktree 内 `merge --no-ff`、记录 baseline/result commit、PARTIAL、回滚接口）。冲突默认保留现场、不自动解决。
3. AI 冲突解决接入：**未实现**（按 `conflict` 配置，默认关闭）。
4. 前端：审查与集成批次页：**已完成**。
   - 任务详情新增「审查与集成」区块：加载 diff、审批（通过→DONE / 打回→IN_PROGRESS）、集成单个任务。
   - 项目页新增集成批次列表与回滚按钮（显示状态、目标分支、条目数）。
   - 审批接口 `POST /tasks/<id>/review.json` 使用 `SpecialAgent.OPERATOR`，**只允许 REVIEWING 的两种走向**，不放开任意状态，避免 Web 操作者身份绕过任务权限模型。

### 实现要点（务必保留）

- 合并在独立 worktree（`<workspace_root>/integration/<project>/batch-<id>/<repo>`）内执行，**用户工作区不检出、不切换分支**。
- 回滚 `reset --hard baseline`；冲突条目先 `merge --abort`。worktree 已被清理时用 `git branch -f` 移回分支指针，同样不动用户工作区。
- 一个批次多任务同仓库时共用同一集成 worktree，按条目顺序合并。

## 5. 已知边界

- AI 冲突解决未接真实模型前，只能验证「配置关闭/未配置模型时回退人工」的路径。
- 跨仓库的原子性不存在：多仓库集成出现 PARTIAL 时，由人工决定是否回滚已成功项。
