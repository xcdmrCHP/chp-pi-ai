"""显式运行事件订阅（`subscribe_run_events`）的协议回归。

这里钉住四条诊断页依赖的协议语义：

1. **认证先于订阅**：实例鉴权开启时，未认证连接不能拉取运行轨迹；
2. **ack 先于数据**：订阅确认帧必须排在所有数据帧之前，客户端以此划分新旧数据；
3. **游标只前进不跳号**：补发从客户端给出的 `after_seq` 开始，绝不回退或重置；
4. **资源有界**：每连接订阅数有上限，退订/断连后后台任务与队列必须清理。

与其他 WS 用例同一套路：不启动真实 Tornado，直接构造 handler 并把 `_send`
换成收集器，避免端口与跨进程时序噪声。
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from controller import wsController


def _fake_handler() -> tuple[wsController.EventsWsHandler, list[str]]:
    """构造只保留订阅逻辑依赖的最小 handler；`_send` 换成按序收集器。

    `close` 也必须替身：鉴权拒绝路径会调它，而真实现需要已绑定的 ws_connection。
    """
    sent: list[str] = []
    handler = object.__new__(wsController.EventsWsHandler)

    async def _send(payload: str) -> None:
        sent.append(payload)

    handler._send = _send  # type: ignore[method-assign]
    handler.close = lambda code=None, reason=None: None  # type: ignore[method-assign]
    return handler, sent


def _auth_config(enabled: bool, token: str = "secret") -> SimpleNamespace:
    """构造鉴权配置替身；只提供 on_message 读取的两个字段。"""
    return SimpleNamespace(setting=SimpleNamespace(auth=SimpleNamespace(enabled=enabled, token=token)))


def _page(events: list[dict], *, has_more: bool = False, next_after_seq: int | None = None) -> dict:
    """构造 `query_run_events` 的返回形状，字段与投影服务保持一致。"""
    return {
        "events": events,
        "has_more": has_more,
        "next_after_seq": next_after_seq if next_after_seq is not None else (events[-1]["seq"] if events else 0),
        "persisted_through_seq": events[-1]["seq"] if events else 0,
        "ledger_sequence_status": "continuous",
        "completeness_status": "unknown",
    }


def _event(seq: int) -> dict:
    """构造一条已投影的安全事件，避免测试自己发明投影字段。"""
    return {"seq": seq, "event_type": "run.turn_start", "occurred_at": None, "payload": {}}


@pytest.fixture
def no_bus(monkeypatch):
    """把连接级唤醒订阅换成打点，避免真的挂到全局总线订阅表上。"""
    calls: list[str] = []
    monkeypatch.setattr(
        wsController.messageBus, "subscribe_many",
        lambda topics, callback: calls.append("subscribe"),
    )
    monkeypatch.setattr(
        wsController.messageBus, "unsubscribe_many",
        lambda topics, callback: calls.append("unsubscribe"),
    )
    monkeypatch.setattr(wsController.EventsWsHandler, "_subscribe_events", lambda self: None)
    return calls


async def _subscribe(handler, run_id: str = "job-1-a1", after_seq: int = 0, sid: str = "s1") -> None:
    """发送订阅指令并让出一次事件循环，使入队/发送任务有机会推进。"""
    handler.on_message(json.dumps({
        "type": "subscribe_run_events",
        "subscription_id": sid,
        "run_id": run_id,
        "after_seq": after_seq,
    }))
    await asyncio.sleep(0)
    await asyncio.sleep(0)


async def test_subscription_requires_auth_when_enabled(monkeypatch, no_bus):
    """鉴权开启且未认证时，订阅指令不得建立任何订阅或发出数据帧。"""
    monkeypatch.setattr(wsController.configUtil, "get_app_config", lambda: _auth_config(True))
    handler, sent = _fake_handler()

    handler.on_message(json.dumps({
        "type": "subscribe_run_events",
        "subscription_id": "s1",
        "run_id": "job-1-a1",
        "after_seq": 0,
    }))
    await asyncio.sleep(0)

    assert handler._run_subscriptions() == {}
    assert sent == []


async def test_ack_frame_precedes_data_frames(monkeypatch, no_bus):
    """订阅确认帧必须先于任何数据帧发出，即使历史页可立即读到。"""
    monkeypatch.setattr(wsController.configUtil, "get_app_config", lambda: _auth_config(False))
    handler, sent = _fake_handler()

    async def _query(run_id, *, after_seq=0, limit=50):
        """模拟账本已有两条事件，让补发与 ack 竞争同一发送通道。"""
        return _page([_event(1), _event(2)]) if after_seq == 0 else _page([])

    monkeypatch.setattr(wsController.piRunEventQueryService, "query_run_events", _query)
    monkeypatch.setattr(wsController.gtTaskRunManager, "get_by_run_id", _async_none)

    await _subscribe(handler)
    await asyncio.sleep(0.05)

    decoded = [json.loads(item) for item in sent]
    assert decoded[0]["event"] == "run_events_subscribed"
    assert decoded[0]["subscription_id"] == "s1"
    data_frames = [frame for frame in decoded if frame["event"] == "run_events"]
    assert data_frames, "历史事件应被补发"
    assert all(frame["subscription_id"] == "s1" for frame in data_frames)
    assert all(frame["completeness_status"] == "unknown" for frame in data_frames)

    handler._teardown_run_subscriptions()


async def test_resume_uses_client_cursor(monkeypatch, no_bus):
    """续订从客户端给出的连续游标开始，不重置为 0，也不越过它。"""
    monkeypatch.setattr(wsController.configUtil, "get_app_config", lambda: _auth_config(False))
    handler, sent = _fake_handler()
    requested: list[int] = []

    async def _query(run_id, *, after_seq=0, limit=50):
        """记录每次补发请求的游标，并按真实语义只返回游标之后的事件。"""
        requested.append(after_seq)
        return _page([_event(5)]) if after_seq == 4 else _page([])

    monkeypatch.setattr(wsController.piRunEventQueryService, "query_run_events", _query)
    monkeypatch.setattr(wsController.gtTaskRunManager, "get_by_run_id", _async_none)

    await _subscribe(handler, after_seq=4)
    await asyncio.sleep(0.05)

    assert requested and requested[0] == 4
    decoded = [json.loads(item) for item in sent]
    data = [frame for frame in decoded if frame["event"] == "run_events"]
    assert [event["seq"] for frame in data for event in frame["events"]] == [5]

    handler._teardown_run_subscriptions()


async def test_unsubscribe_clears_subscription_and_tasks(monkeypatch, no_bus):
    """退订必须移除订阅并取消后台任务，避免断页后继续读库。"""
    monkeypatch.setattr(wsController.configUtil, "get_app_config", lambda: _auth_config(False))
    handler, _sent = _fake_handler()

    async def _query(run_id, *, after_seq=0, limit=50):
        """始终返回空页，让轮询进入等待而不制造额外断言噪声。"""
        return _page([])

    monkeypatch.setattr(wsController.piRunEventQueryService, "query_run_events", _query)
    monkeypatch.setattr(wsController.gtTaskRunManager, "get_by_run_id", _async_none)

    await _subscribe(handler)
    subscription = handler._run_subscriptions()["s1"]

    handler.on_message(json.dumps({"type": "unsubscribe_run_events", "subscription_id": "s1"}))
    # 取消是异步完成的：让出一次循环后再断言任务已进入取消态。
    await asyncio.sleep(0)

    assert handler._run_subscriptions() == {}
    assert subscription.sender_task is not None and subscription.sender_task.cancelling() > 0
    assert subscription.poll_task is not None and subscription.poll_task.cancelling() > 0
    assert subscription.queue.empty()


async def test_subscription_count_is_bounded(monkeypatch, no_bus):
    """超过每连接订阅上限时拒绝新订阅，并回带 subscription_id 的错误帧。"""
    monkeypatch.setattr(wsController.configUtil, "get_app_config", lambda: _auth_config(False))
    handler, sent = _fake_handler()

    async def _query(run_id, *, after_seq=0, limit=50):
        """空页让每个订阅只停留在等待状态，专注验证数量上限。"""
        return _page([])

    monkeypatch.setattr(wsController.piRunEventQueryService, "query_run_events", _query)
    monkeypatch.setattr(wsController.gtTaskRunManager, "get_by_run_id", _async_none)

    for index in range(wsController._MAX_RUN_SUBSCRIPTIONS):
        await _subscribe(handler, sid=f"s{index}")
    await asyncio.sleep(0.05)

    await _subscribe(handler, sid="overflow")
    await asyncio.sleep(0.05)

    assert "overflow" not in handler._run_subscriptions()
    errors = [json.loads(item) for item in sent if json.loads(item)["event"] == "error"]
    assert errors and errors[-1]["subscription_id"] == "overflow"

    handler._teardown_run_subscriptions()


async def test_close_releases_all_subscriptions(monkeypatch, no_bus):
    """断连时必须清空全部订阅，否则后台任务和总线回调会随连接泄漏。"""
    monkeypatch.setattr(wsController.configUtil, "get_app_config", lambda: _auth_config(False))
    handler, _sent = _fake_handler()

    async def _query(run_id, *, after_seq=0, limit=50):
        """空页即可，本用例只关心清理。"""
        return _page([])

    monkeypatch.setattr(wsController.piRunEventQueryService, "query_run_events", _query)
    monkeypatch.setattr(wsController.gtTaskRunManager, "get_by_run_id", _async_none)

    await _subscribe(handler, sid="s1")
    await _subscribe(handler, sid="s2")
    handler.on_close()

    assert handler._run_subscriptions() == {}
    assert "unsubscribe" in no_bus


async def _async_none(run_id: str):
    """运行记录替身：返回 None 表示尚未落终态，轮询继续等待而不空转退出。"""
    return None
