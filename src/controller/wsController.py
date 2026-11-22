import asyncio
import json
import logging
import tornado.websocket
import service.messageBus as messageBus
from constants import MessageBusTopic, TaskRunStatus
from controller.baseController import allowed_web_origins
from dal.db import gtRunEventManager, gtTaskRunManager
from service import piRunEventQueryService
from util import jsonUtil, configUtil

logger = logging.getLogger(__name__)

_WS_TOPICS = [
    MessageBusTopic.ROOM_MSG_ADDED,
    MessageBusTopic.ROOM_MSG_CHANGED,
    MessageBusTopic.ROOM_STATUS_CHANGED,
    MessageBusTopic.ROOM_ADDED,
    MessageBusTopic.AGENT_STATUS_CHANGED,
    MessageBusTopic.AGENT_CONTAINER_STATE_CHANGED,
    MessageBusTopic.AGENT_ACTIVITY_CHANGED,
    MessageBusTopic.AGENT_MEMORY_CHANGED,
    MessageBusTopic.AGENT_CONTEXT_USAGE_CHANGED,
    MessageBusTopic.SCHEDULE_STATE_CHANGED,
    MessageBusTopic.TEAM_RELOADED,
    MessageBusTopic.TASK_CREATED,
    MessageBusTopic.TASK_CHANGED,
    MessageBusTopic.TASK_EVENT_APPENDED,
]

#: 显式运行事件订阅的唤醒主题；不进 `_WS_TOPICS`（固定主题广播），避免旧客户端收到新事件。
_RUN_WAKE_TOPICS = [MessageBusTopic.RUN_EVENTS_COMMITTED, MessageBusTopic.RUN_STATE_CHANGED]

#: 每连接最多同时持有的运行事件订阅数；超限拒绝而不是挤掉旧订阅（客户端必须显式管理）。
_MAX_RUN_SUBSCRIPTIONS = 4

#: 每个订阅的发送队列上限；超过即暂停并要求客户端重新订阅，绝不静默丢弃中间序号。
_MAX_QUEUED_FRAMES = 200

#: 无总线唤醒时的兑底轮询间隔（秒）。
_FALLBACK_POLL_INTERVAL_SECONDS = 2.0

#: 运行已落终态且事件已追平时停止轮询；唤醒监听保留到退订，保证后续变化仍能触发补发。
_TERMINAL_STATUSES = frozenset({
    TaskRunStatus.SUCCEEDED,
    TaskRunStatus.FAILED,
    TaskRunStatus.CANCELLED,
    TaskRunStatus.NEEDS_RECONCILIATION,
})


class _RunSubscription:
    """一条显式运行事件订阅：发送队列、补发游标与后台任务。"""

    def __init__(self, subscription_id: str, run_id: str, after_seq: int):
        self.subscription_id = subscription_id
        self.run_id = run_id
        # 补发游标：只从已提交的账本视图推进，绝不跳号。
        self.next_seq = after_seq
        self.queue: asyncio.Queue = asyncio.Queue(maxsize=_MAX_QUEUED_FRAMES)
        # 队列溢出后置位：发送循环退出并停止轮询/唤醒，客户端必须重新订阅补齐。
        self.overflowed = False
        self.sender_task: asyncio.Task | None = None
        self.poll_task: asyncio.Task | None = None


class EventsWsHandler(tornado.websocket.WebSocketHandler):
    def check_origin(self, origin: str) -> bool:
        """放行桌面外壳与开发模式的页面源，其余沿用 Tornado 默认的同源判定。

        Tornado 默认拒绝跨源 WS；桌面窗口的 `tauri://localhost` 与后端
        `http://127.0.0.1:<port>` 必然跨源，必须显式加入白名单。
        """
        if origin in allowed_web_origins():
            return True
        return super().check_origin(origin)

    def open(self):
        auth_config = configUtil.get_app_config().setting.auth
        if auth_config.enabled:
            logger.info("[ws] WebSocket opened, waiting for auth")
            return

        logger.info("[ws] WebSocket opened, auth disabled, subscribing events")
        self._subscribe_events()
        self._run_events_authed = True

    def on_close(self):
        logger.info("[ws] WebSocket closed")
        messageBus.unsubscribe_many(_WS_TOPICS, self._on_event)
        # 显式运行事件订阅也要随连接销毁，否则后台任务和总线回调会在断连后继续泄漏。
        self._teardown_run_subscriptions()
        messageBus.unsubscribe_many(_RUN_WAKE_TOPICS, self._on_wake_event)

    def on_message(self, message):
        """处理客户端消息（认证消息与显式运行事件订阅）。"""
        auth_config = configUtil.get_app_config().setting.auth

        # 鉴权未启用：老客户端路径直接订阅固定广播；同时允许显式运行订阅。
        if not auth_config.enabled:
            self._subscribe_events()
            self._handle_run_subscription_message(message)
            return

        # 运行事件订阅必须等实例认证（auth_ok）之后才受理，防止未认证连接拉取轨迹。
        if getattr(self, "_run_events_authed", False):
            self._handle_run_subscription_message(message)
            return

        # 解析消息
        try:
            data = json.loads(message)
        except json.JSONDecodeError:
            logger.warning("[ws] Invalid message format")
            self.close(code=1008, reason="Invalid message")
            return

        # 检查是否为认证消息
        if data.get("type") != "auth":
            logger.warning("[ws] Expected auth message first")
            self.close(code=1008, reason="Auth required")
            return

        # 验证 token
        token = data.get("token", "")
        if token != auth_config.token:
            logger.warning("[ws] Auth failed: wrong token")
            self.close(code=1008, reason="Invalid token")
            return

        # 认证成功：先回一帧 ack，再订阅事件
        logger.info("[ws] Auth succeeded, subscribing events")
        self._run_events_authed = True
        self._send_auth_ack()
        self._subscribe_events()
        # 认证帧可能同时携带订阅指令（前端常在 auth 成功后立刻订阅）。
        self._handle_run_subscription_message(message)

    def _send_auth_ack(self) -> None:
        """回一帧认证确认，前端据此把连接状态从「连接中」置为已连接。

        为什么必须有这一帧：认证成功后原来只订阅事件、不回任何东西，但前端把
        「收到首条消息」当作连接就绪的信号（`wsClient.ts` 的 message 监听）。
        总线上没有事件时前端就一直显示「连接中」，要等到某条房间消息恰好推送
        才变绿——鉴权开启时的稳定复现路径。

        兼容性：旧版前端把「首条任意消息」当成功信号，收到 auth_ok 同样置绿，
        所以新增这一帧对旧前端无害。
        """
        asyncio.create_task(self._send(jsonUtil.json_dump({"event": "auth_ok"})))

    def _subscribe_events(self):
        """订阅消息总线事件。"""
        messageBus.subscribe_many(_WS_TOPICS, self._on_event)

    def _on_event(self, msg: messageBus.EventBusMessage) -> None:
        payload = dict(msg.payload)
        if msg.topic == MessageBusTopic.ROOM_MSG_ADDED:
            payload["event"] = "message"
        if msg.topic == MessageBusTopic.ROOM_MSG_CHANGED:
            payload["event"] = "message_changed"
        if msg.topic == MessageBusTopic.ROOM_STATUS_CHANGED:
            payload["event"] = "room_status"
        if msg.topic == MessageBusTopic.ROOM_ADDED:
            payload["event"] = "room_added"
        if msg.topic == MessageBusTopic.AGENT_STATUS_CHANGED:
            payload["event"] = "agent_status"
        if msg.topic == MessageBusTopic.AGENT_CONTAINER_STATE_CHANGED:
            # 与前端 `agent_container` 对齐：payload 直接带 gt_agent / exec_env /
            # current_container_id，前端复用与 agent_status 同一套身份校验。
            payload["event"] = "agent_container"
        if msg.topic == MessageBusTopic.AGENT_ACTIVITY_CHANGED:
            payload["event"] = "agent_activity"
        if msg.topic == MessageBusTopic.AGENT_MEMORY_CHANGED:
            payload["event"] = "agent_memory_changed"
        if msg.topic == MessageBusTopic.AGENT_CONTEXT_USAGE_CHANGED:
            # payload 直接带 team_id / agent_id / context_usage，前端走与 agent_status
            # 同一套身份校验（agent_id 非数或 <=0 判脏丢弃）。
            payload["event"] = "agent_context_usage"
        if msg.topic == MessageBusTopic.SCHEDULE_STATE_CHANGED:
            payload["event"] = "schedule_state"
        if msg.topic == MessageBusTopic.TEAM_RELOADED:
            payload["event"] = "team_reloaded"
        if msg.topic == MessageBusTopic.TASK_CREATED:
            payload["event"] = "task_created"
        if msg.topic == MessageBusTopic.TASK_CHANGED:
            payload["event"] = "task_changed"
        if msg.topic == MessageBusTopic.TASK_EVENT_APPENDED:
            # 业务事件在 payload 里叫 `task_event`（publish 时已这样命名），
            # 与这里的「消息类型」`event` 错开，避免互相覆盖。
            payload["event"] = "task_event_appended"
        logger.info(f"[ws] event: topic={msg.topic.name}, payload={payload}")
        asyncio.get_event_loop().create_task(self._send(jsonUtil.json_dump(payload)))

    async def _send(self, payload: str) -> None:
        try:
            logger.debug(f"[ws] sending: {payload[:100]}...")
            self.write_message(payload)
            logger.debug(f"[ws] sent successfully")
        except tornado.websocket.WebSocketClosedError:
            logger.info("[ws] WebSocket closed, skipping message")
        except Exception as e:
            logger.error(f"[ws] error sending message: {e}")

    # ---- 显式运行事件订阅（subscribe_run_events / unsubscribe_run_events） ----

    def _run_subscriptions(self) -> dict[str, _RunSubscription]:
        """按连接惰性初始化订阅表；handler 可能不是走 __init__ 构造（测试场景）。"""
        if not hasattr(self, "_run_subscription_map"):
            self._run_subscription_map: dict[str, _RunSubscription] = {}
        return self._run_subscription_map

    def _handle_run_subscription_message(self, message: str | bytes) -> None:
        """解析并分发运行事件订阅指令；指令格式错误只回错误帧，不断连接。"""
        try:
            data = json.loads(message)
        except (json.JSONDecodeError, TypeError, ValueError):
            return
        if not isinstance(data, dict):
            return
        msg_type = data.get("type")
        if msg_type == "subscribe_run_events":
            self._handle_subscribe_run_events(data)
        elif msg_type == "unsubscribe_run_events":
            self._handle_unsubscribe_run_events(data)

    def _handle_subscribe_run_events(self, data: dict) -> None:
        """受理订阅：先回 ack 帧，再启动补发/轮询；任何拒绝都带 subscription_id 回错。"""
        subscription_id = data.get("subscription_id")
        run_id = data.get("run_id")
        if not isinstance(subscription_id, str) or not subscription_id or not isinstance(run_id, str) or not run_id:
            asyncio.create_task(self._send(jsonUtil.json_dump({
                "event": "error",
                "message": "subscribe_run_events 需要 subscription_id 与 run_id",
            })))
            return

        subscriptions = self._run_subscriptions()
        if subscription_id in subscriptions:
            # 同 id 重复订阅按幂等处理：重置游标重新补发，避免旧订阅状态与客户端预期错位。
            self._teardown_subscription(subscriptions.pop(subscription_id))
        if len(subscriptions) >= _MAX_RUN_SUBSCRIPTIONS:
            asyncio.create_task(self._send(jsonUtil.json_dump({
                "event": "error",
                "subscription_id": subscription_id,
                "message": f"运行事件订阅数已达上限 {_MAX_RUN_SUBSCRIPTIONS}，请先退订",
            })))
            return

        try:
            after_seq = int(data.get("after_seq") or 0)
        except (TypeError, ValueError):
            after_seq = 0
        if after_seq < 0:
            after_seq = 0

        subscription = _RunSubscription(subscription_id, run_id, after_seq)
        subscriptions[subscription_id] = subscription

        # 连接级唤醒监听只在第一条订阅时挂上；退订清空后再重新挂。
        if len(subscriptions) == 1:
            messageBus.subscribe_many(_RUN_WAKE_TOPICS, self._on_wake_event)

        # 订阅确认帧先入队：队列是唯一的出帧通道，只有排在所有数据帧之前
        # 才能保证“客户端先看到 ack，再看到数据”这条顺序语义。
        subscription.queue.put_nowait((after_seq, jsonUtil.json_dump({
            "event": "run_events_subscribed",
            "subscription_id": subscription_id,
            "run_id": run_id,
        })))
        subscription.sender_task = asyncio.create_task(self._run_subscription_sender(subscription))
        subscription.poll_task = asyncio.create_task(self._run_subscription_poller(subscription))

    def _handle_unsubscribe_run_events(self, data: dict) -> None:
        """退订：清理该订阅的队列与任务；不存在时静默（幂等）。"""
        subscription_id = data.get("subscription_id")
        subscriptions = self._run_subscriptions()
        subscription = subscriptions.pop(subscription_id, None) if isinstance(subscription_id, str) else None
        if subscription is not None:
            self._teardown_subscription(subscription)
        if not subscriptions:
            # 最后一个订阅退订后释放连接级唤醒监听。
            messageBus.unsubscribe_many(_RUN_WAKE_TOPICS, self._on_wake_event)

    def _teardown_subscription(self, subscription: _RunSubscription) -> None:
        """取消订阅的后台任务并清空队列；队列里的帧已无主，直接丢弃。"""
        subscription.overflowed = True  # 让发送/轮询循环尽快退出
        for task in (subscription.sender_task, subscription.poll_task):
            if task is not None:
                task.cancel()
        while not subscription.queue.empty():
            try:
                subscription.queue.get_nowait()
            except asyncio.QueueEmpty:
                break

    def _teardown_run_subscriptions(self) -> None:
        """断连时清理全部订阅；唤醒监听由 on_close 统一退订。"""
        for subscription in list(self._run_subscriptions().values()):
            self._teardown_subscription(subscription)
        self._run_subscriptions().clear()

    def _on_wake_event(self, msg: messageBus.EventBusMessage) -> None:
        """总线唤醒：对应 run 有订阅时立即补发一段，缩短推送延迟。"""
        run_id = msg.payload.get("run_id")
        if not isinstance(run_id, str):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            # 收到唤醒时事件循环已经不在了（进程收尾）；不补发也不能抛到发布方。
            return
        for subscription in list(self._run_subscriptions().values()):
            if subscription.run_id == run_id and not subscription.overflowed:
                # 回调同步执行，读库放进独立任务避免阻塞发布链路。
                loop.create_task(self._enqueue_run_events(subscription))

    async def _enqueue_run_events(self, subscription: _RunSubscription) -> bool:
        """从已提交账本读取一页事件并投递到订阅队列；失败只告警，游标不动。

        返回本次是否读到新事件；轮询器据此判断“终态且已追平”。
        """
        try:
            page = await piRunEventQueryService.query_run_events(
                subscription.run_id,
                after_seq=subscription.next_seq,
                limit=gtRunEventManager.MAX_PAGE_SIZE,
            )
        except Exception:
            logger.exception("[ws] 运行事件补发读取失败: run_id=%s", subscription.run_id)
            return False
        if subscription.overflowed or not page["events"]:
            return False
        frame = {
            "event": "run_events",
            "subscription_id": subscription.subscription_id,
            "run_id": subscription.run_id,
            "events": page["events"],
            "has_more": page["has_more"],
            "persisted_through_seq": page["persisted_through_seq"],
            "ledger_sequence_status": page["ledger_sequence_status"],
            "completeness_status": page["completeness_status"],
        }
        try:
            subscription.queue.put_nowait((subscription.next_seq, jsonUtil.json_dump(frame)))
            # 游标必须随帧入队一起推进：发送循环发到哪、游标就到哪，不会重复也不会跳号。
            subscription.next_seq = page["next_after_seq"]
        except asyncio.QueueFull:
            # 队列满：置位并停止后续补发/轮询，要求客户端重新订阅，绝不静默丢中间序号。
            subscription.overflowed = True
            logger.warning(
                "[ws] 运行事件订阅队列溢出，等待客户端重新订阅: subscription_id=%s run_id=%s",
                subscription.subscription_id, subscription.run_id,
            )
            return False
        return True

    async def _run_subscription_sender(self, subscription: _RunSubscription) -> None:
        """发送循环：逐帧出队发送；溢出或取消后退出。"""
        try:
            while not subscription.overflowed:
                _seq, payload = await subscription.queue.get()
                await self._send(payload)
        except asyncio.CancelledError:
            pass

    async def _run_subscription_poller(self, subscription: _RunSubscription) -> None:
        """兑底轮询：总线唤醒丢失时保证最终一致；终态且已追平后停止轮询。

        首轮不睡：订阅后立即追赶已落库历史，不让客户端白白等一个周期。
        不管轮询是否已停，唤醒监听都保留到退订，后续提交仍能触发补发。
        """
        try:
            first_round = True
            while not subscription.overflowed:
                if not first_round:
                    await asyncio.sleep(_FALLBACK_POLL_INTERVAL_SECONDS)
                first_round = False
                got_new = await self._enqueue_run_events(subscription)
                if got_new or subscription.overflowed:
                    continue
                task_run = await gtTaskRunManager.get_by_run_id(subscription.run_id)
                # 终态 + 本轮没读到新事件 = 已追平账本，减少空转；后续提交靠唤醒补。
                if task_run is not None and task_run.status in _TERMINAL_STATUSES:
                    logger.info(
                        "[ws] 运行已终态且事件追平，停止轮询: subscription_id=%s run_id=%s",
                        subscription.subscription_id, subscription.run_id,
                    )
                    return
        except asyncio.CancelledError:
            pass
