"""项目文档知识的业务层（批次 4：版本化文档）。

规则：
- 编辑永远新增版本，不覆盖历史；版本号在文档内单调递增。
- 同一项目里标题唯一；跨项目可同名。
- 删除文档会连带删除版本（版本没有独立生命周期），需在调用方确认。
"""

from __future__ import annotations

import logging

from dal.db import gtDocumentManager, gtProjectManager
from exception import TogoException
from model.dbModel.gtDocument import GtDocument, GtDocumentVersion

logger = logging.getLogger(__name__)

ERROR_DOCUMENT_NOT_FOUND = "document_not_found"
ERROR_DOCUMENT_TITLE_TAKEN = "document_title_taken"
ERROR_DOCUMENT_TITLE_INVALID = "document_title_invalid"
ERROR_DOCUMENT_VERSION_NOT_FOUND = "document_version_not_found"
ERROR_DOCUMENT_PROJECT_NOT_FOUND = "document_project_not_found"


async def create_document(
    *, project_id: int, title: str, content: str = "", note: str = "", created_by: str = "",
) -> dict:
    """创建文档并写入第 1 版；正文为空也建一个版本，保证"文档一定有版本"这条不变量。"""
    project = await gtProjectManager.get_project(project_id)
    if project is None:
        raise TogoException(f"项目不存在: {project_id}", ERROR_DOCUMENT_PROJECT_NOT_FOUND)

    clean_title = (title or "").strip()
    if not clean_title:
        raise TogoException("文档标题不能为空", ERROR_DOCUMENT_TITLE_INVALID)
    if await gtDocumentManager.get_document_by_title(project_id, clean_title) is not None:
        raise TogoException(f"文档标题已存在: {clean_title}", ERROR_DOCUMENT_TITLE_TAKEN)

    document = await gtDocumentManager.create_document(
        project_id=project_id, title=clean_title, created_by=created_by,
    )
    version = await gtDocumentManager.create_version(
        document_id=document.id, version_no=1, content=content,
        note=note or "初始版本", created_by=created_by,
    )
    logger.info("文档已创建: id=%s project=%s title=%s", document.id, project_id, document.title)
    return {"document": document.to_json(), "version": version.to_json()}


async def add_version(
    document_id: int, *, content: str, note: str = "", created_by: str = "",
) -> dict:
    """新增一个版本：读取当前最大版本号 +1，正文整份保存（不做行级 diff，避免合并歧义）。"""
    document = await gtDocumentManager.get_document(document_id)
    if document is None:
        raise TogoException(f"文档不存在: {document_id}", ERROR_DOCUMENT_NOT_FOUND)

    latest = await gtDocumentManager.latest_version(document_id)
    next_no = 1 if latest is None else int(latest.version_no) + 1
    version = await gtDocumentManager.create_version(
        document_id=document_id, version_no=next_no, content=content,
        note=note, created_by=created_by,
    )
    await gtDocumentManager.touch_document(document_id)
    logger.info("文档新版本: id=%s version=%s", document_id, next_no)
    return {"document": document.to_json(), "version": version.to_json()}


async def get_document(document_id: int, *, version_no: int | None = None) -> dict:
    """读取文档；给 version_no 时返回该历史快照，否则返回最新版本。"""
    document = await gtDocumentManager.get_document(document_id)
    if document is None:
        raise TogoException(f"文档不存在: {document_id}", ERROR_DOCUMENT_NOT_FOUND)

    if version_no is None:
        version: GtDocumentVersion | None = await gtDocumentManager.latest_version(document_id)
    else:
        version = await gtDocumentManager.get_version(document_id, version_no)
        if version is None:
            raise TogoException(
                f"文档版本不存在: {document_id} v{version_no}", ERROR_DOCUMENT_VERSION_NOT_FOUND,
            )
    versions = await gtDocumentManager.list_versions(document_id)
    return {
        "document": document.to_json(),
        "version": version.to_json() if version is not None else None,
        # 只返回版本元信息（不含正文），列表页不必传大段正文。
        "versions": [
            {
                "version_no": v.version_no,
                "note": v.note,
                "created_by": v.created_by,
                "created_at": v.created_at,
            }
            for v in versions
        ],
    }


async def list_documents(project_id: int) -> list[dict]:
    """项目文档列表：附最新版本号与标题，便于列表展示与按最近修改排序。"""
    project = await gtProjectManager.get_project(project_id)
    if project is None:
        raise TogoException(f"项目不存在: {project_id}", ERROR_DOCUMENT_PROJECT_NOT_FOUND)
    result: list[dict] = []
    for document in await gtDocumentManager.list_documents(project_id):
        latest = await gtDocumentManager.latest_version(document.id)
        payload = document.to_json()
        payload["latest_version"] = latest.version_no if latest is not None else 0
        result.append(payload)
    return result


async def delete_document(document_id: int) -> None:
    """删除文档与全部版本。"""
    document = await gtDocumentManager.get_document(document_id)
    if document is None:
        raise TogoException(f"文档不存在: {document_id}", ERROR_DOCUMENT_NOT_FOUND)
    await gtDocumentManager.delete_document(document_id)
    logger.info("文档已删除: id=%s title=%s", document_id, document.title)
