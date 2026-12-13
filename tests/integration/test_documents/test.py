"""项目文档版本化的真实库回归（批次 4）。"""

from __future__ import annotations

import pytest

import service.ormService as ormService
from exception import TogoException
from model.dbModel.gtDocument import GtDocument, GtDocumentVersion
from model.dbModel.gtProject import GtProject
from service import documentService
from tests.base import ServiceTestCase


class TestDocuments(ServiceTestCase):
    """验证版本只增不改、历史可读、标题唯一与删除级联。"""

    @classmethod
    async def async_setup_class(cls) -> None:
        await ormService.startup(cls._get_test_db_path())

    @classmethod
    async def async_teardown_class(cls) -> None:
        await ormService.shutdown()

    async def _reset(self) -> None:
        await GtDocumentVersion.delete().aio_execute()
        await GtDocument.delete().aio_execute()
        await GtProject.delete().aio_execute()

    async def _project(self, name: str = "p") -> GtProject:
        """直接建项目行（文档服务只校验存在性）。"""
        project = GtProject(name=name, root_path=f"/tmp/{name}", description="")
        await project.aio_save(force_insert=True)
        return project

    async def test_create_makes_first_version(self) -> None:
        """创建文档即产生第 1 版，正文可读。"""
        await self._reset()
        project = await self._project()
        result = await documentService.create_document(
            project_id=project.id, title="架构", content="v1 正文", created_by="owner",
        )
        assert result["version"]["version_no"] == 1
        detail = await documentService.get_document(result["document"]["id"])
        assert detail["version"]["content"] == "v1 正文"
        assert len(detail["versions"]) == 1

    async def test_add_version_keeps_history(self) -> None:
        """加版本后版本号递增，旧版本仍可按号读取（历史不被覆盖）。"""
        await self._reset()
        project = await self._project()
        created = await documentService.create_document(project_id=project.id, title="d", content="v1")
        doc_id = created["document"]["id"]
        await documentService.add_version(doc_id, content="v2", note="修订")

        latest = await documentService.get_document(doc_id)
        assert latest["version"]["version_no"] == 2
        assert latest["version"]["content"] == "v2"
        old = await documentService.get_document(doc_id, version_no=1)
        assert old["version"]["content"] == "v1"
        assert [v["version_no"] for v in latest["versions"]] == [1, 2]

    async def test_duplicate_title_rejected(self) -> None:
        """同项目标题唯一；跨项目允许同名。"""
        await self._reset()
        p1 = await self._project("p1")
        p2 = await self._project("p2")
        await documentService.create_document(project_id=p1.id, title="同名", content="")
        with pytest.raises(TogoException) as err:
            await documentService.create_document(project_id=p1.id, title="同名", content="")
        assert err.value.error_code == documentService.ERROR_DOCUMENT_TITLE_TAKEN
        # 另一个项目可同名
        await documentService.create_document(project_id=p2.id, title="同名", content="")

    async def test_missing_project_rejected(self) -> None:
        """项目不存在时明确拒绝，不落孤立文档。"""
        await self._reset()
        with pytest.raises(TogoException) as err:
            await documentService.create_document(project_id=999, title="x", content="")
        assert err.value.error_code == documentService.ERROR_DOCUMENT_PROJECT_NOT_FOUND

    async def test_delete_removes_versions(self) -> None:
        """删除文档连带删除版本，不留无主数据。"""
        await self._reset()
        project = await self._project()
        created = await documentService.create_document(project_id=project.id, title="x", content="v1")
        doc_id = created["document"]["id"]
        await documentService.delete_document(doc_id)
        assert await GtDocument.select().aio_count() == 0
        assert await GtDocumentVersion.select().aio_count() == 0

    async def test_unknown_version_rejected(self) -> None:
        """读取不存在的版本号应明确报错，不能静默返回最新版。"""
        await self._reset()
        project = await self._project()
        created = await documentService.create_document(project_id=project.id, title="x", content="v1")
        with pytest.raises(TogoException) as err:
            await documentService.get_document(created["document"]["id"], version_no=9)
        assert err.value.error_code == documentService.ERROR_DOCUMENT_VERSION_NOT_FOUND
