"""任务 Worktree 记录的数据库访问。"""

from __future__ import annotations

import datetime

from constants import WorktreeStatus
from model.dbModel.gtTaskWorktree import GtTaskWorktree


async def get_for_task_repo(task_id: int, repository_id: int) -> GtTaskWorktree | None:
    """读取某任务在某仓库上的 worktree 记录（唯一键范围内）。"""
    return await GtTaskWorktree.aio_get_or_none(
        (GtTaskWorktree.task_id == task_id) & (GtTaskWorktree.repository_id == repository_id)
    )


async def list_for_task(task_id: int) -> list[GtTaskWorktree]:
    """列出某任务的全部 worktree 记录。"""
    return list(
        await GtTaskWorktree.select().where(GtTaskWorktree.task_id == task_id).aio_execute()
    )


async def create(
    *,
    task_id: int,
    project_id: int,
    repository_id: int,
    path: str,
    branch: str,
    status: WorktreeStatus = WorktreeStatus.ACTIVE,
) -> GtTaskWorktree:
    """插入一条 worktree 记录并回读。"""
    record_id = await (
        GtTaskWorktree
        .insert(
            task_id=task_id, project_id=project_id, repository_id=repository_id,
            path=path, branch=branch, status=status,
        )
        .aio_execute()
    )
    saved = await GtTaskWorktree.aio_get_or_none(GtTaskWorktree.id == int(record_id))
    assert saved is not None, f"task_worktree insert failed: task={task_id}"
    return saved


async def set_status(record_id: int, status: WorktreeStatus) -> None:
    """更新 worktree 状态（移除/失败），同时刷新 updated_at。"""
    await (
        GtTaskWorktree
        .update(status=status, updated_at=datetime.datetime.now())
        .where(GtTaskWorktree.id == record_id)
        .aio_execute()
    )


async def delete_record(record_id: int) -> bool:
    """物理删除记录；用于「记录在、目录已不存在」的重建前清理。"""
    deleted = await GtTaskWorktree.delete().where(GtTaskWorktree.id == record_id).aio_execute()
    return bool(deleted)
