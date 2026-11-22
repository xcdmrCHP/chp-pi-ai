"""运行诊断列表分页（`gtTaskRunManager.list_page`）的持久化回归。

诊断列表是只读面，但参数来自 URL。这里用真实迁移库钉住三件事：

1. **稳定游标翻页**：按 `id` 倒序、`before_id` 向前翻，`has_more` 不靠 count；
2. **过滤只收窄**：team/agent/job 过滤各自生效且可组合；
3. **参数严格有界**：bool（int 子类）、负数、0 页大小、超上限一律拒绝，
   否则会生成失控查询或让 `True` 冒充 1 静默通过。
"""

from __future__ import annotations

import pytest

import service.ormService as ormService
from dal.db import gtTaskRunManager
from model.dbModel.gtScheduleJob import GtScheduleJob
from model.dbModel.gtTaskRun import GtTaskRun
from constants import ScheduleJobStatus
from tests.base import ServiceTestCase


class TestTaskRunListPage(ServiceTestCase):
    """通过真实迁移库验证诊断列表分页与过滤语义。"""

    @classmethod
    async def async_setup_class(cls) -> None:
        await ormService.startup(cls._get_test_db_path())

    @classmethod
    async def async_teardown_class(cls) -> None:
        await ormService.shutdown()

    async def _seed_runs(self, count: int, *, team_id: int = 1, agent_id: int = 1, job_id: int | None = None) -> list[int]:
        """按自增 id 顺序插入若干运行记录，返回插入后的 id 列表（升序）。"""
        ids: list[int] = []
        for index in range(count):
            job = GtScheduleJob(
                agent_id=agent_id,
                task_data={"pi_attempt": 1},
                status=ScheduleJobStatus.FAILED,
            )
            await job.aio_save(force_insert=True)
            record, created = await gtTaskRunManager.create_pending(
                run_id=f"job-{job.id}-a1-{index}",
                job_id=job.id if job_id is None else job_id,
                job_attempt_no=1,
                agent_id=agent_id,
                team_id=team_id,
                lease_epoch=1,
            )
            assert created is True
            ids.append(record.id)
        return ids

    async def _reset(self) -> None:
        await GtTaskRun.delete().aio_execute()
        await GtScheduleJob.delete().aio_execute()

    async def test_pagination_walks_backward_by_cursor(self):
        """倒序分页 + before_id 游标能走完整数据集且不重不漏。"""
        await self._reset()
        ids = await self._seed_runs(5)

        first_rows, first_more = await gtTaskRunManager.list_page(limit=2)
        assert [row.id for row in first_rows] == [ids[4], ids[3]]
        assert first_more is True

        second_rows, second_more = await gtTaskRunManager.list_page(limit=2, before_id=first_rows[-1].id)
        assert [row.id for row in second_rows] == [ids[2], ids[1]]
        assert second_more is True

        third_rows, third_more = await gtTaskRunManager.list_page(limit=2, before_id=second_rows[-1].id)
        assert [row.id for row in third_rows] == [ids[0]]
        assert third_more is False, "最后一页不应声称还有更多"

    async def test_filters_narrow_results(self):
        """team/agent/job 过滤各自生效且可组合。"""
        await self._reset()
        await self._seed_runs(2, team_id=1, agent_id=1)
        await self._seed_runs(2, team_id=2, agent_id=9)

        team_rows, _ = await gtTaskRunManager.list_page(limit=10, team_id=2)
        assert len(team_rows) == 2
        assert all(row.team_id == 2 for row in team_rows)

        agent_rows, _ = await gtTaskRunManager.list_page(limit=10, agent_id=9)
        assert len(agent_rows) == 2
        assert all(row.agent_id == 9 for row in agent_rows)

        job_rows, _ = await gtTaskRunManager.list_page(limit=10, job_id=team_rows[0].job_id)
        assert len(job_rows) == 1

        combined_rows, _ = await gtTaskRunManager.list_page(limit=10, team_id=1, agent_id=1)
        assert len(combined_rows) == 2

        none_rows, none_more = await gtTaskRunManager.list_page(limit=10, team_id=999)
        assert none_rows == []
        assert none_more is False

    async def test_has_more_respects_limit_not_total(self):
        """limit 正好等于剩余行数时不应多报一页。"""
        await self._reset()
        await self._seed_runs(3)

        rows, has_more = await gtTaskRunManager.list_page(limit=3)
        assert len(rows) == 3
        assert has_more is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize("limit", [0, -1, True, False, 1.5, "2", 201])
    async def test_rejects_invalid_limits(self, limit):
        """页大小拒绝非正、bool、非整数与超上限值。"""
        with pytest.raises(ValueError):
            await gtTaskRunManager.list_page(limit=limit)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("field", ["before_id", "team_id", "agent_id", "job_id"])
    @pytest.mark.parametrize("value", [-1, True, 2.5, "3"])
    async def test_rejects_invalid_cursor_and_filters(self, field, value):
        """游标与过滤字段拒绝负数、bool、浮点与字符串，防止 URL 参数绕过校验。"""
        with pytest.raises(ValueError):
            await gtTaskRunManager.list_page(limit=10, **{field: value})
