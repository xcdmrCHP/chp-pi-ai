"""代码仓库（`repositories`）的数据库访问。

仓库是项目的子资源：所有查询都带 `project_id`，避免跨项目误取同名仓库。
"""

from __future__ import annotations

import datetime

from model.dbModel.gtRepository import GtRepository


async def get_repository(repository_id: int) -> GtRepository | None:
    """按主键读取仓库。"""
    return await GtRepository.aio_get_or_none(GtRepository.id == repository_id)


async def get_repository_in_project(project_id: int, repository_id: int) -> GtRepository | None:
    """按项目限定读取仓库：防止用别的项目的仓库 id 越权绑定任务。"""
    return await GtRepository.aio_get_or_none(
        (GtRepository.id == repository_id) & (GtRepository.project_id == project_id)
    )


async def get_repository_by_name(project_id: int, name: str) -> GtRepository | None:
    """按项目内名称读取仓库，用于创建前查重。"""
    return await GtRepository.aio_get_or_none(
        (GtRepository.project_id == project_id) & (GtRepository.name == name)
    )


async def list_repositories(project_id: int) -> list[GtRepository]:
    """列出某项目的全部仓库，按 id 升序。"""
    return list(
        await (
            GtRepository
            .select()
            .where(GtRepository.project_id == project_id)
            .order_by(GtRepository.id)
            .aio_execute()
        )
    )


async def count_repositories(project_id: int) -> int:
    """统计项目下的仓库数量（删除项目前的提示用）。"""
    return int(await GtRepository.select().where(GtRepository.project_id == project_id).aio_count())


async def create_repository(
    *,
    project_id: int,
    name: str,
    path: str,
    default_branch: str | None = None,
) -> GtRepository:
    """插入仓库记录并回读。"""
    repository_id = await (
        GtRepository
        .insert(project_id=project_id, name=name, path=path, default_branch=default_branch)
        .aio_execute()
    )
    saved = await get_repository(int(repository_id))
    assert saved is not None, f"repository insert failed: {project_id}/{name}"
    return saved


async def update_repository(
    repository_id: int,
    *,
    name: str | None = None,
    path: str | None = None,
    default_branch: str | None = None,
    enabled: bool | None = None,
) -> GtRepository | None:
    """按传入字段更新仓库；未传的字段不动。"""
    fields: dict[str, object] = {"updated_at": datetime.datetime.now()}
    if name is not None:
        fields["name"] = name
    if path is not None:
        fields["path"] = path
    if default_branch is not None:
        fields["default_branch"] = default_branch
    if enabled is not None:
        fields["enabled"] = enabled
    await GtRepository.update(fields).where(GtRepository.id == repository_id).aio_execute()
    return await get_repository(repository_id)


async def delete_repository(repository_id: int) -> bool:
    """物理删除仓库行；是否被任务引用由服务层校验。"""
    deleted = await GtRepository.delete().where(GtRepository.id == repository_id).aio_execute()
    return bool(deleted)
