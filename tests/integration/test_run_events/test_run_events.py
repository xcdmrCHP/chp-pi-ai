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

import asyncio
import logging
import os
import sys
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import service.ormService as ormService
from constants import TaskRunStatus
from dal.db import gtRunEventManager, gtTaskRunManager
from model.dbModel.gtRunEvent import GtRunEvent
from model.dbModel.gtTaskRun import GtTaskRun
from service.agentService.driver.piRuntimeClient import PiRuntimeClient, PiRuntimeError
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
        """分别记录拉取与确认边界，防止只验证摘要却漏掉缓冲清理行为。"""
        self._batches = batches
        self._expected = expected
        self.calls: list[int] = []
        self.ack_calls: list[tuple[str, int]] = []

    async def fetch_events(self, run_id: str, *, after_seq: int = 0) -> dict[str, Any]:
        """保留调用游标，验证重启与断点续传不会跳过未落库事件。"""
        self.calls.append(after_seq)
        batch = self._batches.pop(0) if self._batches else []
        return {"run_id": run_id, "events": batch}

    async def fetch_run_status(self, run_id: str) -> dict[str, Any]:
        """让完整性断言独立于事件批次，能模拟运行时尚有未拉取缓冲。"""
        return {"status": "SUCCEEDED", "event_count": self._expected}

    async def ack_events(self, run_id: str, up_to_seq: int) -> dict[str, Any]:
        """记录确认请求以验证不完整轨迹绝不会触发运行时清理。"""
        self.ack_calls.append((run_id, up_to_seq))
        return {"status": "acked", "remaining": 0}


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
        await GtTaskRun.delete().aio_execute()

    async def _set_run_status(self, status: TaskRunStatus) -> None:
        """为确认测试建立账本记录，明确区分运行中与已终态。"""
        await gtTaskRunManager.create_pending(
            run_id="job-1-a1", job_id=1, job_attempt_no=1, agent_id=1, team_id=1, lease_epoch=1,
        )
        if status == TaskRunStatus.RUNNING:
            # 非终态必须经真实状态迁移构造，防止仅靠事件完整就提前清理缓冲。
            await gtTaskRunManager.mark_running("job-1-a1", session_id=None)
        else:
            # 通过账本接口落终态，让确认测试覆盖实际持久化前置条件。
            await gtTaskRunManager.finish("job-1-a1", status=status)

    @pytest.mark.asyncio
    async def test_collector_advances_cursor_across_batches(self):
        """两批事件依次落库，终态写入后才允许确认清理。"""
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
        assert summary["acked"] is False
        assert client.ack_calls == []

        await self._set_run_status(TaskRunStatus.SUCCEEDED)
        assert await collector.confirm() is True
        assert collector._summary is not None
        assert collector._summary["acked"] is True
        assert client.ack_calls == [("job-1-a1", await gtRunEventManager.last_seq("job-1-a1"))]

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
        assert summary["acked"] is False
        assert client.ack_calls == []

        await self._set_run_status(TaskRunStatus.SUCCEEDED)
        assert await collector.confirm() is False
        assert collector._summary is not None
        assert collector._summary["acked"] is False
        assert client.ack_calls == []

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
        assert summary["acked"] is False
        assert client.ack_calls == []

        await self._set_run_status(TaskRunStatus.SUCCEEDED)
        assert await collector.confirm() is True
        assert collector._summary is not None
        assert collector._summary["acked"] is True
        assert client.ack_calls == [("job-1-a1", 3)]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("event_count", [0, 2])
    async def test_ack_uses_database_boundary_instead_of_memory_cursor(self, event_count: int):
        """确认时单独读数据库边界，既覆盖空运行也排除陈旧内存游标。"""
        await self._reset()
        await gtRunEventManager.append_batch("job-1-a1", [_event(i) for i in range(1, event_count + 1)])
        client = _FakeClient([], expected=event_count)
        collector = RunEventCollector(client=client, run_id="job-1-a1", cursor=999)  # type: ignore[arg-type]

        summary = await collector.finalize()

        assert summary["persisted"] == event_count
        assert summary["complete"] is True
        assert summary["acked"] is False
        assert client.ack_calls == []

        await self._set_run_status(TaskRunStatus.SUCCEEDED)
        assert await collector.confirm() is True
        assert collector._summary is not None
        assert collector._summary["acked"] is True
        assert await gtRunEventManager.last_seq("job-1-a1") == event_count
        assert client.ack_calls == [("job-1-a1", event_count)]

    @pytest.mark.asyncio
    async def test_ack_404_does_not_fail_finalize(self, caplog: pytest.LogCaptureFixture):
        """旧运行时没有确认端点时仍完成对账，只产生 warning 而不增加采集错误。"""
        await self._reset()
        client = _FakeClient([[_event(1)]], expected=1)
        collector = RunEventCollector(client=client, run_id="job-1-a1")  # type: ignore[arg-type]
        with patch.object(client, "ack_events", new=AsyncMock(
            side_effect=PiRuntimeError("POST events/ack 失败: HTTP 404", status_code=404),
        )) as ack, caplog.at_level(logging.WARNING, logger="service.piRunEventService"):
            summary = await collector.finalize()
            assert summary["acked"] is False
            ack.assert_not_awaited()

            await self._set_run_status(TaskRunStatus.SUCCEEDED)
            assert await collector.confirm() is False

        ack.assert_awaited_once_with("job-1-a1", 1)
        assert summary["complete"] is True
        assert collector._summary is not None
        assert collector._summary["acked"] is False
        assert summary["errors"] == 0
        assert any(record.levelno == logging.WARNING and "确认失败" in record.message for record in caplog.records)
        assert not any(record.levelno >= logging.ERROR for record in caplog.records)

    @pytest.mark.asyncio
    async def test_unknown_run_ack_is_not_reported_as_accepted(self):
        """HTTP 200 的 unknown_run 不能被误记为运行时已经接受确认。"""
        await self._reset()
        client = _FakeClient([[_event(1)]], expected=1)
        collector = RunEventCollector(client=client, run_id="job-1-a1")  # type: ignore[arg-type]
        with patch.object(client, "ack_events", new=AsyncMock(return_value={"status": "unknown_run"})) as ack:
            summary = await collector.finalize()
            assert summary["acked"] is False
            ack.assert_not_awaited()

            await self._set_run_status(TaskRunStatus.SUCCEEDED)
            assert await collector.confirm() is False

        ack.assert_awaited_once_with("job-1-a1", 1)
        assert summary["complete"] is True
        assert collector._summary is not None
        assert collector._summary["acked"] is False

    @pytest.mark.asyncio
    async def test_archived_run_still_reconciles_and_acks(self):
        """Node 重启后的归档状态仍携带总数，应继续拉取、对账并确认。"""
        await self._reset()
        client = _FakeClient([[_event(1), _event(2)]], expected=2)
        collector = RunEventCollector(client=client, run_id="job-1-a1")  # type: ignore[arg-type]
        with patch.object(client, "fetch_run_status", new=AsyncMock(return_value={
            "run_id": "job-1-a1", "status": "ARCHIVED", "archived": True, "event_count": 2,
        })):
            summary = await collector.finalize()

        assert summary["persisted"] == summary["expected"] == 2
        assert summary["complete"] is True
        assert summary["acked"] is False
        assert client.ack_calls == []

        await self._set_run_status(TaskRunStatus.SUCCEEDED)
        assert await collector.confirm() is True
        assert collector._summary is not None
        assert collector._summary["acked"] is True
        assert client.ack_calls == [("job-1-a1", 2)]

    @pytest.mark.asyncio
    async def test_complete_running_run_retains_buffer_until_terminal_status(self, caplog: pytest.LogCaptureFixture):
        """防止完整事件在 RUNNING 时提前清缓冲，留下崩溃后无终态可核查而重跑副作用的窗口。"""
        await self._reset()
        client = _FakeClient([[_event(1)]], expected=1)
        collector = RunEventCollector(client=client, run_id="job-1-a1")  # type: ignore[arg-type]
        summary = await collector.finalize()
        await self._set_run_status(TaskRunStatus.RUNNING)

        assert summary["complete"] is True
        assert summary["acked"] is False
        assert client.ack_calls == []
        task_run = await gtTaskRunManager.get_by_run_id("job-1-a1")
        assert task_run is not None
        assert task_run.status == TaskRunStatus.RUNNING

        with caplog.at_level(logging.WARNING, logger="service.piRunEventService"):
            assert await collector.confirm() is False

        assert collector._summary is not None
        assert collector._summary["acked"] is False
        assert client.ack_calls == []
        assert any(
            record.levelno == logging.WARNING
            and "运行尚未落终态" in record.message
            and "run_id=job-1-a1" in record.message
            for record in caplog.records
        )

    @pytest.mark.asyncio
    async def test_events_404_stops_background_and_final_drain(self, caplog: pytest.LogCaptureFixture):
        """未知 run 后后台任务自行结束，重复同步和收尾都不再请求或累加错误。"""
        await self._reset()
        client = _FakeClient([])
        collector = RunEventCollector(client=client, run_id="job-1-a1")  # type: ignore[arg-type]
        with patch.object(client, "fetch_events", new=AsyncMock(
            side_effect=PiRuntimeError("GET events 失败: HTTP 404", status_code=404),
        )) as fetch, caplog.at_level(logging.WARNING, logger="service.piRunEventService"):
            await collector.start()
            assert collector._task is not None
            await asyncio.wait_for(collector._task, timeout=1.0)
            assert await collector.sync() == 0
            summary = await collector.finalize()
            await self._set_run_status(TaskRunStatus.SUCCEEDED)
            assert await collector.confirm() is False

        fetch.assert_awaited_once_with("job-1-a1", after_seq=0)
        assert summary["complete"] is False
        assert summary["acked"] is False
        assert summary["errors"] == 0
        assert client.ack_calls == []
        assert sum("运行已不可拉取" in record.message for record in caplog.records) == 1
        assert not any(record.levelno >= logging.ERROR for record in caplog.records)

    @pytest.mark.asyncio
    async def test_unknown_expected_count_retains_buffer(self, caplog: pytest.LogCaptureFixture):
        """即使拿到了事件，没有期望条数也只能保留缓冲并明确告警。"""
        await self._reset()
        client = _FakeClient([[_event(1)]])
        collector = RunEventCollector(client=client, run_id="job-1-a1")  # type: ignore[arg-type]
        with caplog.at_level(logging.WARNING, logger="service.piRunEventService"):
            summary = await collector.finalize()
            await self._set_run_status(TaskRunStatus.SUCCEEDED)
            assert await collector.confirm() is False

        assert summary["expected"] is None
        assert summary["complete"] is False
        assert summary["acked"] is False
        assert client.ack_calls == []
        assert any("保留运行时缓冲" in record.message for record in caplog.records)

    @pytest.mark.asyncio
    async def test_failed_count_cannot_ack_an_empty_run(self):
        """统计失败的默认 0 不等于已验证空账本，不能因此删除远端缓冲。"""
        await self._reset()
        client = _FakeClient([], expected=0)
        collector = RunEventCollector(client=client, run_id="job-1-a1")  # type: ignore[arg-type]
        with patch.object(gtRunEventManager, "count", new=AsyncMock(side_effect=RuntimeError("database down"))):
            summary = await collector.finalize()
        await self._set_run_status(TaskRunStatus.SUCCEEDED)
        assert await collector.confirm() is False

        assert summary["complete"] is False
        assert summary["acked"] is False
        assert summary["errors"] == 1
        assert client.ack_calls == []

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
        assert summary["acked"] is False


@pytest.mark.asyncio
async def test_runtime_client_ack_posts_exact_boundary():
    """瘦客户端只转发协议参数，运行时决定确认后的剩余缓冲量。"""
    client = PiRuntimeClient("http://127.0.0.1:1", "test-token")
    with patch.object(client, "_request", new=AsyncMock(return_value={"status": "acked", "remaining": 2})) as request:
        result = await client.ack_events("job-1-a1", 7)

    request.assert_awaited_once_with("POST", "/internal/v1/runs/job-1-a1/events/ack", {"up_to_seq": 7})
    assert result == {"status": "acked", "remaining": 2}


@pytest.mark.asyncio
@pytest.mark.parametrize("status_code", [404, 500])
async def test_runtime_client_preserves_http_error_status(status_code: int):
    """真实请求封装必须保留状态码，采集器才能只对 404 停止而保留其他故障重试。"""
    client = PiRuntimeClient("http://127.0.0.1:1", "test-token")
    response = MagicMock(status=status_code)
    response.text = AsyncMock(return_value="runtime error")
    session = MagicMock()
    session.request.return_value.__aenter__.return_value = response
    with patch.object(client, "_session", session), pytest.raises(PiRuntimeError) as caught:
        await client.fetch_events("job-1-a1", after_seq=2)

    assert caught.value.status_code == status_code
    assert f"HTTP {status_code}" in str(caught.value)
