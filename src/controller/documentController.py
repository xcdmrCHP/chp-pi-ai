"""项目文档知识接口（批次 4：版本化文档）。

只做参数解析与错误透传；版本号、标题唯一性等规则在 `documentService`。
"""
from __future__ import annotations

from pydantic import BaseModel

from controller.baseController import BaseHandler
from service import documentService


class DocumentCreateRequest(BaseModel):
    """创建文档：标题必填，正文可为空（仍会产生第 1 版）。"""

    title: str
    content: str = ""
    note: str = ""
    created_by: str = ""


class DocumentVersionRequest(BaseModel):
    """新增版本：正文整份保存，note 说明本次修改。"""

    content: str
    note: str = ""
    created_by: str = ""


class DocumentListHandler(BaseHandler):
    """GET /projects/<id>/documents.json - 项目文档列表"""

    async def get(self, project_id_str: str) -> None:
        documents = await documentService.list_documents(int(project_id_str))
        self.return_success(documents=documents)


class DocumentCreateHandler(BaseHandler):
    """POST /projects/<id>/documents/create.json - 新建文档"""

    async def post(self, project_id_str: str) -> None:
        request = self.parse_request(DocumentCreateRequest)
        self.return_success(**await documentService.create_document(
            project_id=int(project_id_str),
            title=request.title,
            content=request.content,
            note=request.note,
            created_by=request.created_by,
        ))


class DocumentDetailHandler(BaseHandler):
    """GET/DELETE /documents/<id>.json - 文档详情（默认最新版本）与删除。

    删除会连带删除全部版本：版本没有独立生命周期，留着会变成无主数据。
    """

    async def get(self, document_id_str: str) -> None:
        raw_version = self.get_query_argument("version", None)
        version_no = int(raw_version) if raw_version not in (None, "") else None
        self.return_success(**await documentService.get_document(
            int(document_id_str), version_no=version_no,
        ))

    async def delete(self, document_id_str: str) -> None:
        await documentService.delete_document(int(document_id_str))
        self.return_success()


class DocumentVersionCreateHandler(BaseHandler):
    """POST /documents/<id>/versions/create.json - 新增版本"""

    async def post(self, document_id_str: str) -> None:
        request = self.parse_request(DocumentVersionRequest)
        self.return_success(**await documentService.add_version(
            int(document_id_str),
            content=request.content,
            note=request.note,
            created_by=request.created_by,
        ))
