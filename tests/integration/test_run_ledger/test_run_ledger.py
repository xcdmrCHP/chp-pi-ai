"""运行账本的认领与闸门行为。

这一层补的是"重启后能判断发生了什么"，以及"待核查不得被自动重跑"。测试重点不在
正常路径好不好看，而在几个容易写错的边界：

1. **租约未过期时不能抢** —— 否则同一 Agent 会有两个执行者同时产生副作用；
2. **租约过期后可以接管，且代次必须递增** —— 代次是 fencing token，不递增等于旧执行者
   仍能通过校验；
3. **释放只释放自己的** —— 一个被判超时的旧执行者收尾时不能把新持有者的租约清掉；
4. **待核查会挡住重复认领** —— 现在 job 仍记成 FAILED，而 FAILED 可被认领；
5. **运行记录按 run_id 幂等** —— 重放不能产生第二条，否则"跑了几次"会被算错。
"""

from __future__ import annotations

import datetime
import os
import sys

import pytest
from peewee import SQL

import service.ormService as ormService
from constants import TaskRunStatus
from dal.db import gtAgentRunLeaseManager, gtTaskRunManager
from model.dbModel.gtAgentRunLease import GtAgentRunLease
from model.dbModel.gtScheduleJob import GtScheduleJob
from model.dbModel.gtTaskRun import GtTaskRun
from service import taskRunService
from tests.base import ServiceTestCase

if os.name == "posix" and sys.platform == "darwin":
    os.environ.setdefault("OBJC_DISABLE_INITIALIZE_FORK_SAFETY", "YES")


class TestRunLedger(ServiceTestCase):
    """验证租约、运行记录与待核查闸门。"""

    @classmethod
    async def async_setup_class(cls):
        db_path = cls._get_test_db_path()
        await ormService.startup(db_path)

    @classmethod
    async def async_teardown_class(cls):
        await ormService.shutdown()

    async def _reset(self) -> None:
        await GtTaskRun.delete().aio_execute()
        await GtAgentRunLease.delete().aio_execute()

    async def _expire_lease(self, agent_id: int) -> None:
        """把租约改成已过期（模拟执行者崩溃）。"""
        await (
            GtAgentRunLease
            .update(lease_until=SQL("datetime('now', '-1 seconds')"))
            .where(GtAgentRunLease.agent_id == agent_id)
            .aio_execute()
        )

    async def test_lease_is_exclusive_while_valid(self):
        """有效期内第二个执行者拿不到租约，且代次不前进。"""
        await self._reset()

        first = await gtAgentRunLeaseManager.acquire(1, "job-1-a1", "owner-a")
        second = await gtAgentRunLeaseManager.acquire(1, "job-2-a1", "owner-b")

        assert first == 1
        assert second is None, "租约有效期内不得被抢占"
        lease = await gtAgentRunLeaseManager.get_lease(1)
        assert lease is not None
        assert lease.run_id == "job-1-a1"
        assert lease.lease_epoch == 1

    async def test_expired_lease_can_be_taken_over_with_new_epoch(self):
        """过期后可以接管，代次递增（旧执行者的回执会因代次不符被拒）。"""
        await self._reset()
        await gtAgentRunLeaseManager.acquire(1, "job-1-a1", "owner-a")
        await self._expire_lease(1)

        epoch = await gtAgentRunLeaseManager.acquire(1, "job-2-a1", "owner-b")

        assert epoch == 2, "接管必须推进代次，否则旧执行者仍能通过校验"
        lease = await gtAgentRunLeaseManager.get_lease(1)
        assert lease is not None
        assert lease.run_id == "job-2-a1"
        assert lease.lease_owner == "owner-b"

    async def test_release_only_affects_the_holder(self):
        """只有持有者能释放：旧执行者收尾不得清掉新持有者的租约。"""
        await self._reset()
        await gtAgentRunLeaseManager.acquire(1, "job-1-a1", "owner-a")

        # 换一个 run_id 释放：不应生效。
        assert await gtAgentRunLeaseManager.release(1, "job-other") is False
        lease = await gtAgentRunLeaseManager.get_lease(1)
        assert lease is not None and lease.run_id == "job-1-a1"

        assert await gtAgentRunLeaseManager.release(1, "job-1-a1") is True

    async def test_run_record_is_idempotent_by_run_id(self):
        """同一 run_id 重复创建只保留一条：重放不该被算成第二次运行。"""
        await self._reset()

        first, created_first = await gtTaskRunManager.create_pending(
            run_id="job-1-a1", job_id=1, job_attempt_no=1, agent_id=1, team_id=1, lease_epoch=1,
        )
        again, created_again = await gtTaskRunManager.create_pending(
            run_id="job-1-a1", job_id=1, job_attempt_no=1, agent_id=1, team_id=1, lease_epoch=1,
        )

        assert created_first is True
        assert created_again is False
        assert again.id == first.id
        assert await GtTaskRun.select().aio_count() == 1

    async def test_finish_is_written_once(self):
        """终态只写一次：先失败后重放成功，不能把"曾经失败"洗掉。"""
        await self._reset()
        await gtTaskRunManager.create_pending(
            run_id="job-1-a1", job_id=1, job_attempt_no=1, agent_id=1, team_id=1, lease_epoch=1,
        )

        await gtTaskRunManager.finish("job-1-a1", status=TaskRunStatus.FAILED)
        await gtTaskRunManager.finish("job-1-a1", status=TaskRunStatus.SUCCEEDED)

        record = await gtTaskRunManager.get_by_run_id("job-1-a1")
        assert record is not None
        assert record.status == TaskRunStatus.FAILED

    async def test_reconciliation_blocks_repeat_claim(self):
        """待核查的 run 会让闸门返回 True，从而阻止自动重跑。"""
        await self._reset()
        await gtTaskRunManager.create_pending(
            run_id="job-1-a1", job_id=1, job_attempt_no=1, agent_id=1, team_id=1, lease_epoch=1,
        )
        assert await taskRunService.needs_reconciliation(1) is False

        await gtTaskRunManager.finish("job-1-a1", status=TaskRunStatus.NEEDS_RECONCILIATION)

        assert await taskRunService.needs_reconciliation(1) is True

    async def test_successful_run_does_not_trip_the_gate(self):
        """正常完成的运行不得挡住后续运行。"""
        await self._reset()
        await gtTaskRunManager.create_pending(
            run_id="job-1-a1", job_id=1, job_attempt_no=1, agent_id=1, team_id=1, lease_epoch=1,
        )
        await gtTaskRunManager.finish("job-1-a1", status=TaskRunStatus.SUCCEEDED)

        assert await taskRunService.needs_reconciliation(1) is False

    async def test_claim_reports_busy_instead_of_proceeding(self):
        """租约被占时必须明确返回 busy，调用方据此跳过执行。

        如果这里返回"成功"或让调用方忽略 None，两个执行者就会同时跑同一个 Agent，
        租约等于没设。
        """
        await self._reset()
        await gtAgentRunLeaseManager.acquire(1, "job-1-a1", "owner-a")
        job = GtScheduleJob(id=1, agent_id=1, task_data={})

        outcome = await taskRunService.claim(
            job, agent_id=1, team_id=1, run_id="job-2-a1", job_attempt_no=1,
        )

        assert outcome.reason == taskRunService.BUSY
        assert outcome.claim is None

    async def test_claim_reports_ledger_error_so_caller_blocks(self):
        """账本写失败时返回 ledger_error：调用方必须据此拒绝执行，而不是继续跑。

        没有运行记录就没有代次与回执依据，继续执行等于放弃 fencing 与恢复能力；
        这里锁定"结论可区分"，拒绝执行由驱动断言（见 piDriver 的领取分支）。
        """
        await self._reset()

        async def boom(*args, **kwargs):
            raise RuntimeError("db down")

        original = gtAgentRunLeaseManager.acquire
        gtAgentRunLeaseManager.acquire = boom  # type: ignore[assignment]
        try:
            job = GtScheduleJob(id=1, agent_id=1, task_data={})
            outcome = await taskRunService.claim(
                job, agent_id=1, team_id=1, run_id="job-1-a1", job_attempt_no=1,
            )
        finally:
            gtAgentRunLeaseManager.acquire = original  # type: ignore[assignment]

        assert outcome.reason == taskRunService.LEDGER_ERROR
        assert outcome.claim is None

    async def test_claim_returns_epoch_for_settlement(self):
        """正常认领要带出代次与运行记录主键，结算与工具校验都依赖它们。"""
        await self._reset()
        job = GtScheduleJob(id=5, agent_id=2, task_data={})

        outcome = await taskRunService.claim(
            job, agent_id=2, team_id=1, run_id="job-5-a1", job_attempt_no=1,
        )

        assert outcome.reason == taskRunService.CLAIMED
        assert outcome.claim is not None
        assert outcome.claim.lease_epoch == 1
        assert outcome.claim.task_run_id > 0

    async def test_finish_releases_the_lease(self):
        """结算后租约立即释放：不必等 TTL 过期，下一个 job 才能马上跑。"""
        await self._reset()
        await gtAgentRunLeaseManager.acquire(1, "job-1-a1", "owner-a")

        await taskRunService.finish(
            "job-1-a1", status=TaskRunStatus.SUCCEEDED, agent_id=1,
        )

        lease = await gtAgentRunLeaseManager.get_lease(1)
        assert lease is not None
        assert lease.run_id is None
        # 释放后立刻可被再次取得，且代次继续递增。
        assert await gtAgentRunLeaseManager.acquire(1, "job-2-a1", "owner-b") == 2

    async def test_owner_id_is_unique_per_process(self):
        """持有者标识包含主机名与 pid，避免跨机器的同 pid 被误认成自己。"""
        owner = taskRunService._owner_id()
        assert os.getpid() > 0
        assert owner.endswith(f":{os.getpid()}")
        assert len(owner.split(":")) == 2


@pytest.mark.parametrize(
    ("runtime_status", "expected"),
    [
        ("SUCCEEDED", TaskRunStatus.SUCCEEDED),
        ("NEEDS_RECONCILIATION", TaskRunStatus.NEEDS_RECONCILIATION),
        ("CANCELLED", TaskRunStatus.CANCELLED),
        # 未知拼写必须落到 FAILED 并保留原始串，而不是抛 KeyError 把一次运行变成异常。
        ("SOME_NEW_STATUS", TaskRunStatus.FAILED),
    ],
)
def test_to_run_status_maps_runtime_strings(runtime_status: str, expected: TaskRunStatus):
    """运行时状态串到账本枚举的映射（纯函数）。"""
    assert taskRunService.to_run_status(runtime_status) == expected


class TestLeaseOwnership(ServiceTestCase):
    """租约续期与代次条件结算：被接管的旧执行者不能再续租，也不能覆盖终态。"""

    @classmethod
    async def async_setup_class(cls) -> None:
        await ormService.startup(cls._get_test_db_path())

    @classmethod
    async def async_teardown_class(cls) -> None:
        await ormService.shutdown()

    async def _reset(self) -> None:
        await GtAgentRunLease.delete().aio_execute()
        await GtTaskRun.delete().aio_execute()

    async def test_renew_extends_only_own_lease(self) -> None:
        """持有者可以续期；代次不匹配或已释放时续期失败。"""
        await self._reset()
        epoch = await gtAgentRunLeaseManager.acquire(3, "job-3-a1", "owner-a")
        assert epoch is not None

        assert await gtAgentRunLeaseManager.renew(3, "job-3-a1", epoch) is True
        # 旧代次不能续新租约（模拟被接管后的迟到续期）。
        assert await gtAgentRunLeaseManager.renew(3, "job-3-a1", epoch - 1) is False

        await gtAgentRunLeaseManager.release(3, "job-3-a1")
        assert await gtAgentRunLeaseManager.renew(3, "job-3-a1", epoch) is False

    async def test_owns_requires_run_epoch_and_validity(self) -> None:
        """所有权判定必须三者一致且未过期，避免拿"曾经拥有"当"现在拥有"。"""
        await self._reset()
        epoch = await gtAgentRunLeaseManager.acquire(4, "job-4-a1", "owner-b")
        assert epoch is not None

        assert await gtAgentRunLeaseManager.owns(4, "job-4-a1", epoch) is True
        assert await gtAgentRunLeaseManager.owns(4, "job-4-a2", epoch) is False
        assert await gtAgentRunLeaseManager.owns(4, "job-4-a1", epoch + 1) is False

        await gtAgentRunLeaseManager.release(4, "job-4-a1")
        assert await gtAgentRunLeaseManager.owns(4, "job-4-a1", epoch) is False

    async def test_finish_with_stale_epoch_does_not_overwrite(self) -> None:
        """迟到的旧执行者不能用旧代次改写已有终态或新一轮记录。"""
        await self._reset()
        epoch = await gtAgentRunLeaseManager.acquire(5, "job-5-a1", "owner-c")
        assert epoch is not None
        await gtTaskRunManager.create_pending(
            run_id="job-5-a1", job_id=5, job_attempt_no=1,
            agent_id=5, team_id=1, lease_epoch=epoch,
        )

        written = await gtTaskRunManager.finish(
            "job-5-a1", status=TaskRunStatus.SUCCEEDED, lease_epoch=epoch,
        )
        assert written is True
        # 同一条记录已经是终态，旧代次再结算不得改写。
        stale = await gtTaskRunManager.finish(
            "job-5-a1", status=TaskRunStatus.FAILED, lease_epoch=epoch - 1,
        )
        assert stale is False
        record = await gtTaskRunManager.get_by_run_id("job-5-a1")
        assert record is not None and record.status == TaskRunStatus.SUCCEEDED

    async def test_finish_without_epoch_keeps_legacy_behavior(self) -> None:
        """不传代次时保持旧行为，避免历史调用点被迫一起改。"""
        await self._reset()
        await gtTaskRunManager.create_pending(
            run_id="job-6-a1", job_id=6, job_attempt_no=1,
            agent_id=6, team_id=1, lease_epoch=1,
        )

        assert await gtTaskRunManager.finish("job-6-a1", status=TaskRunStatus.FAILED) is True
        record = await gtTaskRunManager.get_by_run_id("job-6-a1")
        assert record is not None and record.status == TaskRunStatus.FAILED
