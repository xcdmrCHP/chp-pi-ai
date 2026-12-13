"""项目文档与版本的数据库访问（迁移 0031）。"""

from __future__ import annotations

import datetime

from model.dbModel.gtDocument import GtDocument, GtDocumentVersion


async def get_document(document_id: int) -> GtDocument | None:
    """按主键读取文档。"""
    return await GtDocument.aio_get_or_none(GtDocument.id == document_id)


async def get_document_by_title(project_id: int, title: str) -> GtDocument | None:
    """按项目内标题读取，用于创建前查重。"""
    return await GtDocument.aio_get_or_none(
        (GtDocument.project_id == project_id) & (GtDocument.title == title)
    )


async def list_documents(project_id: int) -> list[GtDocument]:
    """列出项目的文档（按 id 升序）。"""
    return list(
        await GtDocument.select().where(GtDocument.project_id == project_id).order_by(GtDocument.id).aio_execute()
    )


async def create_document(*, project_id: int, title: str, created_by: str = "") -> GtDocument:
    """插入文档（不含正文），回读完整行。"""
    doc_id = await GtDocument.insert(project_id=project_id, title=title, created_by=created_by).aio_execute()
    saved = await get_document(int(doc_id))
    assert saved is not None, f"document insert failed: {project_id}/{title}"
    return saved


async def touch_document(document_id: int) -> None:
    """更新文档的 updated_at（新版本写入后调用，便于按最近修改排序）。"""
    await (
        GtDocument
        .update(updated_at=datetime.datetime.now())
        .where(GtDocument.id == document_id)
        .aio_execute()
    )


async def delete_document(document_id: int) -> None:
    """删除文档及其全部版本（文档没有独立生命周期，版本随文档清理）。"""
    await GtDocumentVersion.delete().where(GtDocumentVersion.document_id == document_id).aio_execute()
    await GtDocument.delete().where(GtDocument.id == document_id).aio_execute()


async def latest_version(document_id: int) -> GtDocumentVersion | None:
    """文档最新版本；没有版本时返回 None。"""
    return await (
        GtDocumentVersion
        .select()
        .where(GtDocumentVersion.document_id == document_id)
        # version_no 在类型层被当作 int，`.desc()` 只能在实际字段描述符上调用；
        # 与 gtTaskRunManager 里同样写法保持一致。
        .order_by(GtDocumentVersion.version_no.desc())  # type: ignore[attr-defined]
        .aio_first()
    )


async def get_version(document_id: int, version_no: int) -> GtDocumentVersion | None:
    """按版本号读取快照。"""
    return await GtDocumentVersion.aio_get_or_none(
        (GtDocumentVersion.document_id == document_id) & (GtDocumentVersion.version_no == version_no)
    )


async def list_versions(document_id: int) -> list[GtDocumentVersion]:
    """列出版本元信息（含正文；文档规模有限，不做分页）。"""
    return list(
        await (
            GtDocumentVersion
            .select()
            .where(GtDocumentVersion.document_id == document_id)
            .order_by(GtDocumentVersion.version_no.asc())  # type: ignore[attr-defined]
            .aio_execute()
        )
    )


async def create_version(
    *, document_id: int, version_no: int, content: str, note: str = "", created_by: str = "",
) -> GtDocumentVersion:
    """插入一个不可变版本快照。"""
    version_id = await (
        GtDocumentVersion
        .insert(
            document_id=document_id, version_no=version_no, content=content,
            note=note, created_by=created_by,
        )
        .aio_execute()
    )
    saved = await GtDocumentVersion.aio_get_or_none(GtDocumentVersion.id == int(version_id))
    assert saved is not None, f"document version insert failed: {document_id} v{version_no}"
    return saved