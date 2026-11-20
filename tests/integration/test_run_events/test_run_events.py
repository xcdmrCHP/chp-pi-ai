"""运行事件落库（`run_events`）的幂等与完整性规则。

事件表的用途是"重连能补齐、事后能回放"。这两个用途都建立在三条规则上，
本文件逐条钉住：

1. **重复拉取无副作用**：轮询重试会把同一段事件送来多次，写库必须幂等；
2. **序号必须连续**：发现缺口时不能跳过它去写后面的，否则"轨迹完整"变成假命题；
3. **同号不同内容是冲突，不是覆盖**：事件落库即为事实，两种说法要暴露出来。

另外验证采集器的收尾对账：用运行时的 `event_count` 判断是否完整，
对不上时明确标记为不完整，而不是假装成功。
"""

from __future__ import annotations

import os
import sys
from typing import Any

import pytest

import service.ormService as ormService
from dal.db import gtRunEventManager
from model.dbModel.gtRunEvent import GtRunEvent
from service.piRunEventService import RunEventCollector
from tests.base import ServiceTestCase

if os.name == "posix" and sys.platform == "darwin":
    os.environ.setdefault("OBJC_DISABLE_INITIALIZE_FORK_SAFETY", "YES")


def _event(seq: int, event_type: str = "run.message_end") -> dict[str, Any]:
    """构造一条运行时形状的事件。"""
    return {
        "eventId": f"evt-{seq}",
        "runId": "job-1-a1",
        "seq": seq,
        "eventType": event_type,
        "occurredAt": "2026-11-19T10:00:00Z",
        "payload": {"text": f"e{seq}"},
    }


class TestRunEventPersistence(ServiceTestCase):
    """验证事件落库规则。"""

    @classmethod
    async def async_setup_class(cls):
        db_path = cls._get_test_db_path()
        await ormService.startup(db_path)

    @classmethod
    async def async_teardown_class(cls):
        await ormService.shutdown()

    async def _reset(self) -> None:
        await GtRunEvent.delete().aio_execute()

    async def test_batch_appends_in_order(self):
        """连续事件整批写入，游标推进到最后一条。"""
        await self._reset()

        verdict, written = await gtRunEventManager.append_batch(
            "job-1-a1", [_event(1), _event(2), _event(3)],
        )

        assert verdict == gtRunEventManager.APPEND_OK
        assert written == 3
        assert await gtRunEventManager.last_seq("job-1-a1") == 3

    async def test_repeated_batch_is_idempotent(self):
        """同一批事件重放两次只写一次：轮询重试不该产生重复行。"""
        await self._reset()
        batch = [_event(1), _event(2)]

        await gtRunEventManager.append_batch("job-1-a1", batch)
        verdict, written = await gtRunEventManager.append_batch("job-1-a1", batch)

        assert verdict == gtRunEventManager.APPEND_OK
        assert written == 0, "重放不应写入新行"
        assert await gtRunEventManager.count("job-1-a1") == 2

    async def test_gap_stops_the_batch(self):
        """缺一条时整批拒绝：跳写会让"完整轨迹"变成假命题。"""
        await self._reset()

        verdict, written = await gtRunEventManager.append_batch(
            "job-1-a1", [_event(1), _event(3)],
        )

        assert verdict == gtRunEventManager.APPEND_GAP
        # 已经连续的 1 可以写入，但 3 不能越过缺失的 2。
        assert written == 1
        assert await gtRunEventManager.last_seq("job-1-a1") == 1

    async def test_same_seq_different_type_is_a_conflict(self):
        """同序号不同事件类型：保留已落库版本并报告冲突。"""
        await self._reset()
        await gtRunEventManager.append_batch("job-1-a1", [_event(1, "run.tool_start")])

        verdict, _ = await gtRunEventManager.append_batch(
            "job-1-a1", [_event(1, "run.tool_end")],
        )

        assert verdict == gtRunEventManager.APPEND_CONFLICT
        stored = await gtRunEventManager.list_after("job-1-a1", 0)
        assert len(stored) == 1
        assert stored[0].event_type == "run.tool_start", "冲突时不得覆盖已落库事实"

    async def test_list_after_returns_cursor_window(self):
        """按游标读取：Web 重连补齐只拿 `seq > after_seq` 的部分。"""
        await self._reset()
        await gtRunEventManager.append_batch("job-1-a1", [_event(i) for i in range(1, 6)])

        rows = await gtRunEventManager.list_after("job-1-a1", after_seq=3)

        assert [row.seq for row in rows] == [4, 5]


class _FakeClient:
    """按预设批次返回事件，并报告一个期望的事件总数。"""

    def __init__(self, batches: list[list[dict[str, Any]]], expected: int | None = None):
        self._batches = batches
        self._expected = expected
        self.calls: list[int] = []

    async def fetch_events(self, run_id: str, *, after_seq: int = 0) -> dict[str, Any]:
        self.calls.append(after_seq)
        batch = self._batches.pop(0) if self._batches else []
        return {"run_id": run_id, "events": batch}

    async def fetch_run_status(self, run_id: str) -> dict[str, Any]:
        return {"status": "SUCCEEDED", "event_count": self._expected}


class TestRunEventCollector(ServiceTestCase):
    """验证采集器的游标推进与完整性对账。"""

    @classmethod
    async def async_setup_class(cls):
        db_path = cls._get_test_db_path()
        await ormService.startup(db_path)

    @classmethod
    async def async_teardown_class(cls):
        await ormService.shutdown()

    async def _reset(self) -> None:
        await GtRunEvent.delete().aio_execute()

    @pytest.mark.asyncio
    async def test_collector_advances_cursor_across_batches(self):
        """两批事件依次落库，游标从 0 推进到 3。"""
        await self._reset()
        client = _FakeClient([[_event(1), _event(2)], [_event(3)]], expected=3)
        collector = RunEventCollector(client=client, run_id="job-1-a1")  # type: ignore[arg-type]

        # 按真实用法：启动采集后交给它自己跑，最后由 finalize 收尾并追平剩余事件。
        await collector.start()
        summary = await collector.finalize()

        assert collector.cursor == 3
        assert summary["persisted"] == 3
        assert summary["complete"] is True
        assert summary["gap_detected"] is False

    @pytest.mark.asyncio
    async def test_collector_reports_incomplete_when_events_are_missing(self):
        """运行时说有 5 条、实际只拿到 2 条：明确标记不完整，不假装成功。"""
        await self._reset()
        client = _FakeClient([[_event(1), _event(2)]], expected=5)
        collector = RunEventCollector(client=client, run_id="job-1-a1")  # type: ignore[arg-type]

        await collector.start()
        summary = await collector.finalize()

        assert summary["persisted"] == 2
        assert summary["expected"] == 5
        assert summary["complete"] is False

    @pytest.mark.asyncio
    async def test_collector_resumes_from_persisted_cursor(self):
        """已经落库 2 条后再启动采集，应从 2 之后拉，而不是从 0 重拉。"""
        await self._reset()
        await gtRunEventManager.append_batch("job-1-a1", [_event(1), _event(2)])
        client = _FakeClient([[_event(3)]], expected=3)
        collector = RunEventCollector(client=client, run_id="job-1-a1")  # type: ignore[arg-type]

        await collector.start()
        summary = await collector.finalize()

        assert client.calls[0] == 2, "首次拉取应带上次落库的游标"
        assert summary["persisted"] == 3
        assert summary["complete"] is True

    @pytest.mark.asyncio
    async def test_collector_survives_fetch_failures(self):
        """拉取抛错不传播：事件是审计，不该让一次已完成运转变失败。"""
        await self._reset()

        class _Broken:
            async def fetch_events(self, run_id: str, *, after_seq: int = 0):
                raise RuntimeError("runtime down")

            async def fetch_run_status(self, run_id: str):
                raise RuntimeError("runtime down")

        collector = RunEventCollector(client=_Broken(), run_id="job-1-a1")  # type: ignore[arg-type]
        await collector.start()
        summary = await collector.finalize()

        # expected 拿不到时不下"完整"的结论，但也不抛错。
        assert summary["expected"] is None
        assert summary["complete"] is False
        assert collector.errors >= 1
