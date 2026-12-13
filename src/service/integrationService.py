"""本地集成引擎（批次 3-C 第 1 步：不含 AI 冲突解决）。

核心约束（改代码前务必看懂）：

1. **绝不在用户工作区上操作**。合并发生在为该仓库单独创建的临时 git worktree 里
   （`<workspace_root>/integration/<project>/batch-<id>/<repo>`）。直接在 `repo.path`
   里 checkout/merge 会切换用户当前分支、污染未提交文件。
2. **回滚只动集成分支**。baseline 是集成前目标分支的 commit，回滚 `reset --hard`
   回到它；任务分支与用户主分支一律不动。
3. **部分成功不算失败**。多仓库/多任务逐条记录，冲突或失败的条目标状态，批次记
   PARTIAL，不自动回滚已成功的条目（那会丢掉用户可能想保留的合并结果）。
4. **冲突默认不自动解决**。AI 解决在后续批次按 `integration.conflict` 配置接入；
   本批遇到冲突只记录并保留现场（worktree 里的冲突状态就是现场）。
"""

from __future__ import annotations

import datetime
import logging
import os
import shutil

from constants import TaskStatus, WorktreeStatus
from dal.db import (
    gtAgentTaskManager,
    gtIntegrationManager,
    gtProjectManager,
    gtRepositoryManager,
    gtTaskWorktreeManager,
)
from exception import TogoException
from service import repositoryLockService
from util import configUtil, gitUtil, workspaceUtil

logger = logging.getLogger(__name__)

# 错误码：前端与测试依赖这些字符串。
ERROR_INTEGRATION_DISABLED = "integration_disabled"
ERROR_INTEGRATION_PROJECT_NOT_FOUND = "integration_project_not_found"
ERROR_INTEGRATION_NO_TASKS = "integration_no_tasks"
ERROR_INTEGRATION_TASK_NOT_READY = "integration_task_not_ready"
ERROR_INTEGRATION_NO_WORKTREE = "integration_no_worktree"
ERROR_INTEGRATION_BATCH_NOT_FOUND = "integration_batch_not_found"
ERROR_INTEGRATION_ALREADY_ROLLED_BACK = "integration_already_rolled_back"
ERROR_INTEGRATION_PATH_INVALID = "integration_path_invalid"

#: 允许集成的任务状态：必须已经过审查/验收。
_READY_STATUSES = frozenset({TaskStatus.DONE})

#: 批次状态与条目状态（与迁移注释一致，避免各处硬写字符串出错）。
BATCH_PENDING = "PENDING"
BATCH_RUNNING = "RUNNING"
BATCH_SUCCEEDED = "SUCCEEDED"
BATCH_PARTIAL = "PARTIAL"
BATCH_FAILED = "FAILED"
BATCH_ROLLED_BACK = "ROLLED_BACK"

ITEM_PENDING = "PENDING"
ITEM_MERGED = "MERGED"
ITEM_CONFLICT = "CONFLICT"
ITEM_FAILED = "FAILED"
ITEM_ROLLED_BACK = "ROLLED_BACK"


def _config():
    """读取集成配置；配置未初始化时按默认（关闭）处理。"""
    try:
        return configUtil.get_app_config().setting.integration
    except Exception:
        raise TogoException("集成配置不可用（配置未初始化）", ERROR_INTEGRATION_DISABLED) from None


def _require_enabled():
    """集成本身是高风险动作：未显式开启一律拒绝，不提供隐式默认。"""
    cfg = _config()
    if not cfg.enabled:
        raise TogoException(
            "本地集成未启用（setting.integration.enabled=false）", ERROR_INTEGRATION_DISABLED,
        )
    return cfg


def _integration_root() -> str:
    """集成临时 worktree 根目录，独立于 team/agent 与项目目录。"""
    return os.path.join(workspaceUtil.resolve_workspace_root(None), "integration")


def _segment(name: str) -> str:
    """校验名称可作目录段（项目/仓库名来自用户输入）。"""
    problem = workspaceUtil.validate_dir_name(name)
    if problem is not None:
        raise TogoException(f"名称不能用作目录: {name}（{problem}）", ERROR_INTEGRATION_PATH_INVALID)
    return name


def _render_branch(template: str, *, project_name: str, repo_name: str, timestamp: str) -> str:
    """渲染目标分支模板。{timestamp} 已在配置校验中强制存在。"""
    return (
        template
        .replace("{project}", project_name)
        .replace("{repo}", repo_name)
        .replace("{timestamp}", timestamp)
    )


def _worktree_path(project_name: str, batch_id: int, repo_name: str) -> str:
    """集成临时 worktree 路径：integration/<project>/batch-<id>/<repo>。"""
    return os.path.join(
        _integration_root(), _segment(project_name), f"batch-{batch_id}", _segment(repo_name),
    )


async def _branch_exists(repo_path: str, branch: str) -> bool:
    """分支是否存在于该仓库。"""
    try:
        await gitUtil.run_git(["rev-parse", "--verify", f"refs/heads/{branch}"], cwd=repo_path)
        return True
    except gitUtil.GitError:
        return False


async def _ensure_integration_worktree(repo_path: str, target_branch: str, wt_path: str) -> None:
    """确保集成用 worktree 存在并检出目标分支。

    目标分支不存在时先创建（从仓库基线），再 add。此操作只新增引用与独立目录，
    不触碰用户工作区。
    """
    if os.path.isdir(wt_path):
        # 已存在：同批次同仓库的后续条目复用同一 worktree，直接在里面继续 merge。
        return
    os.makedirs(os.path.dirname(wt_path), exist_ok=True)
    # 清理失效登记，避免"目录删了但 git 还记着"导致 add 失败。
    try:
        await gitUtil.run_git(["worktree", "prune"], cwd=repo_path)
    except Exception:
        logger.warning("集成前 worktree prune 失败（继续）: repo=%s", repo_path)
    await gitUtil.run_git(["worktree", "add", wt_path, target_branch], cwd=repo_path)


async def create_batch(
    *, project_id: int, task_ids: list[int], note: str = "", created_by: str = "",
) -> dict:
    """执行一次集成：支持单个任务（task_ids 长度 1）或批次（多个）。

    逐任务×仓库合并；任一条目冲突/失败只标记该条目，其余继续，最终按结果汇总批次状态。
    """
    cfg = _require_enabled()
    project = await gtProjectManager.get_project(project_id)
    if project is None:
        raise TogoException(f"项目不存在: {project_id}", ERROR_INTEGRATION_PROJECT_NOT_FOUND)
    if not task_ids:
        raise TogoException("至少需要一个任务才能集成", ERROR_INTEGRATION_NO_TASKS)

    # 先整体校验，避免执行到一半才发现某个任务不合法。
    tasks = []
    for task_id in dict.fromkeys(task_ids):
        task = await gtAgentTaskManager.get_task(task_id)
        if task is None:
            raise TogoException(f"任务不存在: {task_id}", ERROR_INTEGRATION_TASK_NOT_READY)
        if task.project_id != project_id:
            raise TogoException(
                f"任务不属于该项目: task={task_id} project={project_id}", ERROR_INTEGRATION_TASK_NOT_READY,
            )
        if task.status not in _READY_STATUSES:
            raise TogoException(
                f"任务尚未通过审查，不能集成: task={task_id} status={task.status.value}",
                ERROR_INTEGRATION_TASK_NOT_READY,
            )
        if task.repository_id is None:
            raise TogoException(
                f"任务未绑定仓库，无法集成: task={task_id}", ERROR_INTEGRATION_NO_WORKTREE,
            )
        record = await gtTaskWorktreeManager.get_for_task_repo(task.id, task.repository_id)
        if record is None or record.status != WorktreeStatus.ACTIVE or not os.path.isdir(record.path):
            raise TogoException(
                f"任务没有可用 worktree，无法集成: task={task_id}", ERROR_INTEGRATION_NO_WORKTREE,
            )
        tasks.append((task, record))

    timestamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    # 目标分支按项目渲染一次：同一批次的各仓库用同名分支，便于跨仓库对齐同一批改动。
    target_branch = _render_branch(
        cfg.target_branch_template, project_name=project.name, repo_name="batch", timestamp=timestamp,
    )
    batch = await gtIntegrationManager.create_batch(
        project_id=project_id, target_branch=target_branch, note=note, created_by=created_by,
    )
    await gtIntegrationManager.set_batch_status(batch.id, BATCH_RUNNING)

    merged = 0
    failed = 0
    for task, record in tasks:
        repo = await gtRepositoryManager.get_repository(task.repository_id)
        if repo is None:
            item = await gtIntegrationManager.create_item(
                batch_id=batch.id, task_id=task.id, repository_id=task.repository_id,
                source_branch=record.branch, target_branch=target_branch,
            )
            await gtIntegrationManager.update_item(
                item.id, status=ITEM_FAILED, error_message="仓库已不存在",
            )
            failed += 1
            continue
        # 每个仓库独立加锁：同仓库的 worktree 操作与另一次集成互斥。
        async with repositoryLockService.hold(repo.id):
            item = await gtIntegrationManager.create_item(
                batch_id=batch.id, task_id=task.id, repository_id=repo.id,
                source_branch=record.branch, target_branch=target_branch,
            )
            try:
                outcome = await _merge_one(
                    project_name=project.name, batch_id=batch.id, repo=repo, cfg=cfg,
                    target_branch=target_branch, source_branch=record.branch, timestamp=timestamp,
                )
            except Exception as exc:
                logger.exception("集成条目失败: batch=%s task=%s repo=%s", batch.id, task.id, repo.id)
                await gtIntegrationManager.update_item(item.id, status=ITEM_FAILED, error_message=str(exc))
                failed += 1
                continue

            if outcome["status"] == ITEM_MERGED:
                await gtIntegrationManager.update_item(
                    item.id, status=ITEM_MERGED, result_commit=outcome["result_commit"],
                    baseline_commit=outcome["baseline_commit"], backup_branch=outcome["backup_branch"],
                )
                merged += 1
                if cfg.cleanup_worktree_after_success:
                    # 集成成功后清理任务 worktree：分支已合入集成分支，工作副本不再需要。
                    try:
                        await _cleanup_task_worktree(task, record)
                    except Exception:
                        logger.warning("清理任务 worktree 失败（不影响集成结果）: task=%s", task.id)
            else:
                await gtIntegrationManager.update_item(
                    item.id, status=ITEM_CONFLICT, baseline_commit=outcome["baseline_commit"],
                    backup_branch=outcome["backup_branch"], error_message="合并冲突，现场已保留",
                )
                failed += 1

    if failed == 0:
        status = BATCH_SUCCEEDED
    elif merged == 0:
        status = BATCH_FAILED
    else:
        status = BATCH_PARTIAL
    await gtIntegrationManager.set_batch_status(batch.id, status)
    logger.info("集成完成: batch=%s status=%s merged=%s failed=%s", batch.id, status, merged, failed)
    return await get_batch_detail(batch.id)


async def _merge_one(
    *,
    project_name: str,
    batch_id: int,
    repo,
    cfg,
    target_branch: str,
    source_branch: str,
    timestamp: str,
) -> dict:
    """在集成 worktree 里把任务分支合入目标分支，返回结果摘要。"""
    repo_path = repo.path
    # 目标分支不存在时先建：基线取配置覆盖，否则仓库 default_branch，再否则当前 HEAD。
    if not await _branch_exists(repo_path, target_branch):
        base = cfg.base_branch or repo.default_branch
        if not base:
            base = await gitUtil.run_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=repo_path)
        await gitUtil.run_git(["branch", target_branch, base], cwd=repo_path)

    baseline_commit = await gitUtil.run_git(["rev-parse", target_branch], cwd=repo_path)
    backup_branch = None
    if cfg.create_backup_branch:
        # 备份分支指向集成前的目标分支：回滚之外的第二重保险。
        backup_branch = f"chp/integration-backup-{timestamp}-b{batch_id}-r{repo.id}"
        await gitUtil.run_git(["branch", "-f", backup_branch, target_branch], cwd=repo_path)

    wt_path = _worktree_path(project_name, batch_id, repo.name)
    await _ensure_integration_worktree(repo_path, target_branch, wt_path)

    # `--no-ff` 保留集成边界：事后能看出这批改动是一次合并，而不是散落的提交。
    try:
        await gitUtil.run_git(
            ["merge", "--no-ff", "-m", f"integrate {source_branch} (batch {batch_id})", source_branch],
            cwd=wt_path,
        )
    except gitUtil.GitError as exc:
        # 冲突会以非零退出暴露；用 unmerged 文件判断是"冲突"还是其它失败。
        unmerged = await gitUtil.run_git(["diff", "--name-only", "--diff-filter=U"], cwd=wt_path)
        if unmerged.strip():
            # 不自动解决、不 abort：冲突现场留在集成 worktree 里，供人工或后续 AI 处理。
            return {"status": ITEM_CONFLICT, "baseline_commit": baseline_commit, "backup_branch": backup_branch}
        raise exc

    result_commit = await gitUtil.run_git(["rev-parse", "HEAD"], cwd=wt_path)
    return {
        "status": ITEM_MERGED,
        "baseline_commit": baseline_commit,
        "result_commit": result_commit,
        "backup_branch": backup_branch,
    }


async def _cleanup_task_worktree(task, record) -> None:
    """清理任务 worktree：优先走 git worktree remove，失败至少删目录。"""
    repo = await gtRepositoryManager.get_repository(record.repository_id)
    if repo is not None:
        try:
            await gitUtil.run_git(["worktree", "remove", "--force", record.path], cwd=repo.path)
        except Exception:
            shutil.rmtree(record.path, ignore_errors=True)
    else:
        shutil.rmtree(record.path, ignore_errors=True)
    await gtTaskWorktreeManager.set_status(record.id, WorktreeStatus.REMOVED)


async def rollback_batch(batch_id: int, *, note: str = "", rolled_back_by: str = "") -> dict:
    """回滚一次集成：把各仓库的集成分支 reset 回集成前 baseline。

    只动集成分支：任务分支与用户主分支不受影响。冲突中的条目先 abort 再 reset。
    """
    batch = await gtIntegrationManager.get_batch(batch_id)
    if batch is None:
        raise TogoException(f"集成批次不存在: {batch_id}", ERROR_INTEGRATION_BATCH_NOT_FOUND)
    if batch.status == BATCH_ROLLED_BACK:
        raise TogoException(f"批次已回滚: {batch_id}", ERROR_INTEGRATION_ALREADY_ROLLED_BACK)

    project = await gtProjectManager.get_project(batch.project_id)
    project_name = project.name if project is not None else f"p{batch.project_id}"

    items = await gtIntegrationManager.list_items(batch_id)
    for item in items:
        if item.status not in (ITEM_MERGED, ITEM_CONFLICT):
            continue
        repo = await gtRepositoryManager.get_repository(item.repository_id)
        if repo is None or not item.baseline_commit:
            await gtIntegrationManager.update_item(
                item.id, status=ITEM_ROLLED_BACK, error_message="仓库缺失或缺少 baseline，无法回滚",
            )
            continue
        wt_path = _worktree_path(project_name, batch_id, repo.name)
        async with repositoryLockService.hold(repo.id):
            if os.path.isdir(wt_path):
                if item.status == ITEM_CONFLICT:
                    # 冲突未提交：先 abort，避免 reset 时被未合并路径挡住。
                    try:
                        await gitUtil.run_git(["merge", "--abort"], cwd=wt_path)
                    except Exception:
                        logger.warning("merge --abort 失败（继续 reset）: batch=%s", batch_id)
                await gitUtil.run_git(["reset", "--hard", item.baseline_commit], cwd=wt_path)
            else:
                # worktree 已被清理：直接在仓库里把分支指针移回 baseline（不检出，不动用户工作区）。
                await gitUtil.run_git(
                    ["branch", "-f", item.target_branch, item.baseline_commit], cwd=repo.path,
                )
            await gtIntegrationManager.update_item(item.id, status=ITEM_ROLLED_BACK)

    await gtIntegrationManager.set_batch_status(batch_id, BATCH_ROLLED_BACK)
    logger.info("集成已回滚: batch=%s by=%s note=%s", batch_id, rolled_back_by, note)
    return await get_batch_detail(batch_id)


async def get_batch_detail(batch_id: int) -> dict:
    """批次详情：含条目列表，供页面与回滚确认使用。"""
    batch = await gtIntegrationManager.get_batch(batch_id)
    if batch is None:
        raise TogoException(f"集成批次不存在: {batch_id}", ERROR_INTEGRATION_BATCH_NOT_FOUND)
    items = await gtIntegrationManager.list_items(batch_id)
    return {"batch": batch.to_json(), "items": [item.to_json() for item in items]}


async def list_batches(project_id: int, *, limit: int = 50) -> list[dict]:
    """项目最近的集成批次（含条目），供页面展示 PARTIAL 与冲突。"""
    result: list[dict] = []
    for batch in await gtIntegrationManager.list_batches(project_id, limit=limit):
        items = await gtIntegrationManager.list_items(batch.id)
        payload = batch.to_json()
        payload["items"] = [item.to_json() for item in items]
        result.append(payload)
    return result