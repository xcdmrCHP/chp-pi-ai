# 审查与集成的边界取舍

> 状态：current（已实现于 3-C，依据见迁移 0029/0030/0031 与 `integrationService`）。

## 背景

把「任务改代码」与「合进项目分支」接起来时，最容易在三个地方 silently 做错：

1. 直接在与用户共用的工作区里 checkout/merge，切换了用户当前分支、覆盖未提交文件；
2. 回滚时为了让"看起来干净"顺手重置了任务分支或用户主分支；
3. 为了让 Web 审批"能点"，把操作者身份当成超级权限，绕过了任务状态机。

这三件事都不会报错，但都会破坏用户数据或权限语义。

## 决策

1. **合并只在独立 worktree 里做。** 每次集成为每个仓库创建
   `<workspace_root>/integration/<project>/batch-<id>/<repo>`，在其中检出集成分支并
   `merge --no-ff`。`repo.path` 只被读取（`git branch`/`rev-parse`），从不检出、不 merge。
2. **回滚只动集成分支。** `reset --hard <baseline>`，baseline 是集成前目标分支的 commit；
   冲突条目先 `merge --abort`。任务分支 `chp/task-<id>` 与用户 `default_branch` 不动。
3. **操作者审批只开放 REVIEWING 的两种走向。** `operator_review` 只接受
   通过（→DONE）与打回（→IN_PROGRESS），其它状态返回 `task_not_in_review`。
   它不是通用的状态改写入口。
4. **冲突不自动解决且不回滚已成功项。** 冲突条目记 `CONFLICT`、保留现场；
   多仓库部分成功记 `PARTIAL`，不自动回滚已合并的仓库（可能正是用户要的结果）。
5. **push 不在集成的配置面里。** 远程推送始终需要单独授权，没有任何配置能自动推送。

## 主要原因

- 用户工作区里可能有未提交修改，那是用户资产；任何"顺手切换分支"的便利都以丢失它为代价。
- 回滚的作用域必须与集成的作用域一致：只撤销"这次集成产生的合并"，不应波及任务分支与他人分支。
- 单人产品里"唯一使用者即审批者"成立，但这条豁免只对审查动作成立；扩大成任意流转会让任务状态机失效。
- 自动解决冲突需要模型判断，出错时会产生"看起来已合好"的错误代码；保留现场让人能判断，比自动抹平安全。

## 已知影响

- 集成会在 `workspace_root/integration/` 下留下 worktree；当前不自动清理（作为证据保留），清理策略留给后续批次。
- 冲突需要人工（或后续可配置的 AI）在集成 worktree 中处理，Web 只能看到状态。
- 同一批次多任务同仓库时共用同一集成 worktree，按条目顺序合并；顺序影响结果，因此条目顺序即任务列表顺序。

## 可核实依据

- `src/service/integrationService.py`（`_merge_one`、`rollback_batch`、`_worktree_path`）
- `src/service/taskService.py::operator_review`
- `tests/integration/test_integration/test.py`（用户分支不变、冲突保留现场、回滚恢复 baseline、非 REVIEWING 拒绝）
- 迁移 `0030_integration_batches.sql`、`0031_documents.sql`