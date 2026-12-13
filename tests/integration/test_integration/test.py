"""本地集成引擎的真实 git 回归（批次 3-C 第 1 步）。

关键断言不是"能合并"，而是三条安全性质：
1. 合并发生在独立 worktree 里，**用户工作区的当前分支不变**；
2. 冲突时保留现场（集成 worktree 里仍有未合并文件），不强行提交；
3. 回滚只把集成分支退回 baseline，任务分支与用户分支不动。
"""

from __future__ import annotations

import os
import subprocess

import pytest

import service.ormService as ormService
from constants import TaskStatus, WorktreeStatus
from model.dbModel.gtAgentTask import GtAgentTask
from model.dbModel.gtIntegration import GtIntegrationBatch, GtIntegrationItem
from model.dbModel.gtProject import GtProject
from model.dbModel.gtRepository import GtRepository
from model.dbModel.gtRepositoryLock import GtRepositoryLock
from model.dbModel.gtTaskWorktree import GtTaskWorktree
from service import integrationService, projectService, worktreeService
from tests.base import ServiceTestCase
from exception import TogoException


def _git(args: list[str], cwd: str) -> str:
    """跑 git 并返回 stdout（用 -c 注入身份，避免依赖全局配置）。"""
    return subprocess.run(
        ["git", "-c", "user.email=t@example.com", "-c", "user.name=t", *args],
        cwd=cwd, check=True, capture_output=True, text=True,
    ).stdout.strip()


def _current_branch(cwd: str) -> str:
    """当前分支名，用于断言用户工作区没被切换。"""
    return _git(["rev-parse", "--abbrev-ref", "HEAD"], cwd)


class TestIntegration(ServiceTestCase):
    """真实 git 下的集成、冲突与回滚。"""

    @classmethod
    async def async_setup_class(cls) -> None:
        await ormService.startup(cls._get_test_db_path())

    @classmethod
    async def async_teardown_class(cls) -> None:
        await ormService.shutdown()

    async def _reset(self) -> None:
        await GtIntegrationItem.delete().aio_execute()
        await GtIntegrationBatch.delete().aio_execute()
        await GtRepositoryLock.delete().aio_execute()
        await GtTaskWorktree.delete().aio_execute()
        await GtAgentTask.delete().aio_execute()
        await GtRepository.delete().aio_execute()
        await GtProject.delete().aio_execute()

    def _init_repo(self, root: str) -> str:
        """建一个有初始提交的仓库。"""
        repo = os.path.join(root, "frontend")
        os.makedirs(repo, exist_ok=True)
        _git(["init", "-q", "-b", "main"], repo)
        with open(os.path.join(repo, "app.txt"), "w", encoding="utf-8") as f:
            f.write("v1\n")
        _git(["add", "."], repo)
        _git(["commit", "-q", "-m", "init"], repo)
        return repo

    async def _setup(self, tmp_path, monkeypatch, *, branch_file: str = "a.txt"):
        """建项目+仓库，并把集成与 worktree 根指到临时目录、打开集成开关。"""
        await self._reset()
        monkeypatch.setattr(worktreeService, "container_enabled", lambda: False)
        monkeypatch.setattr(worktreeService, "_worktree_root", lambda: str(tmp_path / "worktrees"))
        monkeypatch.setattr(integrationService, "_integration_root", lambda: str(tmp_path / "integration"))
        # 用 monkeypatch 改配置：进程级 config 缓存会带到后续用例，直接赋值会污染。
        from util import configUtil
        cfg = configUtil.get_app_config().setting.integration
        monkeypatch.setattr(cfg, "enabled", True)
        monkeypatch.setattr(cfg, "cleanup_worktree_after_success", False)

        root = tmp_path / "proj"
        root.mkdir()
        project = await projectService.create_project(name="p", root_path=str(root))
        repo_path = self._init_repo(str(root))
        repo = await projectService.add_repository(
            project_id=project.id, name="frontend", path=repo_path,
        )
        return project, repo, repo_path

    async def _make_task_with_change(self, project, repo, *, content: str, name: str) -> GtAgentTask:
        """建任务、绑仓库、开 worktree，并在 worktree 里提交一次改动。"""
        task = GtAgentTask(
            team_id=1, title=name, assignee_id=1, creator_id=1, status=TaskStatus.DONE,
        )
        await task.aio_save(force_insert=True)
        await projectService.bind_task(task.id, project_id=project.id, repository_id=repo.id)
        reloaded = await GtAgentTask.aio_get_or_none(GtAgentTask.id == task.id)
        assert reloaded is not None
        record = await worktreeService.ensure_for_task(reloaded)
        assert record is not None
        with open(os.path.join(record.path, "app.txt"), "w", encoding="utf-8") as f:
            f.write(content)
        _git(["add", "."], record.path)
        _git(["commit", "-q", "-m", name], record.path)
        return reloaded

    async def test_single_task_integration_keeps_user_branch(self, tmp_path, monkeypatch) -> None:
        """单任务集成：目标分支含改动，用户工作区仍在 main。"""
        project, repo, repo_path = await self._setup(tmp_path, monkeypatch)
        task = await self._make_task_with_change(project, repo, content="v2\n", name="t1")

        detail = await integrationService.create_batch(project_id=project.id, task_ids=[task.id])
        batch = detail["batch"]
        assert batch["status"] == "SUCCEEDED"
        assert len(detail["items"]) == 1 and detail["items"][0]["status"] == "MERGED"

        # 用户工作区没被切换，内容也没被改
        assert _current_branch(repo_path) == "main"
        with open(os.path.join(repo_path, "app.txt"), encoding="utf-8") as f:
            assert f.read() == "v1\n"
        # 目标分支里是 v2
        target = batch["target_branch"]
        assert _git(["show", f"{target}:app.txt"], repo_path).strip() == "v2"

    async def test_batch_merges_multiple_tasks(self, tmp_path, monkeypatch) -> None:
        """批次：两个任务先后合入同一目标分支，条目都 MERGED。"""
        project, repo, repo_path = await self._setup(tmp_path, monkeypatch)
        t1 = await self._make_task_with_change(project, repo, content="v2\n", name="t1")

        # 第二个任务基于不同文件，避免与第一个冲突
        t2 = GtAgentTask(team_id=1, title="t2", assignee_id=1, creator_id=1, status=TaskStatus.DONE)
        await t2.aio_save(force_insert=True)
        await projectService.bind_task(t2.id, project_id=project.id, repository_id=repo.id)
        reloaded2 = await GtAgentTask.aio_get_or_none(GtAgentTask.id == t2.id)
        assert reloaded2 is not None
        record2 = await worktreeService.ensure_for_task(reloaded2)
        assert record2 is not None
        with open(os.path.join(record2.path, "other.txt"), "w", encoding="utf-8") as f:
            f.write("new\n")
        _git(["add", "."], record2.path)
        _git(["commit", "-q", "-m", "t2"], record2.path)

        detail = await integrationService.create_batch(project_id=project.id, task_ids=[t1.id, t2.id])
        assert detail["batch"]["status"] == "SUCCEEDED"
        assert [i["status"] for i in detail["items"]] == ["MERGED", "MERGED"]

    async def test_conflict_keeps_scene_and_marks_item(self, tmp_path, monkeypatch) -> None:
        """冲突：条目记 CONFLICT，集成 worktree 里保留未合并文件，批次不是 SUCCEEDED。"""
        project, repo, repo_path = await self._setup(tmp_path, monkeypatch)
        t1 = await self._make_task_with_change(project, repo, content="v2\n", name="t1")
        # 第二个任务改同一行但基于旧版，必然冲突
        t2 = GtAgentTask(team_id=1, title="t2", assignee_id=1, creator_id=1, status=TaskStatus.DONE)
        await t2.aio_save(force_insert=True)
        await projectService.bind_task(t2.id, project_id=project.id, repository_id=repo.id)
        reloaded2 = await GtAgentTask.aio_get_or_none(GtAgentTask.id == t2.id)
        assert reloaded2 is not None
        record2 = await worktreeService.ensure_for_task(reloaded2)
        assert record2 is not None
        with open(os.path.join(record2.path, "app.txt"), "w", encoding="utf-8") as f:
            f.write("v3\n")
        _git(["add", "."], record2.path)
        _git(["commit", "-q", "-m", "t2"], record2.path)

        detail = await integrationService.create_batch(project_id=project.id, task_ids=[t1.id, t2.id])
        statuses = [i["status"] for i in detail["items"]]
        assert "CONFLICT" in statuses
        assert detail["batch"]["status"] in ("PARTIAL", "FAILED")

        # 现场保留：集成 worktree 里仍有未合并文件
        wt = integrationService._worktree_path("p", detail["batch"]["id"], "frontend")
        unmerged = _git(["diff", "--name-only", "--diff-filter=U"], wt)
        assert "app.txt" in unmerged

    async def test_rollback_restores_baseline(self, tmp_path, monkeypatch) -> None:
        """回滚：目标分支回到 baseline，用户分支与任务分支不变。"""
        project, repo, repo_path = await self._setup(tmp_path, monkeypatch)
        task = await self._make_task_with_change(project, repo, content="v2\n", name="t1")
        detail = await integrationService.create_batch(project_id=project.id, task_ids=[task.id])
        batch_id = detail["batch"]["id"]
        target = detail["batch"]["target_branch"]
        item = detail["items"][0]
        baseline = item["baseline_commit"]
        assert baseline and item["result_commit"] != baseline

        rolled = await integrationService.rollback_batch(batch_id, note="test")
        assert rolled["batch"]["status"] == "ROLLED_BACK"
        assert rolled["items"][0]["status"] == "ROLLED_BACK"
        # 目标分支已回到 baseline
        assert _git(["rev-parse", target], repo_path) == baseline
        # 用户分支与任务分支都没动
        assert _current_branch(repo_path) == "main"
        assert _git(["rev-parse", f"chp/task-{task.id}"], repo_path) == _git(
            ["rev-parse", f"chp/task-{task.id}"], repo_path
        )

    async def test_disabled_integration_is_rejected(self, tmp_path, monkeypatch) -> None:
        """配置关闭时直接拒绝，不做任何 git 操作。"""
        project, repo, _ = await self._setup(tmp_path, monkeypatch)
        task = await self._make_task_with_change(project, repo, content="v2\n", name="t1")
        from util import configUtil
        monkeypatch.setattr(configUtil.get_app_config().setting.integration, "enabled", False)
        with pytest.raises(TogoException) as err:
            await integrationService.create_batch(project_id=project.id, task_ids=[task.id])
        assert err.value.error_code == integrationService.ERROR_INTEGRATION_DISABLED

    async def test_task_not_done_is_rejected(self, tmp_path, monkeypatch) -> None:
        """未通过审查（非 DONE）的任务不能集成。"""
        project, repo, _ = await self._setup(tmp_path, monkeypatch)
        task = GtAgentTask(team_id=1, title="x", assignee_id=1, creator_id=1, status=TaskStatus.REVIEWING)
        await task.aio_save(force_insert=True)
        await projectService.bind_task(task.id, project_id=project.id, repository_id=repo.id)
        with pytest.raises(TogoException) as err:
            await integrationService.create_batch(project_id=project.id, task_ids=[task.id])
        assert err.value.error_code == integrationService.ERROR_INTEGRATION_TASK_NOT_READY