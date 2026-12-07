"""任务级 Worktree 的创建、复用与清理（批次 3-B-1）。

设计边界：
- 只有绑定了仓库的任务才开 worktree；未绑定任务沿用 Agent 工作目录，行为不变。
- 容器开启时：由驱动为该 run 创建挂 worktree 的临时容器，跑完删除；不使用持久容器
  （持久容器挂载在创建时固化，重建会毁掉容器内未提交产物）。
- 同一 (task, repository) 幂等：已有 ACTIVE 且目录存在就复用；目录丢失则重建。
- 任务终态后不自动删：worktree 是审查与集成的证据，由显式接口清理。
"""

from __future__ import annotations

import logging
import os
import shutil

from constants import TaskRunStatus, TaskStatus, WorktreeStatus
from dal.db import gtAgentTaskManager, gtProjectManager, gtRepositoryManager, gtTaskWorktreeManager
from exception import TogoException
from model.dbModel.gtAgentTask import GtAgentTask
from model.dbModel.gtProject import GtProject
from model.dbModel.gtRepository import GtRepository
from model.dbModel.gtTaskWorktree import GtTaskWorktree
from service import repositoryLockService
from util import configUtil, gitUtil, workspaceUtil

logger = logging.getLogger(__name__)

# 错误码集中定义，前端与测试依赖这些字符串。
ERROR_WORKTREE_TASK_NOT_FOUND = "worktree_task_not_found"
ERROR_WORKTREE_NO_REPOSITORY = "worktree_no_repository"
ERROR_WORKTREE_CONTAINER_UNSUPPORTED = "worktree_container_unsupported"
ERROR_WORKTREE_CREATE_FAILED = "worktree_create_failed"
ERROR_WORKTREE_REMOVE_FAILED = "worktree_remove_failed"
ERROR_WORKTREE_TASK_NOT_TERMINAL = "worktree_task_not_terminal"
ERROR_WORKTREE_PATH_INVALID = "worktree_path_invalid"

#: 任务已达到这些状态才允许清理 worktree；运行中清理会让正在跑的进程没有工作目录。
_TERMINAL_TASK_STATUSES = frozenset({TaskStatus.DONE, TaskStatus.CANCELLED})

#: worktree 分支前缀。带任务号保证唯一，不占用用户常用分支名。
_BRANCH_PREFIX = "chp/task-"


def container_enabled() -> bool:
    """读取 Agent 容器开关。

    容器开启时任务仍可用 worktree：驱动会为该 run 起一个**临时容器**挂载 worktree，
    跑完即删（见 piDriver 与 containerExecService.create_run_container）。
    这里只提供开关给驱动判断，不再用来拒绝任务。
    """
    try:
        return bool(configUtil.get_app_config().setting.agent_container.enabled)
    except Exception:
        # 配置未初始化时按关闭处理：这是更宽松的降级，不会误拒正常宿主执行。
        return False


def _worktree_root() -> str:
    """worktree 根目录：`<workspace_root>/worktrees`，独立于 team/agent 目录与项目目录。"""
    return os.path.join(workspaceUtil.resolve_workspace_root(None), "worktrees")


def _safe_segment(name: str, *, error_code: str, what: str) -> str:
    """校验名称可直接作为目录段，返回原名。

    worktree 目录按项目名/仓库名分层，这些名字来自用户输入，可能含 `/`、`..`
    等会改变路径结构的字符，必须先按目录名规则校验。
    """
    problem = workspaceUtil.validate_dir_name(name)
    if problem is not None:
        raise TogoException(f"{what}名称不能用作目录: {name}（{problem}）", error_code)
    return name


def _build_worktree_path(project: GtProject, repo: GtRepository, task_id: int) -> str:
    """拼出 worktree 绝对路径：`worktrees/<project>/task-<id>/<repo>`。"""
    project_seg = _safe_segment(project.name, error_code=ERROR_WORKTREE_PATH_INVALID, what="项目")
    repo_seg = _safe_segment(repo.name, error_code=ERROR_WORKTREE_PATH_INVALID, what="仓库")
    return os.path.join(_worktree_root(), project_seg, f"task-{task_id}", repo_seg)


def _build_branch(task_id: int) -> str:
    """worktree 分支名：`chp/task-<id>`。同一任务多仓库时各仓库内分支同名互不影响。"""
    return f"{_BRANCH_PREFIX}{task_id}"


async def _base_ref(repo: GtRepository) -> str:
    """worktree 的起点：仓库配置的 default_branch，否则用仓库当前 HEAD。"""
    if repo.default_branch:
        return repo.default_branch
    return await gitUtil.run_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=repo.path)


async def _branch_exists(repo: GtRepository, branch: str) -> bool:
    """分支是否已存在于仓库（重建时可能只删了目录、分支还在）。"""
    try:
        await gitUtil.run_git(["rev-parse", "--verify", f"refs/heads/{branch}"], cwd=repo.path)
        return True
    except gitUtil.GitError:
        return False


async def _create_worktree(repo: GtRepository, path: str, branch: str) -> None:
    """在仓库上创建 worktree；失败时尽量清理半成品目录再抛出。

    两种重建场景必须覆盖：
    - 目录被手删、git 仍留着失效登记 → 先 `worktree prune`，否则同路径 add 会报错；
    - 分支已存在（目录丢了但分支还在）→ 复用该分支而不是 `-b` 新建，
      否则报“分支已存在”，而且会丢掉分支上可能已有的提交。
    """
    try:
        await gitUtil.run_git(["worktree", "prune"], cwd=repo.path)
    except Exception:
        # prune 失败不致命，继续尝试创建；真冲突会在 add 时暴露。
        logger.warning("worktree prune 失败（继续创建）: repo=%s", repo.path)
    base = await _base_ref(repo)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        if await _branch_exists(repo, branch):
            await gitUtil.run_git(["worktree", "add", path, branch], cwd=repo.path)
        else:
            await gitUtil.run_git(["worktree", "add", "-b", branch, path, base], cwd=repo.path)
    except Exception as exc:
        # 目录可能建了一半：先尝试用 git 注册的信息清理，再删残留目录。
        try:
            await gitUtil.run_git(["worktree", "remove", "--force", path], cwd=repo.path)
        except Exception:
            logger.warning("清理半成品 worktree 失败: path=%s", path)
        shutil.rmtree(path, ignore_errors=True)
        raise TogoException(
            f"创建 worktree 失败: {path}（{exc}）", ERROR_WORKTREE_CREATE_FAILED,
        ) from exc


async def ensure_for_task(task: GtAgentTask) -> GtTaskWorktree | None:
    """确保任务在其绑定仓库上有可用 worktree，返回记录；未绑定仓库返回 None。

    幂等：已有 ACTIVE 且目录存在直接复用；记录存在但目录丢失则重建；
    记录为 REMOVED/FAILED 视为需要重新创建。
    """
    if task.repository_id is None:
        return None
    repo = await gtRepositoryManager.get_repository(task.repository_id)
    if repo is None:
        raise TogoException(
            f"任务绑定的仓库不存在: task={task.id} repository={task.repository_id}",
            ERROR_WORKTREE_NO_REPOSITORY,
        )
    project = await gtProjectManager.get_project(repo.project_id)
    if project is None:
        raise TogoException(
            f"仓库所属项目不存在: repository={repo.id}", ERROR_WORKTREE_PATH_INVALID,
        )
    # 同仓库的创建/重建串行：数据库锁负责跨进程，进程内锁在 hold 内部再兜一层。
    async with repositoryLockService.hold(repo.id):
        existing = await gtTaskWorktreeManager.get_for_task_repo(task.id, repo.id)
        if existing is not None and existing.status == WorktreeStatus.ACTIVE and os.path.isdir(existing.path):
            # 复用：分支与路径都已确定，重复创建会产生第二份可能分叉的改动。
            return existing
        if existing is not None:
            # 目录丢失或状态非 ACTIVE：清掉旧记录后重建，避免唯一键冲突。
            await gtTaskWorktreeManager.delete_record(existing.id)

        path = _build_worktree_path(project, repo, task.id)
        branch = _build_branch(task.id)
        await _create_worktree(repo, path, branch)
        record = await gtTaskWorktreeManager.create(
            task_id=task.id, project_id=project.id, repository_id=repo.id,
            path=path, branch=branch,
        )
    logger.info("任务 worktree 已创建: task=%s repo=%s path=%s", task.id, repo.id, path)
    return record


async def resolve_cwd_for_job(job) -> str | None:
    """按 job 解析本次运行的 cwd：任务有 worktree 用 worktree，否则返回 None 由调用方回退。

    只对 TODO_TASK 生效：房间轮次没有任务与仓库，永远用 Agent 工作目录。
    """
    from constants import ScheduleJobType

    if job.job_type != ScheduleJobType.TODO_TASK:
        return None
    agent_task_id = (job.task_data or {}).get("agent_task_id")
    if not agent_task_id:
        return None
    task = await gtAgentTaskManager.get_task(int(agent_task_id))
    if task is None or task.repository_id is None:
        return None
    record = await ensure_for_task(task)
    return record.path if record is not None else None


async def remove_for_task(task: GtAgentTask) -> int:
    """清理任务的全部 worktree（仅终态任务）。返回清理数量。

    先 `git worktree remove --force` 注销，再打 REMOVED 标记而不是删行：
    分支与路径对事后追溯有用，删行会丢失这段事实。
    """
    if task.status not in _TERMINAL_TASK_STATUSES:
        raise TogoException(
            f"任务未结束，不能清理 worktree: task={task.id} status={task.status.value}",
            ERROR_WORKTREE_TASK_NOT_TERMINAL,
        )
    records = await gtTaskWorktreeManager.list_for_task(task.id)
    removed = 0
    for record in records:
        if record.status != WorktreeStatus.ACTIVE:
            continue
        repo = await gtRepositoryManager.get_repository(record.repository_id)
        # 与创建互斥：删除与创建并发时，避免一边 prune 一边 add。
        async with repositoryLockService.hold(record.repository_id):
            if repo is not None:
                try:
                    await gitUtil.run_git(["worktree", "remove", "--force", record.path], cwd=repo.path)
                except Exception as exc:
                    # git 已不认这个 worktree（目录被手删/仓库搬走）时，目录仍要清理，
                    # 只记录告警而不阻断，否则用户会卡在"删不掉"的状态。
                    logger.warning("git worktree remove 失败，继续清理目录: %s", exc)
                    shutil.rmtree(record.path, ignore_errors=True)
            else:
                shutil.rmtree(record.path, ignore_errors=True)
        await gtTaskWorktreeManager.set_status(record.id, WorktreeStatus.REMOVED)
        removed += 1
    return removed


#: 单次 diff 返回的最大字符数。超过就截断并置 truncated，避免把整仓大改动塞进响应。
_MAX_DIFF_CHARS = 200_000


async def task_diff(task: GtAgentTask) -> dict:
    """返回任务分支相对集成基线的 diff（只读，供审查）。

    基准取仓库 default_branch（或当前 HEAD），范围是 `base...branch`：三点语法只比较
    分支自基点以来的改动，不会把基点之后目标分支上的其它提交混进来。
    """
    if task.repository_id is None:
        raise TogoException(
            f"任务未绑定仓库，无法生成 diff: task={task.id}", ERROR_WORKTREE_NO_REPOSITORY,
        )
    record = await gtTaskWorktreeManager.get_for_task_repo(task.id, task.repository_id)
    if record is None or record.status != WorktreeStatus.ACTIVE:
        raise TogoException(
            f"任务还没有可用 worktree，无法生成 diff: task={task.id}", ERROR_WORKTREE_NO_REPOSITORY,
        )
    repo = await gtRepositoryManager.get_repository(record.repository_id)
    if repo is None:
        raise TogoException(
            f"仓库不存在: {record.repository_id}", ERROR_WORKTREE_NO_REPOSITORY,
        )
    base = await _base_ref(repo)
    rng = f"{base}...{record.branch}"
    stat = await gitUtil.run_git(["diff", "--stat", rng], cwd=repo.path)
    diff = await gitUtil.run_git(["diff", rng], cwd=repo.path)
    truncated = len(diff) > _MAX_DIFF_CHARS
    if truncated:
        diff = diff[:_MAX_DIFF_CHARS]
    return {
        "task_id": task.id,
        "repository_id": repo.id,
        "base": base,
        "branch": record.branch,
        "stat": stat,
        "diff": diff,
        "truncated": truncated,
    }


async def list_for_task(task_id: int) -> list[dict]:
    """查询任务的 worktree 记录（供详情与排查）。"""
    records = await gtTaskWorktreeManager.list_for_task(task_id)
    return [record.to_json() for record in records]
