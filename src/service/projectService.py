"""项目与代码仓库的业务层（批次 3-A：只做元数据与任务绑定）。

本层只回答“这个项目/仓库能不能建、能不能删、任务能绑到哪”，
**不创建 Worktree、不改 Agent 执行目录、不碰 git 操作**——那些属于后续批次。

路径类校验统一走 `_resolve_within`：用 `realpath` 消掉符号链接后再比较，
因为 `os.path.abspath` 不解析软链，`root/link -> /etc` 这种构造能让仓库路径
名义上在项目内、实际指到项目外。
"""

from __future__ import annotations

import logging
import os

from dal.db import (
    gtAgentTaskManager,
    gtProjectManager,
    gtRepositoryManager,
)
from exception import TogoException
from model.dbModel.gtProject import GtProject
from model.dbModel.gtRepository import GtRepository

logger = logging.getLogger(__name__)

# 错误码集中定义：前端与测试都依赖这些字符串，散落各处容易拼错。
ERROR_PROJECT_NOT_FOUND = "project_not_found"
ERROR_PROJECT_NAME_TAKEN = "project_name_taken"
ERROR_PROJECT_ROOT_INVALID = "project_root_invalid"
ERROR_PROJECT_HAS_BOUND_TASKS = "project_has_bound_tasks"
ERROR_REPOSITORY_NOT_FOUND = "repository_not_found"
ERROR_REPOSITORY_NAME_TAKEN = "repository_name_taken"
ERROR_REPOSITORY_PATH_INVALID = "repository_path_invalid"
ERROR_REPOSITORY_OUTSIDE_PROJECT = "repository_outside_project"
ERROR_REPOSITORY_HAS_BOUND_TASKS = "repository_has_bound_tasks"
ERROR_TASK_NOT_FOUND = "task_not_found"
ERROR_BINDING_INVALID = "task_binding_invalid"


def _require_dir(path: str, *, error_code: str, what: str) -> str:
    """校验路径存在且是目录，返回 realpath。

    返回 realpath 而不是原串：后续的“是否在项目内”比较必须基于解析过软链的绝对路径。
    """
    if not isinstance(path, str) or not path.strip():
        raise TogoException(f"{what}路径不能为空", error_code)
    resolved = os.path.realpath(os.path.abspath(path.strip()))
    if not os.path.isdir(resolved):
        raise TogoException(f"{what}目录不存在或不是目录: {resolved}", error_code)
    return resolved


def _is_within(child: str, parent: str) -> bool:
    """判断 child 是否就是 parent 或在其内部（都用 realpath 后的绝对路径）。

    用 `commonpath` 而不是字符串前缀：`/a/bc` 不应被当成在 `/a/b` 之内。
    """
    try:
        return os.path.commonpath([child, parent]) == parent
    except ValueError:
        # 不同盘符（Windows）比较时 commonpath 会抛 ValueError，视为不在范围内。
        return False


def _is_git_repository(path: str) -> bool:
    """判断目录是不是 git 仓库：普通仓库有 `.git` 目录，worktree/submodule 可能是 `.git` 文件。"""
    return os.path.exists(os.path.join(path, ".git"))


async def _count_bound_tasks(*, project_id: int | None = None, repository_id: int | None = None) -> int:
    """统计绑定到指定项目/仓库的任务数，删除前用它决定是否放行。"""
    return await gtAgentTaskManager.count_tasks_by_binding(
        project_id=project_id, repository_id=repository_id,
    )


# ─── 项目 ────────────────────────────────────────────────────────────────

async def create_project(*, name: str, root_path: str, description: str = "") -> GtProject:
    """创建项目：名字唯一、根目录必须存在。"""
    clean_name = (name or "").strip()
    if not clean_name:
        raise TogoException("项目名不能为空", ERROR_PROJECT_NAME_TAKEN)
    if await gtProjectManager.get_project_by_name(clean_name) is not None:
        raise TogoException(f"项目名已存在: {clean_name}", ERROR_PROJECT_NAME_TAKEN)

    resolved_root = _require_dir(root_path, error_code=ERROR_PROJECT_ROOT_INVALID, what="项目根")
    project = await gtProjectManager.create_project(
        name=clean_name, root_path=resolved_root, description=description or "",
    )
    logger.info("项目已创建: id=%s name=%s root=%s", project.id, project.name, project.root_path)
    return project


async def update_project(
    project_id: int,
    *,
    name: str | None = None,
    root_path: str | None = None,
    description: str | None = None,
) -> GtProject:
    """更新项目。改名要重新查重；改根目录要重新校验，且不能让已登记的仓库跑出根目录。"""
    project = await gtProjectManager.get_project(project_id)
    if project is None:
        raise TogoException(f"项目不存在: {project_id}", ERROR_PROJECT_NOT_FOUND)

    clean_name = None
    if name is not None:
        clean_name = name.strip()
        if not clean_name:
            raise TogoException("项目名不能为空", ERROR_PROJECT_NAME_TAKEN)
        existing = await gtProjectManager.get_project_by_name(clean_name)
        if existing is not None and existing.id != project_id:
            raise TogoException(f"项目名已存在: {clean_name}", ERROR_PROJECT_NAME_TAKEN)

    resolved_root = None
    if root_path is not None:
        resolved_root = _require_dir(root_path, error_code=ERROR_PROJECT_ROOT_INVALID, what="项目根")
        # 改根目录前检查所有已登记仓库仍在新根目录内，避免升级后出现“仓库在项目外”。
        for repo in await gtRepositoryManager.list_repositories(project_id):
            if not _is_within(repo.path, resolved_root):
                raise TogoException(
                    f"仓库 {repo.name} 不在新的项目根目录内: {repo.path}",
                    ERROR_REPOSITORY_OUTSIDE_PROJECT,
                )

    updated = await gtProjectManager.update_project(
        project_id, name=clean_name, root_path=resolved_root, description=description,
    )
    assert updated is not None
    return updated


async def delete_project(project_id: int) -> None:
    """删除项目。仍有任务绑定该项目时拒绝，避免任务指向不存在的项目。

    不选级联解绑：解绑会让任务静默失去项目归属与后续 Worktree 依据，
    这类“看起来删成功了、实际改了别的记录”的行为最难追查。
    """
    project = await gtProjectManager.get_project(project_id)
    if project is None:
        raise TogoException(f"项目不存在: {project_id}", ERROR_PROJECT_NOT_FOUND)
    bound = await _count_bound_tasks(project_id=project_id)
    if bound > 0:
        raise TogoException(
            f"项目仍有 {bound} 个任务绑定，无法删除: {project_id}",
            ERROR_PROJECT_HAS_BOUND_TASKS,
        )
    # 项目内的仓库记录随项目一起清理：它们没有独立生命周期，留着会成为孤儿。
    for repo in await gtRepositoryManager.list_repositories(project_id):
        await gtRepositoryManager.delete_repository(repo.id)
    await gtProjectManager.delete_project(project_id)
    logger.info("项目已删除: id=%s name=%s", project_id, project.name)


# ─── 仓库 ────────────────────────────────────────────────────────────────

async def add_repository(
    *,
    project_id: int,
    name: str,
    path: str,
    default_branch: str | None = None,
) -> GtRepository:
    """在项目下登记 git 仓库：路径须存在、是 git 仓库、且位于项目根目录之内。"""
    project = await gtProjectManager.get_project(project_id)
    if project is None:
        raise TogoException(f"项目不存在: {project_id}", ERROR_PROJECT_NOT_FOUND)

    clean_name = (name or "").strip()
    if not clean_name:
        raise TogoException("仓库名不能为空", ERROR_REPOSITORY_NAME_TAKEN)
    if await gtRepositoryManager.get_repository_by_name(project_id, clean_name) is not None:
        raise TogoException(f"仓库名已存在: {clean_name}", ERROR_REPOSITORY_NAME_TAKEN)

    resolved_path = _require_dir(path, error_code=ERROR_REPOSITORY_PATH_INVALID, what="仓库")
    if not _is_git_repository(resolved_path):
        raise TogoException(
            f"目录不是 git 仓库（缺少 .git）: {resolved_path}", ERROR_REPOSITORY_PATH_INVALID,
        )
    if not _is_within(resolved_path, project.root_path):
        raise TogoException(
            f"仓库路径必须位于项目根目录内: {resolved_path}", ERROR_REPOSITORY_OUTSIDE_PROJECT,
        )

    repository = await gtRepositoryManager.create_repository(
        project_id=project_id, name=clean_name, path=resolved_path,
        default_branch=(default_branch or None),
    )
    logger.info("仓库已登记: id=%s project=%s name=%s", repository.id, project_id, repository.name)
    return repository


async def update_repository(
    project_id: int,
    repository_id: int,
    *,
    name: str | None = None,
    path: str | None = None,
    default_branch: str | None = None,
    enabled: bool | None = None,
) -> GtRepository:
    """更新仓库。改名查重、改路径要与项目根目录一致。"""
    project = await gtProjectManager.get_project(project_id)
    if project is None:
        raise TogoException(f"项目不存在: {project_id}", ERROR_PROJECT_NOT_FOUND)
    repository = await gtRepositoryManager.get_repository_in_project(project_id, repository_id)
    if repository is None:
        raise TogoException(f"仓库不存在: {repository_id}", ERROR_REPOSITORY_NOT_FOUND)

    clean_name = None
    if name is not None:
        clean_name = name.strip()
        if not clean_name:
            raise TogoException("仓库名不能为空", ERROR_REPOSITORY_NAME_TAKEN)
        existing = await gtRepositoryManager.get_repository_by_name(project_id, clean_name)
        if existing is not None and existing.id != repository_id:
            raise TogoException(f"仓库名已存在: {clean_name}", ERROR_REPOSITORY_NAME_TAKEN)

    resolved_path = None
    if path is not None:
        resolved_path = _require_dir(path, error_code=ERROR_REPOSITORY_PATH_INVALID, what="仓库")
        if not _is_git_repository(resolved_path):
            raise TogoException(
                f"目录不是 git 仓库（缺少 .git）: {resolved_path}", ERROR_REPOSITORY_PATH_INVALID,
            )
        if not _is_within(resolved_path, project.root_path):
            raise TogoException(
                f"仓库路径必须位于项目根目录内: {resolved_path}", ERROR_REPOSITORY_OUTSIDE_PROJECT,
            )

    updated = await gtRepositoryManager.update_repository(
        repository_id, name=clean_name, path=resolved_path,
        default_branch=default_branch, enabled=enabled,
    )
    assert updated is not None
    return updated


async def delete_repository(project_id: int, repository_id: int) -> None:
    """删除仓库。被任务引用时拒绝，避免任务指向不存在的仓库。"""
    repository = await gtRepositoryManager.get_repository_in_project(project_id, repository_id)
    if repository is None:
        raise TogoException(f"仓库不存在: {repository_id}", ERROR_REPOSITORY_NOT_FOUND)
    bound = await _count_bound_tasks(repository_id=repository_id)
    if bound > 0:
        raise TogoException(
            f"仓库仍有 {bound} 个任务引用，无法删除: {repository_id}",
            ERROR_REPOSITORY_HAS_BOUND_TASKS,
        )
    await gtRepositoryManager.delete_repository(repository_id)
    logger.info("仓库已删除: id=%s project=%s", repository_id, project_id)


# ─── 任务绑定 ────────────────────────────────────────────────────────────

async def bind_task(
    task_id: int,
    *,
    project_id: int | None,
    repository_id: int | None,
) -> dict:
    """设置或清除任务的项目/仓库绑定。

    绑定不是状态流转，**不写任务状态事件**：它不改变 from/to 状态，若写进事件时间线，
    会让状态版本号被无关变更推进，破坏任务效果的身份判定。
    `project_id=None` 表示解绑；给 repository 时必须同时给 project，且仓库属于该项目。
    """
    task = await gtAgentTaskManager.get_task(task_id)
    if task is None:
        raise TogoException(f"任务不存在: {task_id}", ERROR_TASK_NOT_FOUND)

    if project_id is None:
        if repository_id is not None:
            raise TogoException("指定仓库时必须同时指定项目", ERROR_BINDING_INVALID)
        await gtAgentTaskManager.set_task_binding(task_id, project_id=None, repository_id=None)
        return {"task_id": task_id, "project_id": None, "repository_id": None}

    project = await gtProjectManager.get_project(project_id)
    if project is None:
        raise TogoException(f"项目不存在: {project_id}", ERROR_PROJECT_NOT_FOUND)

    if repository_id is not None:
        repository = await gtRepositoryManager.get_repository_in_project(project_id, repository_id)
        if repository is None:
            raise TogoException(
                f"仓库 {repository_id} 不属于项目 {project_id}", ERROR_BINDING_INVALID,
            )

    await gtAgentTaskManager.set_task_binding(
        task_id, project_id=project_id, repository_id=repository_id,
    )
    logger.info(
        "任务绑定已更新: task=%s project=%s repository=%s", task_id, project_id, repository_id,
    )
    return {"task_id": task_id, "project_id": project_id, "repository_id": repository_id}


async def get_project_detail(project_id: int) -> dict:
    """项目详情：含仓库列表，供详情页与创建后的回显使用。"""
    project = await gtProjectManager.get_project(project_id)
    if project is None:
        raise TogoException(f"项目不存在: {project_id}", ERROR_PROJECT_NOT_FOUND)
    repositories = await gtRepositoryManager.list_repositories(project_id)
    return {
        "project": project.to_json(),
        "repositories": [repo.to_json() for repo in repositories],
    }


async def list_projects() -> list[dict]:
    """项目列表：附带仓库数量，避免列表页对每个项目再发一次请求。"""
    result: list[dict] = []
    for project in await gtProjectManager.list_projects():
        payload = project.to_json()
        payload["repository_count"] = await gtRepositoryManager.count_repositories(project.id)
        result.append(payload)
    return result
