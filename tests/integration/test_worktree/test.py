"""任务级 Worktree 的真实 git 回归（批次 3-B-1）。

用临时目录造真实 git 仓库，验证创建/复用/重建/清理与 cwd 选择。
不启动 Pi Runtime：只测 worktree 服务与驱动选目录的逻辑。
"""

from __future__ import annotations

import os
import subprocess

import pytest

import service.ormService as ormService
from constants import ScheduleJobType, TaskStatus, WorktreeStatus
from exception import TogoException
from model.dbModel.gtAgentTask import GtAgentTask
from model.dbModel.gtProject import GtProject
from model.dbModel.gtRepository import GtRepository
from model.dbModel.gtTaskWorktree import GtTaskWorktree
from model.dbModel.gtRepositoryLock import GtRepositoryLock
from service import projectService, worktreeService
from tests.base import ServiceTestCase


def _git(args: list[str], cwd: str) -> None:
    """在测试里直接跑 git（用 -c 注入身份，避免依赖全局配置）。"""
    subprocess.run(
        ["git", "-c", "user.email=t@example.com", "-c", "user.name=t", *args],
        cwd=cwd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


class TestWorktree(ServiceTestCase):
    """真实 git 仓库下的 worktree 生命周期。"""

    @classmethod
    async def async_setup_class(cls) -> None:
        await ormService.startup(cls._get_test_db_path())

    @classmethod
    async def async_teardown_class(cls) -> None:
        await ormService.shutdown()

    async def _reset(self) -> None:
        await GtRepositoryLock.delete().aio_execute()
        await GtRepositoryLock.delete().aio_execute()
        await GtTaskWorktree.delete().aio_execute()
        await GtAgentTask.delete().aio_execute()
        await GtRepository.delete().aio_execute()
        await GtProject.delete().aio_execute()

    def _init_repo(self, root: str, name: str = "frontend") -> str:
        """在项目目录下建一个至少有 1 个提交的 git 仓库（worktree 需要可解析的 HEAD）。"""
        repo = os.path.join(root, name)
        os.makedirs(repo, exist_ok=True)
        _git(["init", "-q", "-b", "main"], repo)
        with open(os.path.join(repo, "README.md"), "w", encoding="utf-8") as f:
            f.write("# demo\n")
        _git(["add", "."], repo)
        _git(["commit", "-q", "-m", "init"], repo)
        return repo

    async def _setup_project_repo_task(self, tmp_path, monkeypatch, *, bind: bool = True):
        """建项目+仓库+任务，并把 worktree 根指向临时目录。"""
        await self._reset()
        monkeypatch.setattr(worktreeService, "container_enabled", lambda: False)
        monkeypatch.setattr(
            worktreeService, "_worktree_root", lambda: str(tmp_path / "worktrees"),
        )
        root = tmp_path / "proj"
        root.mkdir()
        project = await projectService.create_project(name="p", root_path=str(root))
        repo_path = self._init_repo(str(root))
        repo = await projectService.add_repository(
            project_id=project.id, name="frontend", path=repo_path,
        )
        task = GtAgentTask(
            team_id=1, title="t", assignee_id=1, creator_id=1, status=TaskStatus.IN_PROGRESS,
        )
        await task.aio_save(force_insert=True)
        if bind:
            await projectService.bind_task(
                task.id, project_id=project.id, repository_id=repo.id,
            )
            reloaded = await GtAgentTask.aio_get_or_none(GtAgentTask.id == task.id)
            assert reloaded is not None
            task = reloaded
        return project, repo, task

    async def test_creates_worktree_and_is_idempotent(self, tmp_path, monkeypatch) -> None:
        """首次创建出目录与分支；再次调用复用同一记录，不产生第二份。"""
        _project, repo, task = await self._setup_project_repo_task(tmp_path, monkeypatch)

        first = await worktreeService.ensure_for_task(task)
        assert first is not None
        assert os.path.isdir(first.path)
        assert os.path.exists(os.path.join(first.path, "README.md"))
        assert first.branch == f"chp/task-{task.id}"

        second = await worktreeService.ensure_for_task(task)
        assert second is not None and second.id == first.id

        # 仓库里确实登记了这个 worktree
        listing = subprocess.run(
            ["git", "worktree", "list"], cwd=repo.path, capture_output=True, text=True, check=True,
        ).stdout
        assert first.path in listing

    async def test_rebuilds_when_directory_missing(self, tmp_path, monkeypatch) -> None:
        """记录在但目录被删：应重建而不是直接返回一个不存在的路径。"""
        import shutil

        _project, _repo, task = await self._setup_project_repo_task(tmp_path, monkeypatch)
        first = await worktreeService.ensure_for_task(task)
        assert first is not None
        shutil.rmtree(first.path, ignore_errors=True)

        rebuilt = await worktreeService.ensure_for_task(task)
        assert rebuilt is not None
        assert os.path.isdir(rebuilt.path)

    async def test_unbound_task_has_no_worktree(self, tmp_path, monkeypatch) -> None:
        """未绑定仓库的任务不创建 worktree，返回 None（调用方回退 Agent 目录）。"""
        _p, _r, task = await self._setup_project_repo_task(tmp_path, monkeypatch, bind=False)
        assert await worktreeService.ensure_for_task(task) is None

    async def test_worktree_created_even_when_container_enabled(self, tmp_path, monkeypatch) -> None:
        """容器开启时仍创建 worktree：由驱动另起临时容器挂载它，而不是拒绝任务。"""
        _p, _r, task = await self._setup_project_repo_task(tmp_path, monkeypatch)
        monkeypatch.setattr(worktreeService, "container_enabled", lambda: True)
        record = await worktreeService.ensure_for_task(task)
        assert record is not None and os.path.isdir(record.path)

    async def test_remove_requires_terminal_task(self, tmp_path, monkeypatch) -> None:
        """运行中的任务不允许清理 worktree。"""
        _p, _r, task = await self._setup_project_repo_task(tmp_path, monkeypatch)
        await worktreeService.ensure_for_task(task)
        with pytest.raises(TogoException) as err:
            await worktreeService.remove_for_task(task)
        assert err.value.error_code == worktreeService.ERROR_WORKTREE_TASK_NOT_TERMINAL

    async def test_remove_marks_removed_and_deletes_dir(self, tmp_path, monkeypatch) -> None:
        """终态任务可清理：目录消失，记录标记 REMOVED，且能再次创建。"""
        _p, _r, task = await self._setup_project_repo_task(tmp_path, monkeypatch)
        record = await worktreeService.ensure_for_task(task)
        assert record is not None

        task.status = TaskStatus.DONE
        await task.aio_save(only=[GtAgentTask.status])

        removed = await worktreeService.remove_for_task(task)
        assert removed == 1
        assert not os.path.isdir(record.path)
        reloaded = await GtTaskWorktree.aio_get_or_none(GtTaskWorktree.id == record.id)
        assert reloaded is not None and reloaded.status == WorktreeStatus.REMOVED

    async def test_resolve_cwd_by_job_type(self, tmp_path, monkeypatch) -> None:
        """TODO_TASK 且绑定仓库时返回 worktree；房间轮次返回 None。"""
        _p, _r, task = await self._setup_project_repo_task(tmp_path, monkeypatch)

        todo_job = type(
            "Job", (), {"job_type": ScheduleJobType.TODO_TASK, "task_data": {"agent_task_id": task.id}},
        )()
        cwd = await worktreeService.resolve_cwd_for_job(todo_job)
        assert cwd is not None and os.path.isdir(cwd)

        room_job = type(
            "Job", (), {"job_type": ScheduleJobType.ROOM_MESSAGE, "task_data": {"room_id": 1}},
        )()
        assert await worktreeService.resolve_cwd_for_job(room_job) is None


class TestWorktreeConcurrency(ServiceTestCase):
    """同仓库并发创建只应产生一个 worktree（仓库级互斥锁）。"""

    @classmethod
    async def async_setup_class(cls) -> None:
        await ormService.startup(cls._get_test_db_path())

    @classmethod
    async def async_teardown_class(cls) -> None:
        await ormService.shutdown()

    async def test_concurrent_ensure_creates_one_worktree(self, tmp_path, monkeypatch) -> None:
        """同一任务并发 ensure：锁串行后第二个走复用，不产生第二份目录。"""
        import asyncio

        await GtRepositoryLock.delete().aio_execute()
        await GtTaskWorktree.delete().aio_execute()
        await GtAgentTask.delete().aio_execute()
        await GtRepository.delete().aio_execute()
        await GtProject.delete().aio_execute()
        monkeypatch.setattr(worktreeService, "container_enabled", lambda: False)
        monkeypatch.setattr(worktreeService, "_worktree_root", lambda: str(tmp_path / "worktrees"))

        root = tmp_path / "proj"
        root.mkdir()
        project = await projectService.create_project(name="pc", root_path=str(root))
        repo_dir = os.path.join(str(root), "frontend")
        os.makedirs(repo_dir)
        _git(["init", "-q", "-b", "main"], repo_dir)
        open(os.path.join(repo_dir, "a.txt"), "w", encoding="utf-8").write("x")
        _git(["add", "."], repo_dir)
        _git(["commit", "-q", "-m", "init"], repo_dir)
        repo = await projectService.add_repository(project_id=project.id, name="frontend", path=repo_dir)

        task = GtAgentTask(team_id=1, title="c", assignee_id=1, creator_id=1)
        await task.aio_save(force_insert=True)
        await projectService.bind_task(task.id, project_id=project.id, repository_id=repo.id)
        reloaded = await GtAgentTask.aio_get_or_none(GtAgentTask.id == task.id)
        assert reloaded is not None

        first, second = await asyncio.gather(
            worktreeService.ensure_for_task(reloaded),
            worktreeService.ensure_for_task(reloaded),
        )
        assert first is not None and second is not None
        assert first.id == second.id
        records = await GtTaskWorktree.select().where(GtTaskWorktree.task_id == task.id).aio_count()
        assert records == 1


class TestTaskDiff(ServiceTestCase):
    """任务 diff：真实 git 仓库下应只包含任务分支的改动。"""

    @classmethod
    async def async_setup_class(cls) -> None:
        await ormService.startup(cls._get_test_db_path())

    @classmethod
    async def async_teardown_class(cls) -> None:
        await ormService.shutdown()

    async def test_diff_contains_only_task_changes(self, tmp_path, monkeypatch) -> None:
        """任务在 worktree 里改文件后，diff 应显示该改动且基线正确。"""
        await GtRepositoryLock.delete().aio_execute()
        await GtTaskWorktree.delete().aio_execute()
        await GtAgentTask.delete().aio_execute()
        await GtRepository.delete().aio_execute()
        await GtProject.delete().aio_execute()
        monkeypatch.setattr(worktreeService, "container_enabled", lambda: False)
        monkeypatch.setattr(worktreeService, "_worktree_root", lambda: str(tmp_path / "worktrees"))

        root = tmp_path / "p"
        root.mkdir()
        project = await projectService.create_project(name="pd", root_path=str(root))
        repo_dir = os.path.join(str(root), "frontend")
        os.makedirs(repo_dir)
        _git(["init", "-q", "-b", "main"], repo_dir)
        open(os.path.join(repo_dir, "app.txt"), "w", encoding="utf-8").write("v1\n")
        _git(["add", "."], repo_dir)
        _git(["commit", "-q", "-m", "init"], repo_dir)
        repo = await projectService.add_repository(project_id=project.id, name="frontend", path=repo_dir)

        task = GtAgentTask(team_id=1, title="d", assignee_id=1, creator_id=1)
        await task.aio_save(force_insert=True)
        await projectService.bind_task(task.id, project_id=project.id, repository_id=repo.id)
        reloaded = await GtAgentTask.aio_get_or_none(GtAgentTask.id == task.id)
        assert reloaded is not None

        record = await worktreeService.ensure_for_task(reloaded)
        assert record is not None
        # 在 worktree 里改文件并提交
        with open(os.path.join(record.path, "app.txt"), "w", encoding="utf-8") as f:
            f.write("v2\n")
        _git(["add", "."], record.path)
        _git(["commit", "-q", "-m", "change"], record.path)

        result = await worktreeService.task_diff(reloaded)
        assert result["branch"] == f"chp/task-{task.id}"
        assert "app.txt" in result["stat"]
        assert "+v2" in result["diff"]

    async def test_diff_requires_bound_repository(self, tmp_path, monkeypatch) -> None:
        """未绑定仓库的任务不能生成 diff，错误码明确。"""
        await GtRepositoryLock.delete().aio_execute()
        await GtTaskWorktree.delete().aio_execute()
        await GtAgentTask.delete().aio_execute()
        task = GtAgentTask(team_id=1, title="x", assignee_id=1, creator_id=1)
        await task.aio_save(force_insert=True)
        with pytest.raises(TogoException) as err:
            await worktreeService.task_diff(task)
        assert err.value.error_code == worktreeService.ERROR_WORKTREE_NO_REPOSITORY
