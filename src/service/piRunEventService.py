"""运行事件采集：从运行时按游标增量拉取，批量写入 `run_events`。

为什么由 Python 采集而不是 Node 直接写库：数据库只有 Python 这一个写入方，
迁移与事务语义都以此为前提。Node 只负责生成事件与分配序号。

**能力边界要说清**：Python 只能落库"已经被拉到手"的事件。支持持久化缓冲的运行时
可在重启后继续提供归档事件；只有完整性对账通过才确认落库边界，允许运行时清理缓冲。
旧版运行时没有确认端点时只记录告警；能否补回重启前的事件取决于运行时是否保存了缓冲。

采集失败一律不影响运行本身：事件是审计与展示，缺事件不该让一次已完成的业务动作
变成失败；缺口会被记录并如实报告。
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from constants import MessageBusTopic, TaskRunStatus
from dal.db import gtRunEventManager, gtTaskRunManager
from service.messageBus import publish

if TYPE_CHECKING:
    from service.agentService.driver.piRuntimeClient import PiRuntimeClient

logger = logging.getLogger(__name__)

#: 两次拉取的间隔。事件量以生命周期与工具边界为主，200ms 足够接近实时，
#: 又不会把运行时打成一个高频轮询服务。
_COLLECT_INTERVAL_SECONDS = 0.2

#: 收尾时等待采集任务自行停止的上限。超过就强制取消 —— 事件采集不能无限拖住结算。
_STOP_TIMEOUT_SECONDS = 5.0


@dataclass
class RunEventCollector:
    """一次运行的事件采集器。

    用法：`start()` 后进入循环，运行结束调用 `finalize()`。`finalize` 必须执行：
    只靠周期性拉取，最后几条事件（尤其是 `run.succeeded`/`run.failed`）
    往往还没到就退出了。
    """

    client: "PiRuntimeClient"
    run_id: str
    #: 已确认落库的最大连续序号；重启后由数据库读回，不依赖进程内状态。
    cursor: int = 0
    written: int = 0
    #: 是否出现过无法补齐的缺口（用于把运行标记为轨迹不完整）。
    gap_detected: bool = False
    #: 采集过程中的异常计数，仅用于日志与诊断。
    errors: int = 0
    #: 最近一次 finalize 的摘要；confirm 只允许确认这份已完成对账的结果。
    _summary: dict[str, Any] | None = field(default=None, repr=False)
    _task: asyncio.Task[None] | None = field(default=None, repr=False)
    #: 协作式停止标志。不用 task.cancel()：取消可能落在"已拉取、未写库"之间，
    #: 这一批事件就白拉了（真实运行时还能重拉，但没必要制造这种窗口）。
    _stopping: bool = field(default=False, repr=False)
    #: 未知 run 的 404 是终止信号，收尾时也不应继续请求同一个失效来源。
    _unavailable: bool = field(default=False, repr=False)

    async def start(self) -> None:
        """读回已落库游标并启动后台拉取。

        从数据库读游标而不是从 0 开始：Python 重启后接着上次的位置拉，
        避免把已经落库的事件再拉一遍（虽然幂等，但没必要）。
        """
        try:
            rows = await gtRunEventManager.list_after(self.run_id, 0)
            self.cursor = rows[-1].seq if rows else 0
        except Exception:
            # 账本不可用（或尚未初始化）：从 0 开始拉，写入会被幂等约束挡住。
            # 这里绝不能抛 —— 事件采集只是审计，不能因为它让一次运行失败。
            self.errors += 1
            logger.exception("[PI-EVENTS] 读取已落库游标失败，从 0 开始: run_id=%s", self.run_id)
            self.cursor = 0
        self._stopping = False
        self._unavailable = False
        self._task = asyncio.create_task(self._loop())

    async def _loop(self) -> None:
        """周期性拉取，直到被要求停止。"""
        while not self._stopping:
            try:
                await self.sync()
            except asyncio.CancelledError:
                raise
            except Exception:
                # 采集失败不能让运行失败：记一次错误，下个周期再试。
                self.errors += 1
                logger.exception("[PI-EVENTS] 事件拉取失败: run_id=%s cursor=%s", self.run_id, self.cursor)
            await asyncio.sleep(_COLLECT_INTERVAL_SECONDS)

    async def sync(self) -> int:
        """拉取一次并写库，返回本次写入条数。"""
        # driver 包会反向导入采集器，延迟加载异常类型以避免模块初始化时循环依赖。
        from service.agentService.driver.piRuntimeClient import PiRuntimeError

        if self._unavailable:
            # 404 后保留落库结果，避免后台循环和收尾分别重复请求、重复告警。
            return 0
        try:
            payload = await self.client.fetch_events(self.run_id, after_seq=self.cursor)
        except PiRuntimeError as exc:
            if exc.status_code != 404:
                # 网络或服务端故障仍走原来的重试与错误统计，不能误判成永久不可拉取。
                raise
            self._unavailable = True
            self._stopping = True
            logger.warning("[PI-EVENTS] 运行已不可拉取，停止采集并保留已落库事件: run_id=%s", self.run_id)
            return 0
        events: list[dict[str, Any]] = list(payload.get("events") or [])
        if not events:
            return 0

        verdict, written = await gtRunEventManager.append_batch(self.run_id, events)
        if verdict == gtRunEventManager.APPEND_GAP:
            # 缺口：不跳写。游标停住，下个周期从同一位置重试；
            # 若运行时已经无法补齐（缓冲被裁掉），缺口状态会被记录下来。
            self.gap_detected = True
            logger.warning(
                "[PI-EVENTS] 事件序号缺口，暂停推进游标: run_id=%s cursor=%s received=%s",
                self.run_id, self.cursor, [int(e.get("seq") or 0) for e in events[:5]],
            )
            return 0
        if verdict == gtRunEventManager.APPEND_CONFLICT:
            self.gap_detected = True
            logger.error(
                "[PI-EVENTS] 同序号事件内容冲突，保留已落库版本: run_id=%s cursor=%s", self.run_id, self.cursor,
            )
            return 0

        if written:
            self.cursor = max(int(e.get("seq") or 0) for e in events)
            self.written += written
            # append_batch 返回时事务已提交，此时发唤醒才能让订阅方读到已落库数据；
            # 通知丢失只会延迟展示，周期兑底轮询会补上。
            self._publish_committed(written)
        return written

    def _publish_committed(self, written: int) -> None:
        """事务提交后通知订阅方有新事件；发布失败只告警，不能影响采集与业务。"""
        try:
            publish(
                MessageBusTopic.RUN_EVENTS_COMMITTED,
                run_id=self.run_id,
                written=written,
                through_seq=self.cursor,
            )
        except Exception:
            logger.exception("[PI-EVENTS] 事件提交唤醒失败: run_id=%s", self.run_id)

    async def finalize(self) -> dict[str, Any]:
        """停止后台拉取并做最后一次同步，返回采集摘要。

        摘要里带 `complete`：用运行时报告的 `event_count` 对账落库条数。
        对不上就是轨迹不完整，后续的经验与评测不能把它当成完整样本。
        """
        task = self._task
        self._task = None
        self._stopping = True
        if task is not None:
            try:
                # 等它把当前这一轮走完再收尾：本轮可能正在写库。
                # 加超时是为了不让一次卡住的拉取拖住整个运行结算。
                await asyncio.wait_for(task, timeout=_STOP_TIMEOUT_SECONDS)
            except asyncio.TimeoutError:
                logger.warning("[PI-EVENTS] 采集任务未在超时内停止，强制取消: run_id=%s", self.run_id)
                task.cancel()
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.exception("[PI-EVENTS] 采集任务结束时异常: run_id=%s", self.run_id)

        # 收尾要把剩余的拉干净：运行结束时往往还有一批没到（结算事件就在末尾），
        # 只同步一次会漏掉它们，轨迹看起来"少了几条"。
        await self._drain()

        persisted_known = False
        try:
            persisted = await gtRunEventManager.count(self.run_id)
            persisted_known = True
        except Exception:
            self.errors += 1
            logger.exception("[PI-EVENTS] 统计已落库事件失败: run_id=%s", self.run_id)
            persisted = 0
        expected = await self._expected_count()
        # 统计失败时的 0 只是摘要兜底，不能与空运行对账后误删运行时缓冲。
        complete = persisted_known and expected is not None and persisted >= expected
        self._summary = {
            "persisted": persisted,
            "expected": expected,
            "complete": complete,
            "acked": False,
            "gap_detected": self.gap_detected,
            "errors": self.errors,
        }
        if complete:
            # 确认延后到运行终态落库之后，由 confirm() 校验账本不变量。
            logger.info(
                "[PI-EVENTS] 事件已完成对账，等待运行终态后确认清理: run_id=%s persisted=%d expected=%s",
                self.run_id, persisted, expected,
            )
        else:
            # 无法取得期望条数也不能确认完整，必须保留缓冲供后续补拉或人工恢复。
            logger.warning(
                "[PI-EVENTS] 事件不完整，保留运行时缓冲: run_id=%s persisted=%d expected=%s gap=%s",
                self.run_id, persisted, expected, self.gap_detected,
            )
        return dict(self._summary)

    async def confirm(self) -> bool:
        """终态落库后按摘要与账本状态确认运行时清理边界。

        只有完整对账且 `task_runs` 已进入终态才允许 ack；账本查询或 ack 失败只记录日志，
        不能让清理失败覆盖已经完成的业务结算异常。
        """
        summary = self._summary
        if summary is None:
            logger.warning("[PI-EVENTS] 尚未完成事件对账，跳过确认: run_id=%s", self.run_id)
            return False
        if not summary["complete"]:
            logger.info("[PI-EVENTS] 事件不完整，跳过确认: run_id=%s", self.run_id)
            return False

        try:
            task_run = await gtTaskRunManager.get_by_run_id(self.run_id)
        except Exception as exc:
            logger.warning("[PI-EVENTS] 读取运行终态失败，跳过确认: run_id=%s error=%s", self.run_id, exc)
            return False
        terminal_statuses = {
            TaskRunStatus.SUCCEEDED,
            TaskRunStatus.FAILED,
            TaskRunStatus.CANCELLED,
            TaskRunStatus.NEEDS_RECONCILIATION,
        }
        if task_run is None or task_run.status not in terminal_statuses:
            status = task_run.status if task_run is not None else None
            logger.warning("[PI-EVENTS] 运行尚未落终态，跳过确认: run_id=%s status=%s", self.run_id, status)
            return False

        # 清理边界必须另读数据库最大序号，不能依赖 finalize 时可能陈旧的内存游标。
        try:
            up_to_seq = await gtRunEventManager.last_seq(self.run_id)
            acknowledgement = await self.client.ack_events(self.run_id, up_to_seq)
            acked = acknowledgement.get("status") == "acked"
            summary["acked"] = acked
            if not acked:
                # unknown_run 虽返回 200，仍不代表运行时接受了落库确认。
                logger.warning(
                    "[PI-EVENTS] 运行时未确认事件落库: run_id=%s status=%s",
                    self.run_id, acknowledgement.get("status"),
                )
            return acked
        except Exception as exc:
            # 旧版运行时没有 ack 端点属于正常兼容场景，不影响已经完成的终态落库。
            logger.warning("[PI-EVENTS] 事件落库确认失败: run_id=%s error=%s", self.run_id, exc)
            return False

    async def _drain(self, max_rounds: int = 50) -> int:
        """连续拉取直到没有新事件。

        上限存在的意义只是防呆：正常情况下一两轮就追平。真正需要担心的是
        "运行时不断产生新事件"，而运行已经结束，这种情形不存在。
        """
        total = 0
        for _ in range(max_rounds):
            try:
                written = await self.sync()
            except Exception:
                self.errors += 1
                logger.exception("[PI-EVENTS] 收尾同步失败: run_id=%s", self.run_id)
                break
            total += written
            if written == 0:
                break
        return total

    async def _expected_count(self) -> int | None:
        """向运行时询问该运行共有多少事件；拿不到就不下结论。"""
        try:
            status = await self.client.fetch_run_status(self.run_id)
        except Exception:
            return None
        raw = status.get("event_count")
        return int(raw) if isinstance(raw, int) else None
