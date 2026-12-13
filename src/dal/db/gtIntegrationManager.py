"""集成批次与条目的数据库访问（迁移 0030）。"""

from __future__ import annotations

import datetime

from model.dbModel.gtIntegration import GtIntegrationBatch, GtIntegrationItem


async def create_batch(
    *, project_id: int, target_branch: str, note: str = "", created_by: str = "",
) -> GtIntegrationBatch:
    """创建批次记录（PENDING），回读完整行。"""
    batch_id = await (
        GtIntegrationBatch
        .insert(project_id=project_id, target_branch=target_branch, note=note, created_by=created_by)
        .aio_execute()
    )
    saved = await GtIntegrationBatch.aio_get_or_none(GtIntegrationBatch.id == int(batch_id))
    assert saved is not None, f"integration batch insert failed: project={project_id}"
    return saved


async def set_batch_status(batch_id: int, status: str) -> None:
    """更新批次整体状态。"""
    await (
        GtIntegrationBatch
        .update(status=status, updated_at=datetime.datetime.now())
        .where(GtIntegrationBatch.id == batch_id)
        .aio_execute()
    )


async def get_batch(batch_id: int) -> GtIntegrationBatch | None:
    """按主键读取批次。"""
    return await GtIntegrationBatch.aio_get_or_none(GtIntegrationBatch.id == batch_id)


async def list_batches(project_id: int, *, limit: int = 50) -> list[GtIntegrationBatch]:
    """列出项目最近的集成批次（最新在前）。"""
    return list(
        await (
            GtIntegrationBatch
            .select()
            .where(GtIntegrationBatch.project_id == project_id)
            .order_by(GtIntegrationBatch.id.desc())  # type: ignore[attr-defined]
            .limit(limit)
            .aio_execute()
        )
    )


async def create_item(
    *,
    batch_id: int,
    task_id: int,
    repository_id: int,
    source_branch: str,
    target_branch: str,
    baseline_commit: str | None = None,
) -> GtIntegrationItem:
    """创建条目；回读保证带主键。"""
    item_id = await (
        GtIntegrationItem
        .insert(
            batch_id=batch_id, task_id=task_id, repository_id=repository_id,
            source_branch=source_branch, target_branch=target_branch,
            baseline_commit=baseline_commit,
        )
        .aio_execute()
    )
    saved = await GtIntegrationItem.aio_get_or_none(GtIntegrationItem.id == int(item_id))
    assert saved is not None, f"integration item insert failed: batch={batch_id}"
    return saved


async def update_item(
    item_id: int,
    *,
    status: str | None = None,
    result_commit: str | None = None,
    baseline_commit: str | None = None,
    backup_branch: str | None = None,
    error_message: str | None = None,
) -> None:
    """按需更新条目字段（只写传入项，避免覆盖已有结果）。"""
    fields: dict[str, object] = {"updated_at": datetime.datetime.now()}
    if status is not None:
        fields["status"] = status
    if result_commit is not None:
        fields["result_commit"] = result_commit
    if baseline_commit is not None:
        fields["baseline_commit"] = baseline_commit
    if backup_branch is not None:
        fields["backup_branch"] = backup_branch
    if error_message is not None:
        fields["error_message"] = error_message
    await GtIntegrationItem.update(fields).where(GtIntegrationItem.id == item_id).aio_execute()


async def list_items(batch_id: int) -> list[GtIntegrationItem]:
    """列出批次内全部条目。"""
    return list(
        await GtIntegrationItem.select().where(GtIntegrationItem.batch_id == batch_id).aio_execute()
    )


async def get_item(item_id: int) -> GtIntegrationItem | None:
    """按主键读取条目。"""
    return await GtIntegrationItem.aio_get_or_none(GtIntegrationItem.id == item_id)