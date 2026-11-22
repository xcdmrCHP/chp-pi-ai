"""人工解除待核查的持久化回归：审计、闸门、任务状态与新代次必须一致。"""

from __future__ import annotations

import datetime

import pytest
from peewee import IntegrityError

import service.ormService as ormService
from constants import (
    ERROR_RECONCILIATION_NOT_RESOLVABLE,
    ERROR_RECONCILIATION_STALE_RUN,
    ReconciliationResolution,
    ScheduleJobStatus,
    TaskRunStatus,
)
from dal.db import gtScheduleJobManager, gtTaskRunManager
from exception import TogoException
from model.dbModel.gtAgentRunLease import GtAgentRunLease
from model.dbModel.gtScheduleJob import GtScheduleJob
from model.dbModel.gtTaskRun import GtTaskRun
from service import taskRunService
from service.agentService.driver.piDriver import PiAgentDriver
from tests.base import ServiceTestCase


class TestReconciliationResolution(ServiceTestCase):
    """通过真实迁移库和 ORM 验证人工处置，避免 mock 掩盖落库或唯一约束问题。"""

    @classmethod
    async def async_setup_class(cls) -> None:
        """沿用类级隔离数据库，确保用例覆盖实际模型与 0024 的列映射。"""
        await ormService.startup(cls._get_test_db_path())

    @classmethod
    async def async_teardown_class(cls) -> None:
        """释放 ORM 连接，防止全局绑定污染同进程的其它账本测试。"""
        await ormService.shutdown()

    async def _create_run(
        self,
        job: GtScheduleJob,
        *,
        attempt: int = 1,
        status: TaskRunStatus = TaskRunStatus.NEEDS_RECONCILIATION,
    ) -> GtTaskRun:
        """保留真实状态迁移与空审计，避免用不合法的运行状态组合验证解除。"""
        run_id = f"job-{job.id}-a{attempt}"
        _, created = await gtTaskRunManager.create_pending(
            run_id=run_id,
            job_id=job.id,
            job_attempt_no=attempt,
            agent_id=job.agent_id,
            team_id=1,
            lease_epoch=attempt,
        )
        assert created is True
        # 运行中记录不能带终结时间，避免拒绝路径只在不真实的状态组合上受测。
        if status == TaskRunStatus.RUNNING:
            await gtTaskRunManager.mark_running(run_id, session_id=None)
        else:
            # 其它用例使用已结算记录，确保解除不会改写原始终态。
            await gtTaskRunManager.finish(run_id, status=status)
        record = await gtTaskRunManager.get_by_run_id(run_id)
        assert record is not None
        assert record.status == status
        assert record.reconciliation_resolution is None
        assert record.reconciliation_note is None
        assert record.reconciled_by is None
        assert record.reconciled_at is None
        return record

    async def _make_job_with_run(
        self, *, status: TaskRunStatus = TaskRunStatus.NEEDS_RECONCILIATION,
    ) -> tuple[GtScheduleJob, GtTaskRun]:
        """隔离每条用例，并保留额外 JSON 数据以发现推进代次时误覆盖 payload。"""
        await GtTaskRun.delete().aio_execute()
        await GtAgentRunLease.delete().aio_execute()
        await GtScheduleJob.delete().aio_execute()
        job = GtScheduleJob(
            agent_id=7,
            task_data={"pi_attempt": 1, "context": {"ticket": "audit-24"}},
            status=ScheduleJobStatus.FAILED,
        )
        await job.aio_save(force_insert=True)
        return job, await self._create_run(job, status=status)

    async def test_resolved_run_no_longer_blocks_reconciliation_gate(self) -> None:
        """防止闸门只看 NEEDS_RECONCILIATION，导致已解除的历史运行永久阻塞。"""
        job, original = await self._make_job_with_run()
        assert original.reconciled_at is None
        assert await gtTaskRunManager.needs_reconciliation(job.id) is True
        assert await taskRunService.needs_reconciliation(job.id) is True

        await taskRunService.resolve_reconciliation(
            job.id,
            resolution=ReconciliationResolution.NO_EFFECT_RETRY,
            note="核查未产生外部副作用",
            resolved_by="值班员甲",
        )

        resolved = await gtTaskRunManager.get_by_run_id(original.run_id)
        assert resolved is not None
        assert resolved.status == TaskRunStatus.NEEDS_RECONCILIATION
        assert resolved.reconciled_at is not None
        assert await gtTaskRunManager.needs_reconciliation(job.id) is False
        assert await taskRunService.needs_reconciliation(job.id) is False

    async def test_no_effect_retry_records_audit_and_advances_attempt_only(self) -> None:
        """防止放开重试却复用旧 run_id，或人工解除误改 FAILED 状态和其它任务数据。"""
        job, original = await self._make_job_with_run()
        before = datetime.datetime.now()

        run_id = await taskRunService.resolve_reconciliation(
            job.id,
            resolution=ReconciliationResolution.NO_EFFECT_RETRY,
            note="核对回执，确认没有外部副作用",
            resolved_by="审核员甲",
        )

        after = datetime.datetime.now()
        resolved = await gtTaskRunManager.get_by_run_id(original.run_id)
        updated_job = await gtScheduleJobManager.get_job(job.id)
        assert run_id == original.run_id
        assert resolved is not None
        assert resolved.reconciliation_resolution == "NO_EFFECT_RETRY"
        assert resolved.reconciliation_note == "核对回执，确认没有外部副作用"
        assert resolved.reconciled_by == "审核员甲"
        assert resolved.reconciled_at is not None
        assert before <= resolved.reconciled_at <= after
        assert resolved.status == original.status
        assert resolved.finished_at == original.finished_at
        assert updated_job is not None
        assert updated_job.status == job.status == ScheduleJobStatus.FAILED
        assert updated_job.task_data == {**job.task_data, "pi_attempt": 2}
        assert await GtTaskRun.select().where(GtTaskRun.job_id == job.id).aio_count() == 1

    async def test_effect_confirmed_done_completes_job_without_advancing_attempt(self) -> None:
        """防止已生效的副作用被当作新尝试重跑，同时确保完成处置也留下完整审计。"""
        job, original = await self._make_job_with_run()
        before = datetime.datetime.now()

        run_id = await taskRunService.resolve_reconciliation(
            job.id,
            resolution=ReconciliationResolution.EFFECT_CONFIRMED_DONE,
            note="已与外部系统核对，副作用已完成",
            resolved_by="审核员乙",
        )

        after = datetime.datetime.now()
        resolved = await gtTaskRunManager.get_by_run_id(original.run_id)
        updated_job = await gtScheduleJobManager.get_job(job.id)
        assert run_id == original.run_id
        assert resolved is not None
        assert resolved.reconciliation_resolution == "EFFECT_CONFIRMED_DONE"
        assert resolved.reconciliation_note == "已与外部系统核对，副作用已完成"
        assert resolved.reconciled_by == "审核员乙"
        assert resolved.reconciled_at is not None
        assert before <= resolved.reconciled_at <= after
        assert resolved.status == original.status
        assert resolved.finished_at == original.finished_at
        assert updated_job is not None
        assert updated_job.status == ScheduleJobStatus.COMPLETED
        assert updated_job.task_data["pi_attempt"] == 1
        assert updated_job.task_data == job.task_data
        assert await gtTaskRunManager.needs_reconciliation(job.id) is False

    @pytest.mark.parametrize("status", [TaskRunStatus.FAILED, TaskRunStatus.SUCCEEDED, TaskRunStatus.RUNNING])
    async def test_non_reconciliation_run_is_rejected(self, status: TaskRunStatus) -> None:
        """防止把普通失败、成功或运行中记录误标为人工核查完成，绕过处置前置条件。"""
        job, original = await self._make_job_with_run(status=status)
        assert await gtTaskRunManager.needs_reconciliation(job.id) is False

        with pytest.raises(TogoException) as error:
            await taskRunService.resolve_reconciliation(
                job.id,
                resolution=ReconciliationResolution.NO_EFFECT_RETRY,
                note="不应生效的处置",
                resolved_by="审核员丙",
            )

        assert error.value.error_code == ERROR_RECONCILIATION_NOT_RESOLVABLE
        unchanged = await gtTaskRunManager.get_by_run_id(original.run_id)
        unchanged_job = await gtScheduleJobManager.get_job(job.id)
        assert unchanged is not None
        assert unchanged.status == status
        assert unchanged.reconciliation_resolution is None
        assert unchanged.reconciliation_note is None
        assert unchanged.reconciled_by is None
        assert unchanged.reconciled_at is None
        assert unchanged_job is not None
        assert unchanged_job.task_data == job.task_data
        assert unchanged_job.status == ScheduleJobStatus.FAILED

    async def test_repeated_resolution_is_rejected_without_overwriting_audit(self) -> None:
        """防止重复请求静默成功、推进两次代次，或第二次处置覆盖首次审计与任务状态。"""
        job, original = await self._make_job_with_run()
        await taskRunService.resolve_reconciliation(
            job.id,
            resolution=ReconciliationResolution.NO_EFFECT_RETRY,
            note="首次确认未生效",
            resolved_by="首位审核员",
        )
        first = await gtTaskRunManager.get_by_run_id(original.run_id)
        assert first is not None

        with pytest.raises(TogoException) as error:
            await taskRunService.resolve_reconciliation(
                job.id,
                resolution=ReconciliationResolution.EFFECT_CONFIRMED_DONE,
                note="第二次请求不得覆盖审计",
                resolved_by="另一审核员",
            )

        assert error.value.error_code == ERROR_RECONCILIATION_NOT_RESOLVABLE
        again = await gtTaskRunManager.get_by_run_id(original.run_id)
        updated_job = await gtScheduleJobManager.get_job(job.id)
        assert again is not None
        assert again.reconciliation_resolution == first.reconciliation_resolution == "NO_EFFECT_RETRY"
        assert again.reconciliation_note == first.reconciliation_note == "首次确认未生效"
        assert again.reconciled_by == first.reconciled_by == "首位审核员"
        assert again.reconciled_at == first.reconciled_at
        assert updated_job is not None
        assert updated_job.task_data == {**job.task_data, "pi_attempt": 2}
        assert updated_job.status == ScheduleJobStatus.FAILED

    async def test_retry_can_insert_new_run_with_persisted_attempt(self) -> None:
        """防止解除只放开闸门而不换代次，仍撞旧 run 的幂等键或 job/attempt 唯一约束。"""
        job, original = await self._make_job_with_run()
        # 先证明真实迁移库仍约束 job/attempt，避免丢索引使后续插入产生假阳性。
        with pytest.raises(IntegrityError) as error:
            await gtTaskRunManager.create_pending(
                run_id=f"{original.run_id}-different-id",
                job_id=job.id,
                job_attempt_no=1,
                agent_id=job.agent_id,
                team_id=1,
                lease_epoch=1,
            )
        assert "task_runs.job_id, task_runs.job_attempt_no" in str(error.value)
        await taskRunService.resolve_reconciliation(
            job.id,
            resolution=ReconciliationResolution.NO_EFFECT_RETRY,
            note="允许新一代重试",
            resolved_by="审核员丁",
        )
        reloaded_job = await gtScheduleJobManager.get_job(job.id)
        assert reloaded_job is not None
        assert reloaded_job.task_data["pi_attempt"] == 2
        assert await taskRunService.needs_reconciliation(job.id) is False
        # 只使用驱动的纯代次/标识算法；不初始化会话或启动 Node 运行时。
        driver = PiAgentDriver.__new__(PiAgentDriver)
        next_run_id = driver._build_run_id(reloaded_job)
        assert next_run_id == f"job-{job.id}-a2"
        assert next_run_id != original.run_id

        outcome = await taskRunService.claim(
            reloaded_job,
            agent_id=job.agent_id,
            team_id=1,
            run_id=next_run_id,
            job_attempt_no=driver._attempt(reloaded_job),
        )

        assert outcome.reason == taskRunService.CLAIMED
        assert outcome.claim is not None
        assert outcome.claim.task_run_id != original.id
        runs = list(await (
            GtTaskRun.select()
            .where(GtTaskRun.job_id == job.id)
            .order_by(GtTaskRun.id)
            .aio_execute()
        ))
        assert [(run.run_id, run.job_attempt_no) for run in runs] == [
            (original.run_id, 1), (next_run_id, 2),
        ]
        assert runs[0].status == TaskRunStatus.NEEDS_RECONCILIATION
        assert runs[0].reconciliation_resolution == "NO_EFFECT_RETRY"
        assert runs[0].reconciled_at is not None
        assert runs[1].status == TaskRunStatus.CLAIMED
        assert runs[1].reconciled_at is None
        assert outcome.claim.task_run_id == runs[1].id

    async def test_old_unresolved_run_does_not_override_latest_run(self) -> None:
        """防止按任意历史待核查记录阻塞或解除，误操作最新已成功运行所属的任务。"""
        job, original = await self._make_job_with_run()
        latest = await self._create_run(job, attempt=2, status=TaskRunStatus.SUCCEEDED)
        assert latest.id > original.id
        assert original.reconciled_at is None
        assert await gtTaskRunManager.needs_reconciliation(job.id) is False

        with pytest.raises(TogoException) as error:
            await taskRunService.resolve_reconciliation(
                job.id,
                resolution=ReconciliationResolution.NO_EFFECT_RETRY,
                note="不能因旧记录而解除新运行",
                resolved_by="审核员戊",
            )

        assert error.value.error_code == ERROR_RECONCILIATION_NOT_RESOLVABLE
        old = await gtTaskRunManager.get_by_run_id(original.run_id)
        assert old is not None
        assert old.reconciled_at is None

    async def test_stale_expected_run_id_is_rejected_without_writes(self) -> None:
        """防止页面停留在旧一轮数据时，把刚产生的待核查运行误判成自己看到的那轮。

        期望 Run 不匹配必须在同一事务内、写库之前拒绝：这样既不会写审计字段，
        也不会推进 job 代次或改变 job 状态。
        """
        job, original = await self._make_job_with_run()

        with pytest.raises(TogoException) as error:
            await taskRunService.resolve_reconciliation(
                job.id,
                resolution=ReconciliationResolution.NO_EFFECT_RETRY,
                note="旧页面提交的处置",
                resolved_by="审核员己",
                expected_run_id="job-999-a1",
            )

        assert error.value.error_code == ERROR_RECONCILIATION_STALE_RUN
        unchanged = await gtTaskRunManager.get_by_run_id(original.run_id)
        unchanged_job = await gtScheduleJobManager.get_job(job.id)
        assert unchanged is not None
        assert unchanged.reconciliation_resolution is None
        assert unchanged.reconciled_by is None
        assert unchanged.reconciled_at is None
        assert await gtTaskRunManager.needs_reconciliation(job.id) is True
        assert unchanged_job is not None
        assert unchanged_job.task_data == job.task_data
        assert unchanged_job.status == ScheduleJobStatus.FAILED
        assert await GtTaskRun.select().where(GtTaskRun.job_id == job.id).aio_count() == 1

    async def test_stale_expected_attempt_is_rejected_without_writes(self) -> None:
        """防止代次已推进后，旧页面仍按上一代次解除新一轮运行。

        代次以账本 `task_data.pi_attempt` 为准；不匹配时同样零写入。
        """
        job, original = await self._make_job_with_run()

        with pytest.raises(TogoException) as error:
            await taskRunService.resolve_reconciliation(
                job.id,
                resolution=ReconciliationResolution.EFFECT_CONFIRMED_DONE,
                note="代次对不上的处置",
                resolved_by="审核员庚",
                expected_job_attempt_no=2,
            )

        assert error.value.error_code == ERROR_RECONCILIATION_STALE_RUN
        unchanged = await gtTaskRunManager.get_by_run_id(original.run_id)
        unchanged_job = await gtScheduleJobManager.get_job(job.id)
        assert unchanged is not None
        assert unchanged.reconciled_at is None
        assert unchanged_job is not None
        assert unchanged_job.status == ScheduleJobStatus.FAILED
        assert unchanged_job.task_data == job.task_data

    async def test_matching_expected_snapshot_resolves_once(self) -> None:
        """快照一致时正常解除；同一快照的第二次请求必须被拒绝而不是重复推进。"""
        job, original = await self._make_job_with_run()

        run_id = await taskRunService.resolve_reconciliation(
            job.id,
            resolution=ReconciliationResolution.NO_EFFECT_RETRY,
            note="按快照核对后确认未产生副作用",
            resolved_by="审核员辛",
            expected_run_id=original.run_id,
            expected_job_attempt_no=1,
        )

        assert run_id == original.run_id
        resolved = await gtTaskRunManager.get_by_run_id(original.run_id)
        reloaded_job = await gtScheduleJobManager.get_job(job.id)
        assert resolved is not None
        assert resolved.reconciliation_resolution == "NO_EFFECT_RETRY"
        assert resolved.reconciled_by == "审核员辛"
        assert reloaded_job is not None
        assert reloaded_job.task_data["pi_attempt"] == 2

        with pytest.raises(TogoException) as error:
            await taskRunService.resolve_reconciliation(
                job.id,
                resolution=ReconciliationResolution.NO_EFFECT_RETRY,
                note="重复提交同一快照",
                resolved_by="审核员辛",
                expected_run_id=original.run_id,
                expected_job_attempt_no=1,
            )

        assert error.value.error_code == ERROR_RECONCILIATION_NOT_RESOLVABLE
        again_job = await gtScheduleJobManager.get_job(job.id)
        assert again_job is not None
        assert again_job.task_data["pi_attempt"] == 2, "重复请求不能把代次推进两次"
