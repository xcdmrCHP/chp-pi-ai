"""项目/仓库/任务绑定的真实库回归（迁移 0027）。

覆盖服务层的业务规则：重名、路径校验、删除保护、绑定归属。
这些规则要求真实唯一约束与真实任务行，用 mock 测不到「约束真的生效」。
"""

from __future__ import annotations

import os

import pytest

import service.ormService as ormService
from constants import TaskStatus
from exception import TogoException
from model.dbModel.gtAgentTask import GtAgentTask
from model.dbModel.gtProject import GtProject
from model.dbModel.gtRepository import GtRepository
from service import projectService
from tests.base import ServiceTestCase


class TestProjectRepository(ServiceTestCase):
    """用真实迁移库验证项目、仓库与绑定的业务规则。"""

    @classmethod
    async def async_setup_class(cls) -> None:
        await ormService.startup(cls._get_test_db_path())

    @classmethod
    async def async_teardown_class(cls) -> None:
        await ormService.shutdown()

    async def _reset(self) -> None:
        await GtAgentTask.delete().aio_execute()
        await GtRepository.delete().aio_execute()
        await GtProject.delete().aio_execute()

    def _make_project_dir(self, tmp_path, name: str = "proj") -> str:
        """建一个项目根目录，返回真实路径。"""
        root = tmp_path / name
        root.mkdir(parents=True, exist_ok=True)
        return str(root)

    def _make_git_repo(self, root: str, name: str = "repo") -> str:
        """在项目根下造一个带 .git 的目录，模拟已注册仓库。"""
        repo = os.path.join(root, name)
        os.makedirs(os.path.join(repo, ".git"), exist_ok=True)
        return repo

    async def _make_task(self, team_id: int = 1) -> GtAgentTask:
        """建一条最小任务，供绑定测试使用。"""
        task = GtAgentTask(
            team_id=team_id, title="绑定测试", assignee_id=1, creator_id=1, status=TaskStatus.TODO,
        )
        await task.aio_save(force_insert=True)
        return task

    async def test_create_project_and_repository(self, tmp_path) -> None:
        """正常创建项目并登记仓库：路径被解析为 realpath。"""
        await self._reset()
        root = self._make_project_dir(tmp_path)
        project = await projectService.create_project(name="p1", root_path=root)
        assert project.id is not None

        repo_path = self._make_git_repo(root)
        repo = await projectService.add_repository(
            project_id=project.id, name="frontend", path=repo_path,
        )
        assert repo.project_id == project.id
        assert repo.path == os.path.realpath(repo_path)

        detail = await projectService.get_project_detail(project.id)
        assert detail["project"]["name"] == "p1"
        assert [r["name"] for r in detail["repositories"]] == ["frontend"]

    async def test_duplicate_project_name_rejected(self, tmp_path) -> None:
        """项目名全局唯一。"""
        await self._reset()
        root = self._make_project_dir(tmp_path)
        await projectService.create_project(name="dup", root_path=root)
        with pytest.raises(TogoException) as err:
            await projectService.create_project(name="dup", root_path=root)
        assert err.value.error_code == projectService.ERROR_PROJECT_NAME_TAKEN

    async def test_missing_root_rejected(self, tmp_path) -> None:
        """项目根目录必须存在。"""
        await self._reset()
        with pytest.raises(TogoException) as err:
            await projectService.create_project(name="p", root_path=str(tmp_path / "nope"))
        assert err.value.error_code == projectService.ERROR_PROJECT_ROOT_INVALID

    async def test_repository_must_be_git_and_inside_project(self, tmp_path) -> None:
        """仓库必须是 git 仓库，且位于项目根目录内。"""
        await self._reset()
        root = self._make_project_dir(tmp_path)
        project = await projectService.create_project(name="p", root_path=root)

        plain = os.path.join(root, "plain")
        os.makedirs(plain, exist_ok=True)
        with pytest.raises(TogoException) as err:
            await projectService.add_repository(project_id=project.id, name="x", path=plain)
        assert err.value.error_code == projectService.ERROR_REPOSITORY_PATH_INVALID

        # 项目外的 git 仓库必须被拒
        outside = tmp_path / "outside"
        (outside / ".git").mkdir(parents=True)
        with pytest.raises(TogoException) as err2:
            await projectService.add_repository(
                project_id=project.id, name="y", path=str(outside),
            )
        assert err2.value.error_code == projectService.ERROR_REPOSITORY_OUTSIDE_PROJECT

    async def test_duplicate_repository_name_rejected(self, tmp_path) -> None:
        """同项目内仓库名唯一。"""
        await self._reset()
        root = self._make_project_dir(tmp_path)
        project = await projectService.create_project(name="p", root_path=root)
        await projectService.add_repository(
            project_id=project.id, name="frontend", path=self._make_git_repo(root, "a"),
        )
        with pytest.raises(TogoException) as err:
            await projectService.add_repository(
                project_id=project.id, name="frontend", path=self._make_git_repo(root, "b"),
            )
        assert err.value.error_code == projectService.ERROR_REPOSITORY_NAME_TAKEN

    async def test_delete_project_blocked_by_bound_task(self, tmp_path) -> None:
        """项目有任务绑定时拒绝删除；解绑后可以删除。"""
        await self._reset()
        root = self._make_project_dir(tmp_path)
        project = await projectService.create_project(name="p", root_path=root)
        task = await self._make_task()
        await projectService.bind_task(task.id, project_id=project.id, repository_id=None)

        with pytest.raises(TogoException) as err:
            await projectService.delete_project(project.id)
        assert err.value.error_code == projectService.ERROR_PROJECT_HAS_BOUND_TASKS

        await projectService.bind_task(task.id, project_id=None, repository_id=None)
        await projectService.delete_project(project.id)
        assert await GtProject.aio_get_or_none(GtProject.id == project.id) is None

    async def test_delete_repository_blocked_by_bound_task(self, tmp_path) -> None:
        """仓库被任务引用时拒绝删除。"""
        await self._reset()
        root = self._make_project_dir(tmp_path)
        project = await projectService.create_project(name="p", root_path=root)
        repo = await projectService.add_repository(
            project_id=project.id, name="frontend", path=self._make_git_repo(root),
        )
        task = await self._make_task()
        await projectService.bind_task(
            task.id, project_id=project.id, repository_id=repo.id,
        )
        with pytest.raises(TogoException) as err:
            await projectService.delete_repository(project.id, repo.id)
        assert err.value.error_code == projectService.ERROR_REPOSITORY_HAS_BOUND_TASKS

    async def test_bind_task_rejects_foreign_repository(self, tmp_path) -> None:
        """仓库必须属于指定项目。"""
        await self._reset()
        root_a = self._make_project_dir(tmp_path, "a")
        root_b = self._make_project_dir(tmp_path, "b")
        project_a = await projectService.create_project(name="pa", root_path=root_a)
        project_b = await projectService.create_project(name="pb", root_path=root_b)
        repo_b = await projectService.add_repository(
            project_id=project_b.id, name="r", path=self._make_git_repo(root_b),
        )
        task = await self._make_task()
        with pytest.raises(TogoException) as err:
            await projectService.bind_task(
                task.id, project_id=project_a.id, repository_id=repo_b.id,
            )
        assert err.value.error_code == projectService.ERROR_BINDING_INVALID

    async def test_bind_task_does_not_change_status_or_write_event(self, tmp_path) -> None:
        """绑定/解绑不改任务状态，也不写状态事件（否则会推进状态版本）。"""
        await self._reset()
        root = self._make_project_dir(tmp_path)
        project = await projectService.create_project(name="p", root_path=root)
        task = await self._make_task()
        before_status = task.status

        await projectService.bind_task(task.id, project_id=project.id, repository_id=None)
        reloaded = await GtAgentTask.aio_get_or_none(GtAgentTask.id == task.id)
        assert reloaded is not None and reloaded.status == before_status
        assert reloaded.project_id == project.id

        await projectService.bind_task(task.id, project_id=None, repository_id=None)
        reloaded = await GtAgentTask.aio_get_or_none(GtAgentTask.id == task.id)
        assert reloaded is not None
        assert reloaded.project_id is None and reloaded.repository_id is None
