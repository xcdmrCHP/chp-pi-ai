"""任务状态流转效果账本（`task_effects`）的持久化回归。

这些用例锁定三件"错了会静默重复业务动作"的事实：

1. 同一状态版本上的同一次流转重复提交只生效一次；
2. 基于旧版本的流转被拒绝且零写入，不会降级成评论；
3. 存在 UNKNOWN 效果或账本不可读时，自动状态变更被阻断。
"""

from __future__ import annotations

import pytest

import service.ormService as ormService
from constants import (
    ERROR_TASK_EFFECT_LEDGER_UNAVAILABLE,
    ERROR_TASK_EFFECT_UNKNOWN,
    ERROR_TASK_STATUS_VERSION_CONFLICT,
    ERROR_TASK_STATUS_VERSION_REQUIRED,
    EffectStatus,
    TaskStatus,
)
from dal.db import gtAgentTaskEventManager, gtAgentTaskManager, gtTaskEffectManager
from exception import TogoException
from model.dbModel.gtAgentTask import GtAgentTask
from model.dbModel.gtAgentTaskEvent import GtAgentTaskEvent
from model.dbModel.gtTaskEffect import GtTaskEffect
from service import taskEffectService, taskService
from tests.base import ServiceTestCase


class TestTaskEffects(ServiceTestCase):
    """用真实迁移库验证效果身份、冲突与阻断，不 mock DAL。"""

    @classmethod
    async def async_setup_class(cls) -> None:
        await ormService.startup(cls._get_test_db_path())

    @classmethod
    async def async_teardown_class(cls) -> None:
        await ormService.shutdown()

    async def _reset(self) -> None:
        await GtTaskEffect.delete().aio_execute()
        await GtAgentTaskEvent.delete().aio_execute()
        await GtAgentTask.delete().aio_execute()

    async def _make_task(self, status: TaskStatus = TaskStatus.TODO) -> GtAgentTask:
        """建一条任务并写入初始状态事件，让版本号从 1 开始（与生产一致）。"""
        task = GtAgentTask(
            team_id=1, title="效果身份", assignee_id=11, creator_id=11, status=status,
        )
        await task.aio_save(force_insert=True)
        await gtAgentTaskEventManager.append_event(
            task.id, 11, from_status=None, to_status=status, content="创建",
        )
        return task

    async def test_repeated_transition_on_same_version_happens_once(self) -> None:
        """同一版本的同一次流转重复提交，只写一条事件且第二次不重复结算。"""
        await self._reset()
        task = await self._make_task()
        version = await gtAgentTaskEventManager.latest_status_event_id(task.id)

        first = await taskService.update_task(
            1, 11, task.id, new_status="IN_PROGRESS",
            expected_status_version=version, run_id="job-1-a1",
        )
        assert first["action"] == "transitioned"
        events_after_first = await gtAgentTaskEventManager.count_events(task.id)

        # 同一版本再次提交同一转换：效果键相同，效果已成功 ⇒ 返回重复且不写事件。
        second = await taskService.update_task(
            1, 11, task.id, new_status="IN_PROGRESS",
            expected_status_version=version, run_id="job-1-a1",
        )
        assert second["task"]["status"] in ("IN_PROGRESS", TaskStatus.IN_PROGRESS)
        assert await gtAgentTaskEventManager.count_events(task.id) == events_after_first
        effects = await gtTaskEffectManager.list_for_task(task.id)
        assert len(effects) == 1
        assert effects[0].effect_status == EffectStatus.SUCCEEDED
        assert effects[0].status_version == version

    async def test_stale_version_is_rejected_without_writing(self) -> None:
        """基于旧版本的流转被拒且零写入，不能降级成评论事件。"""
        await self._reset()
        task = await self._make_task()
        original_version = await gtAgentTaskEventManager.latest_status_event_id(task.id)

        await taskService.update_task(1, 11, task.id, new_status="IN_PROGRESS")
        before_events = await gtAgentTaskEventManager.count_events(task.id)

        with pytest.raises(TogoException) as error:
            await taskService.update_task(
                1, 11, task.id, new_status="PENDING",
                expected_status_version=original_version,
            )
        assert error.value.error_code == ERROR_TASK_STATUS_VERSION_CONFLICT
        assert await gtAgentTaskEventManager.count_events(task.id) == before_events
        assert len(await gtTaskEffectManager.list_for_task(task.id)) == 1

    async def test_pi_requires_status_version(self) -> None:
        """Pi 调用缺版本时拒绝，并提示先读任务；非 Pi 旧调用仍可流转。"""
        await self._reset()
        task = await self._make_task()

        with pytest.raises(TogoException) as error:
            await taskService.update_task(
                1, 11, task.id, new_status="IN_PROGRESS",
                run_id="job-1-a1", require_status_version=True,
            )
        assert error.value.error_code == ERROR_TASK_STATUS_VERSION_REQUIRED
        reloaded = await gtAgentTaskManager.get_task(task.id)
        assert reloaded is not None and reloaded.status == TaskStatus.TODO

    async def test_comment_does_not_consume_effect(self) -> None:
        """评论不入效果账本，也不改变状态版本。"""
        await self._reset()
        task = await self._make_task()
        version = await gtAgentTaskEventManager.latest_status_event_id(task.id)

        result = await taskService.update_task(1, 11, task.id, note="过程记录")
        assert result["action"] == "commented"
        assert await gtTaskEffectManager.list_for_task(task.id) == []
        assert await gtAgentTaskEventManager.latest_status_event_id(task.id) == version

    async def test_unknown_effect_blocks_all_automatic_transitions(self) -> None:
        """UNKNOWN 存在时 update_task 与系统认领都被阻断，任务状态不变。"""
        await self._reset()
        task = await self._make_task()
        version = await gtAgentTaskEventManager.latest_status_event_id(task.id)
        record, verdict = await taskEffectService.claim_transition(
            task_id=task.id, status_version=version,
            from_status="TODO", to_status="IN_PROGRESS", run_id="job-1-a1",
        )
        assert verdict == gtTaskEffectManager.CLAIM_STARTED and record is not None
        await gtTaskEffectManager.mark_unknown(record.id)

        with pytest.raises(TogoException) as error:
            await taskService.update_task(1, 11, task.id, new_status="IN_PROGRESS")
        assert error.value.error_code == ERROR_TASK_EFFECT_UNKNOWN
        with pytest.raises(TogoException):
            await taskService.claim_task(11, task.id)

        reloaded = await gtAgentTaskManager.get_task(task.id)
        assert reloaded is not None and reloaded.status == TaskStatus.TODO

    async def test_effect_ledger_failure_blocks_transition(self, monkeypatch) -> None:
        """账本读失败按阻断处理，不能当成"没有 UNKNOWN"继续改状态。"""
        await self._reset()
        task = await self._make_task()

        async def boom(task_id: int) -> bool:
            raise RuntimeError("db down")

        monkeypatch.setattr(gtTaskEffectManager, "has_unknown", boom)
        with pytest.raises(TogoException) as error:
            await taskService.update_task(1, 11, task.id, new_status="IN_PROGRESS")
        assert error.value.error_code == ERROR_TASK_EFFECT_LEDGER_UNAVAILABLE
        reloaded = await gtAgentTaskManager.get_task(task.id)
        assert reloaded is not None and reloaded.status == TaskStatus.TODO

    async def test_resolve_unknown_writes_audit_once(self) -> None:
        """人工核查只写一次结论与审计，重复核查被拒。"""
        await self._reset()
        task = await self._make_task()
        version = await gtAgentTaskEventManager.latest_status_event_id(task.id)
        record, _ = await taskEffectService.claim_transition(
            task_id=task.id, status_version=version,
            from_status="TODO", to_status="IN_PROGRESS", run_id="job-1-a1",
        )
        assert record is not None
        await gtTaskEffectManager.mark_unknown(record.id)

        assert await taskEffectService.resolve_effect(
            record.id, resolution="EFFECT_CONFIRMED", note="外部系统确认已生效", resolved_by="owner",
        ) is True
        resolved = await gtTaskEffectManager.get_effect(record.id)
        assert resolved is not None
        assert resolved.effect_status == EffectStatus.SUCCEEDED
        assert resolved.reconciled_by == "owner"
        assert resolved.reconciled_at is not None
        assert resolved.reconciliation_note == "外部系统确认已生效"

        # 已核查过：再次核查不得覆盖结论。
        assert await taskEffectService.resolve_effect(
            record.id, resolution="NO_EFFECT_RETRY", note="改口", resolved_by="other",
        ) is False
        again = await gtTaskEffectManager.get_effect(record.id)
        assert again is not None and again.reconciled_by == "owner"


class TestOperatorReview(ServiceTestCase):
    """人类操作者审批：只限 REVIEWING，且与状态机/效果账本一致。"""

    @classmethod
    async def async_setup_class(cls) -> None:
        await ormService.startup(cls._get_test_db_path())

    @classmethod
    async def async_teardown_class(cls) -> None:
        await ormService.shutdown()

    async def _reset(self) -> None:
        await GtTaskEffect.delete().aio_execute()
        await GtAgentTaskEvent.delete().aio_execute()
        await GtAgentTask.delete().aio_execute()

    async def _reviewing_task(self) -> GtAgentTask:
        """建一个处于 REVIEWING、且带验收人的任务。"""
        task = GtAgentTask(
            team_id=1, title="r", assignee_id=11, creator_id=11, reviewer_id=12,
            status=TaskStatus.REVIEWING,
        )
        await task.aio_save(force_insert=True)
        await gtAgentTaskEventManager.append_event(
            task.id, 11, from_status=TaskStatus.IN_PROGRESS, to_status=TaskStatus.REVIEWING, content="送审",
        )
        return task

    async def test_approve_moves_to_done(self) -> None:
        """通过 → DONE，并留下效果记录。"""
        await self._reset()
        task = await self._reviewing_task()
        result = await taskService.operator_review(1, task.id, approve=True, note="审查通过")
        assert result["success"] is True and result["status"] == "DONE"
        reloaded = await gtAgentTaskManager.get_task(task.id)
        assert reloaded is not None and reloaded.status == TaskStatus.DONE
        effects = await gtTaskEffectManager.list_for_task(task.id)
        assert len(effects) == 1 and effects[0].effect_status == EffectStatus.SUCCEEDED

    async def test_reject_returns_to_in_progress(self) -> None:
        """打回 → IN_PROGRESS。"""
        await self._reset()
        task = await self._reviewing_task()
        result = await taskService.operator_review(1, task.id, approve=False, note="需要修改")
        assert result["status"] == "IN_PROGRESS"
        reloaded = await gtAgentTaskManager.get_task(task.id)
        assert reloaded is not None and reloaded.status == TaskStatus.IN_PROGRESS

    async def test_non_reviewing_task_rejected(self) -> None:
        """非 REVIEWING 任务不能被审批：防止借操作者身份改任意状态。"""
        await self._reset()
        task = GtAgentTask(team_id=1, title="x", assignee_id=11, creator_id=11, status=TaskStatus.IN_PROGRESS)
        await task.aio_save(force_insert=True)
        result = await taskService.operator_review(1, task.id, approve=True)
        assert result["success"] is False
        assert result["error_code"] == "task_not_in_review"
        reloaded = await gtAgentTaskManager.get_task(task.id)
        assert reloaded is not None and reloaded.status == TaskStatus.IN_PROGRESS
