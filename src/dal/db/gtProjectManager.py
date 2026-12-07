"""项目（`projects`）的数据库访问。

只做纯 CRUD：路径是否合法、能否删除这些业务判断放在 `projectService`，
DAL 不读文件系统、不抛业务错误码。
"""

from __future__ import annotations

import datetime

from model.dbModel.gtProject import GtProject


async def get_project(project_id: int) -> GtProject | None:
    """按主键读取项目。"""
    return await GtProject.aio_get_or_none(GtProject.id == project_id)


async def get_project_by_name(name: str) -> GtProject | None:
    """按名字读取项目；名字全局唯一，用于创建前查重。"""
    return await GtProject.aio_get_or_none(GtProject.name == name)


async def list_projects() -> list[GtProject]:
    """列出全部项目，按创建顺序升序，供列表页展示。"""
    return list(await GtProject.select().order_by(GtProject.id).aio_execute())


async def create_project(
    *, name: str, root_path: str, description: str = "",
) -> GtProject:
    """插入一条项目记录并回读（回读保证返回带主键与默认时间戳的完整行）。"""
    project_id = await (
        GtProject
        .insert(name=name, root_path=root_path, description=description)
        .aio_execute()
    )
    saved = await get_project(int(project_id))
    assert saved is not None, f"project insert failed: name={name}"
    return saved


async def update_project(
    project_id: int,
    *,
    name: str | None = None,
    root_path: str | None = None,
    description: str | None = None,
) -> GtProject | None:
    """按传入字段更新项目；未传的字段不动。返回更新后的行。"""
    fields: dict[str, object] = {"updated_at": datetime.datetime.now()}
    if name is not None:
        fields["name"] = name
    if root_path is not None:
        fields["root_path"] = root_path
    if description is not None:
        fields["description"] = description
    await GtProject.update(fields).where(GtProject.id == project_id).aio_execute()
    return await get_project(project_id)


async def delete_project(project_id: int) -> bool:
    """物理删除项目行；是否允许删除由服务层先校验。返回是否确有删除。"""
    deleted = await GtProject.delete().where(GtProject.id == project_id).aio_execute()
    return bool(deleted)
