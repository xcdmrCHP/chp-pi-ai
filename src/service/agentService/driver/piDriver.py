"""Pi Agent Driver：把一轮行动交给 Pi Runtime 执行。

关键约定（结论来自 SPIKE 与后续核对，见
`.docs/design/2026-11-16-pi-runtime-integration/step4_contract.md`）：

- **循环所有权在 Pi**。``host_managed_turn_loop`` 必须是 ``False``：该属性为 ``True`` 时
  `AgentTurnRunner._run_turn_loop` 会自己驱动"调模型 → 跑工具"，与 Pi 内部循环并存，
  就会出现两套上下文与两套压缩。
- **加急能力独立声明**。``supports_steer`` 为 ``True``，走运行时的 steer 接口；
  不能复用 ``host_managed_turn_loop``，否则 Pi 的加急会被判成不可用。
- **结算必须带业务信号**。run 只有"运行成功 + ``finish_action`` 已被业务侧接受"
  才算成功；否则本方法抛错，让 ``JobConsumer`` 把 job 标为 FAILED 而不是 COMPLETED。
- **run_id 可重放**。同一 job 的同一 attempt 复用同一个 run_id，重放时运行时返回
  duplicate 而不是再跑一遍（副作用工具因此不会重复执行）。
- **不支持容器**。与 Claude SDK 驱动一致，显式拒绝 ``enter_container``。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from constants import (
    ERROR_PI_RUN_LEDGER_UNAVAILABLE as ERROR_PI_RUN_LEDGER_UNAVAILABLE_SHARED,
    AgentActivityStatus,
    AgentActivityType,
    OpenaiApiRole,
    ScheduleJobType,
    TaskRunStatus,
)
from dal.db import gtAgentRunLeaseManager
from exception import TogoException
from model.dbModel.gtScheduleJob import GtScheduleJob
from service import (
    agentActivityService,
    containerExecService,
    piSessionService,
    piToolBridgeService,
    taskRunService,
    worktreeService,
)
from service.piRunEventService import RunEventCollector

from .base import AgentDriver, AgentDriverConfig, AgentDriverHost, AgentTurnSetup
from .piRuntimeClient import PiRuntimeClient, PiRunResult

logger = logging.getLogger(__name__)

# 单轮等待上限：Pi 侧一次 run 可能包含多次工具往返，取值要宽于普通 LLM 请求。
_RUN_TIMEOUT_SECONDS = 180.0

# 工具行动约定：必须随每一轮的 system prompt 下发。
# 宿主循环的驱动靠 `turn_setup.hint_prompt` 在"没有动作"时纠正模型，而 Pi 的循环在
# Node 里，宿主的 hint 机制不参与，所以约束必须前置到系统提示，否则模型会只输出
# 文字（不进聊天室）、不调 finish_action，最终被判 NEEDS_RECONCILIATION。
_TOOL_ACTION_CONTRACT = (
    "\n\n【行动方式】你必须通过调用工具来行动：需要发言时调用 send_chat_msg；"
    "本轮所有行动完成或确认无需发言时，必须调用 finish_action 结束本轮。"
    "直接输出的文字不会出现在聊天室，也不会结束本轮。"
    "finish_action 请单独一批调用，不要与其它工具放在同一批。"
)

# 未拿到业务完成信号时的错误码；上层据此区分"运行失败"与"需要人工核查"。
ERROR_PI_RUN_FAILED = "pi_run_failed"
ERROR_PI_RUN_NEEDS_RECONCILIATION = "pi_run_needs_reconciliation"
#: 任务级运行缺少可归属的 agent_task_id。单独成码，便于运维区分"数据/配置缺陷"
#: 与"模型执行失败"：前者不该消耗 token，也不该被当成一次失败的尝试。
ERROR_PI_TASK_SCOPE_MISSING = "pi_task_scope_missing"
#: 同一 Agent 的租约被其它执行者持有。单独成码，便于把"并发冲突"与"执行失败"分开看：
#: 前者不该计入失败尝试，也不该被当成模型或工具的问题。
ERROR_PI_AGENT_BUSY = "pi_agent_busy"
#: 运行账本不可读或不可写，导致无法判断待核查状态、也无法登记运行事实。
#: 定义在 `constants` 里以便服务层共用，这里保留同名符号供驱动与测试引用。
ERROR_PI_RUN_LEDGER_UNAVAILABLE = ERROR_PI_RUN_LEDGER_UNAVAILABLE_SHARED


class PiAgentDriver(AgentDriver):
    """基于 Pi Runtime 的 Agent 驱动。"""

    def __init__(self, host: AgentDriverHost, config: AgentDriverConfig) -> None:
        super().__init__(host, config)
        options = config.options or {}
        self._runtime_url = str(options.get("runtime_url") or "")
        self._runtime_token = str(options.get("runtime_token") or "")
        self._backend_base_url = str(options.get("backend_base_url") or "")
        self._team_id = int(options.get("team_id") or 0)
        # 生效的系统提示：宿主提示 + 工具行动约定（见 _TOOL_ACTION_CONTRACT）。
        self._effective_system_prompt = f"{host.system_prompt}{_TOOL_ACTION_CONTRACT}"
        # 执行容器可用时补一条路径约定：模型的相对路径都在容器私有目录内解析，
        # 不说清会让它按宿主路径理解、写出一堆读不到的绝对路径。
        from service import containerExecService

        if containerExecService.is_available():
            self._effective_system_prompt += f"\n\n【文件路径】{containerExecService.workspace_paths_note()}"
        self._client: PiRuntimeClient | None = None
        self._active_run_id: str | None = None
        #: 最近一次运行结果；供测试与上层诊断读取。
        self.last_run_result: PiRunResult | None = None

    # ─── 能力声明 ──────────────────────────────────────────────

    @property
    def host_managed_turn_loop(self) -> bool:
        """Pi 自己跑工具循环，宿主管线不能再驱动一遍。"""
        return False

    @property
    def supports_steer(self) -> bool:
        """是否支持运行中插入消息（加急）。

        当前返回 ``False``，因为注入链路尚未接线：加急消息目前只会写进 host 侧
        history，而 Pi 的循环在 Node 进程里，读不到这份 history。若先声明 ``True``，
        加急消息会被当成已送达而实际丢失 —— 比起直接告诉用户“已降级为普通消息”，
        静默丢弃更难排查。

        刻意不复用 ``host_managed_turn_loop``：那是“循环由谁驱动”，与“能否插话”
        是两个问题。

        ## 接线清单（详见 step4_contract.md §11，不要重新分析）

        已就绪：运行时 `/steer` 接口（真调 `agent.steer` + 幂等键去重 + 结算后拒绝）、
        `PiRuntimeClient.steer_run`。待建三处：

        1. 本类新增 `async def steer(message, idempotency_key) -> bool`，
           转发到 `client.steer_run(self._active_run_id, ...)`；
           `_active_run_id` 在 `run_task_turn` 期间已持有。
        2. `ChatRoom._append_message` 在 `insert_immediately=True` 时新加一条分发：
           调目标 Agent 驱动的 `steer`。注意**不能**放进 `AgentTurnRunner._run_turn_loop`
           —— 那个循环对 Pi 驱动不运行。分发不得阻塞消息落库，失败只记日志。
        3. 本属性改为 ``True``（API 层与 `send_chat_msg` 的加急判定都读它）。

        幂等键用 ``f"{room_id}:{message_seq}"``，不要用时间戳/随机值：重试与
        Web 重连会重放同一条消息，随机键会导致重复注入。

        前置依赖：租约与 run 状态落库（PR-007）。之前接会把注入打到已结束的 run 上，
        用户看到“点了加急没反应”。
        """
        return False

    @property
    def turn_setup(self) -> AgentTurnSetup:
        # 重试交给运行时与租约机制，宿主管线不做额外重试，避免重复执行副作用工具。
        return AgentTurnSetup(max_retries=0)

    # ─── 生命周期 ──────────────────────────────────────────────

    async def startup(self) -> None:
        await super().startup()
        if not self._runtime_url or not self._runtime_token:
            raise TogoException(
                "Pi 驱动缺少运行时地址或内部 token：请确认 pi_runtime.enabled=true 且运行时已启动",
                ERROR_PI_RUN_FAILED,
            )
        self._client = PiRuntimeClient(self._runtime_url, self._runtime_token)
        await self._client.start()
        health = await self._client.health()
        logger.info(
            "[PI] 运行时已连接: url=%s model_mode=%s sessions=%s",
            self._runtime_url,
            health.get("model_mode"),
            health.get("sessions"),
        )
        # 这里**不预建会话**：会话按业务作用域在 run 时取。
        # 启动时就建一个"默认会话"，会在任务会话之外多出一条没人用的空会话。

    async def shutdown(self) -> None:
        if self._client is not None:
            await self._client.close()
            self._client = None
        await super().shutdown()

    async def cancel_turn(self) -> None:
        """人工取消：通知运行时中止，让 Pi 尽快收敛而不是继续消耗 token。"""
        if self._client is not None and self._active_run_id:
            await self._client.abort_run(self._active_run_id, "人工取消")

    # ─── 执行 ────────────────────────────────────────────────

    async def run_task_turn(self, job: GtScheduleJob, synced_count: int) -> None:
        """执行一轮：把已注入 history 的提示词交给 Pi，等运行结束后结算。"""
        if self._client is None:
            raise TogoException("PiAgentDriver 未启动，请先调用 startup()", ERROR_PI_RUN_FAILED)

        # 闸门在消费层（JobConsumer）统一执行，避免驱动/宿主任何 early return 绕过。

        prompt = self._build_turn_prompt(job)
        if not prompt:
            # 没有待处理提示词说明本轮无事可做；正常返回，让 job 照常收尾。
            logger.info("[PI] 无待处理提示词，跳过本轮: agent_id=%s, job_id=%s", self.host.gt_agent.id, job.id)
            return

        run_id = self._build_run_id(job)
        # job 代次用于 job_attempt_no；租约代次由 claim() 返回，两者不能混用。
        attempt = self._attempt(job)
        task_data = job.task_data or {}
        room_id = task_data.get("room_id")

        # 先认领租约，再登记工具上下文：**代次必须只有一个来源**。
        # 之前向 Node 与工具桥传的是 `pi_attempt`（job 的 JSON 字段），而账本里
        # 真实的租约代次由 `agent_run_leases` 递增产生，两者不保证相等 ——
        # 结果是工具回调按一个数字校验、租约按另一个数字接管，旧执行者可能通过校验。
        outcome = await taskRunService.claim(
            job,
            agent_id=self.host.gt_agent.id,
            team_id=self._team_id,
            run_id=run_id,
            job_attempt_no=attempt,
        )
        if outcome.reason == taskRunService.BUSY:
            # 另一个执行者正持有该 Agent 的租约。继续跑会让两边同时对同一个 Agent
            # 产生副作用，租约本身就失去意义；抛错让 job 走 FAILED，等下次触发再说。
            raise TogoException(
                f"Agent 正在其它执行者上运行，已跳过本轮: agent_id={self.host.gt_agent.id}",
                ERROR_PI_AGENT_BUSY,
            )
        if outcome.reason != taskRunService.CLAIMED or outcome.claim is None:
            # 账本不可写就不能登记运行事实：没有运行记录与代次，后续工具校验、
            # 结算和恢复都失去依据。宁可本轮失败、等人工重新触发，也不盲目执行。
            raise TogoException(
                f"运行账本不可用，已跳过本轮: agent_id={self.host.gt_agent.id} run_id={run_id}",
                ERROR_PI_RUN_LEDGER_UNAVAILABLE,
            )

        # 代次只有一个来源：账本里的租约代次。
        lease_epoch = outcome.claim.lease_epoch
        # 运行期间周期续期：TTL 只有几分钟，长任务不续期会被误判为可接管，
        # 而 takeover 一旦发生，本进程后续的工具调用会被所有权校验拒绝。
        renew_task = asyncio.create_task(self._renew_lease_periodically(run_id, lease_epoch))

        # 先解析工作目录：任务绑仓库时是 worktree 路径，否则为空（回退 Agent 目录）。
        # 必须在登记上下文之前完成——容器工具要拿临时容器 ID，worktree 创建失败也应
        # 在登记之前抛出，避免留下一个"已登记但没有工作目录"的半状态。
        run_cwd = await worktreeService.resolve_cwd_for_job(job)
        run_container_id: str | None = None
        if run_cwd is not None and worktreeService.container_enabled():
            # 容器开启且任务有 worktree：为该 run 起一个挂 worktree 的临时容器。
            # 不碰 Agent 持久容器（其挂载已固化，重建会毁掉容器内未提交产物）。
            run_container_id = await containerExecService.create_run_container(
                self.host.gt_agent.id, run_id, run_cwd,
            )

        # 登记业务上下文，运行时的工具回调才有归属可查。
        # job_type 与 agent_task_id 必须一并传：`finish_action` 靠它们判断协作任务，
        # 缺失时会把「任务还没做完」的收尾误判为合法结束。
        piToolBridgeService.register_run(
            run_id,
            agent_id=self.host.gt_agent.id,
            team_id=self._team_id,
            lease_epoch=lease_epoch,
            room_id=room_id,
            job_id=job.id,
            job_type=job.job_type,
            agent_task_id=task_data.get("agent_task_id"),
            run_container_id=run_container_id,
        )
        self._active_run_id = run_id
        result: PiRunResult | None = None
        try:
            session_mode, scope_key = self._session_scope(job)
            # 复用上面已解析的工作目录：任务绑仓库时是 worktree，否则回退 Agent 目录。
            session_cwd = run_cwd or self.host.agent_workdir
            # 经服务层取会话：它除了向运行时申请，还会把"该作用域当前用哪个会话"
            # 同步进账本（迁移 0023 的 pi_sessions），使映射在重启/索引丢失后仍有据可查。
            session_ref = await piSessionService.ensure_session(
                self._client,
                agent_id=self.host.gt_agent.id,
                team_id=self._team_id,
                cwd=session_cwd,
                session_mode=session_mode,
                scope_key=scope_key,
            )
            # 会话确定之后才能把关联补上：运行记录先于会话创建。
            await taskRunService.mark_running(run_id, session_ref=session_ref)
            await self._client.start_run(
                run_id=run_id,
                session_ref=session_ref,
                prompt=prompt,
                system_prompt=self._effective_system_prompt,
                lease_epoch=lease_epoch,
                backend_base_url=self._backend_base_url,
            )
            # 事件采集在运行期间就开始：只在结束后一次性拉取，会让"运行中崩溃"
            # 连已经产生的事件都留不下来。采集中途出错不影响运行本身。
            collector = RunEventCollector(client=self._client, run_id=run_id)
            await collector.start()
            try:
                result = await self._client.wait_run(run_id, timeout_seconds=_RUN_TIMEOUT_SECONDS)
            finally:
                summary = await collector.finalize()
                logger.info(
                    "[PI] 事件落库: run_id=%s persisted=%s expected=%s complete=%s gap=%s",
                    run_id, summary["persisted"], summary["expected"],
                    summary["complete"], summary["gap_detected"],
                )
        except Exception:
            # 等待超时/中断时必须主动让运行时停下：否则 Node 里的循环还在跑，
            # 而下面 finally 已经清掉了工具上下文，后续工具调用只会全部被拒，
            # 留下"Python 认为失败、Node 还在产生副作用"的不一致状态。
            await self._abort_quietly(run_id, "Python 侧等待超时或中断")
            # 异常路径不会走到 _settle，所以这里补写终态并释放租约：
            # 否则租约要等 TTL 过期才可被接管，崩溃后表现为"这个 Agent 一直不可用"。
            await taskRunService.finish(
                run_id,
                status=TaskRunStatus.FAILED,
                agent_id=self.host.gt_agent.id,
                error_category="interrupted",
                # 带代次结算：已被接管时不得把新一轮记录改成旧一轮的失败。
                lease_epoch=lease_epoch,
            )
            raise
        finally:
            self._active_run_id = None
            # 先停续期，再清上下文：顺序反了会出现"上下文已清、还在续租"的感知不一致。
            renew_task.cancel()
            # 无论成功失败都收尾：残留上下文会让后续 run 复用过期租约；
            # 未拿到回执的工具调用在这里被标成 UNKNOWN（不是失败，也不代表已生效）。
            await piToolBridgeService.finalize_run(run_id)
            if run_container_id is not None:
                # 临时容器用完即删；失败只告警（由 run_id 标签兜底清理残留）。
                await containerExecService.remove_run_container(run_container_id)

        self.last_run_result = result
        try:
            await self._settle(job, result, lease_epoch=lease_epoch)
        finally:
            # 只有终态结算路径才确认事件；异常等待路径在上面的 except 中直接退出，绝不 ack。
            try:
                await collector.confirm()
            except Exception:
                # 不能让清理确认异常覆盖 _settle 抛出的业务异常或阻断宿主收尾。
                logger.exception("[PI] 事件落库确认异常: run_id=%s", run_id)
            # 无论成功失败都关闭宿主侧的 active turn：
            # Pi 的工具结果不经过 host 循环，不打 ROOM_TURN_FINISH，不补这一条
            # 之后每一轮都会被当成"续跑上一轮"而不再注入新消息。
            await self.host._history.close_active_turn(  # noqa: SLF001 - host 协议暴露该属性
                "本轮已由 Pi Runtime 执行完毕，以下一条新消息为起点。"
            )

    async def _abort_quietly(self, run_id: str, reason: str) -> None:
        """请求中止运行，失败只记日志。

        这里不能把中止失败抛给调用方：调用方已经在处理"本轮失败"，
        再叠一层网络异常只会掩盖原始原因。
        """
        if self._client is None:
            return
        try:
            reply = await self._client.abort_run(run_id, reason)
            logger.warning("[PI] 已请求中止运行: run_id=%s reply=%s", run_id, reply.get("status"))
        except Exception:
            logger.exception("[PI] 请求中止运行失败: run_id=%s", run_id)

    async def _renew_lease_periodically(self, run_id: str, lease_epoch: int) -> None:
        """运行期间周期续期；失败只告警并停止，不主动杀运行。

        不杀的理由：中止需要请求运行时，而续期失败通常意味着数据库或网络异常，
        此时再发中止请求只会叠加失败。失去所有权后，后续工具调用会被实时校验拒绝，
        收尾也会因代次不匹配而不会覆盖新一轮记录。
        """
        interval = max(1.0, gtAgentRunLeaseManager.LEASE_TTL_SECONDS / 3)
        try:
            while True:
                await asyncio.sleep(interval)
                try:
                    renewed = await gtAgentRunLeaseManager.renew(
                        self.host.gt_agent.id, run_id, lease_epoch,
                    )
                except Exception:
                    logger.exception("[PI] 租约续期异常，停止续期: run_id=%s", run_id)
                    return
                if not renewed:
                    logger.warning(
                        "[PI] 租约已不属于当前执行者，停止续期: agent_id=%s run_id=%s epoch=%s",
                        self.host.gt_agent.id, run_id, lease_epoch,
                    )
                    return
        except asyncio.CancelledError:
            raise

    async def _settle(
        self, job: GtScheduleJob, result: PiRunResult, *, lease_epoch: int | None = None,
    ) -> None:
        """按「运行成功 + 业务完成」双重条件结算，不满足则抛错。"""
        logger.info(
            "[PI] run 结束: agent_id=%s job_id=%s run_id=%s status=%s business_completed=%s events=%d error=%s",
            self.host.gt_agent.id, job.id, result.run_id, result.status,
            result.business_completed, len(result.events), result.error,
        )
        # 把模型输出与工具名摘进日志：出问题时"模型到底说了什么、调了什么"是第一现场，
        # 否则只剩一个结算状态，无法区分"模型不听话"与"工具桥断了"。
        logger.info("[PI] run 摘要: %s", self._summarize_events(result))
        # run_id 写进 detail 而不是扩展公共 metadata 结构：活动面板按 detail 展示，
        # 而 metadata 的键位被前端与合并逻辑共同依赖，不为单个驱动新增字段。
        await agentActivityService.add_activity(
            gt_agent=self.host.gt_agent,
            activity_type=AgentActivityType.LLM_INFER,
            status=AgentActivityStatus.SUCCEEDED if result.succeeded else AgentActivityStatus.FAILED,
            detail=f"pi run {result.status} run_id={result.run_id} events={len(result.events)}",
            error_message=result.error,
        )

        # 终态先落账本，再抛错：待核查闸门靠这条记录判断"上次是否需要人工介入"，
        # 顺序反了就会出现"抛了错但账本还显示在跑"的窗口。
        await taskRunService.finish(
            result.run_id,
            status=taskRunService.to_run_status(result.status),
            agent_id=self.host.gt_agent.id,
            # 分类只记可自动判定的粗粒度原因；"上下文污染"这类需要人工判断的不在此臆测。
            error_category=(result.status if not result.succeeded else None),
            # 代次条件：被接管后的迟到结算不得覆盖新一轮运行记录。
            lease_epoch=lease_epoch,
        )

        if result.succeeded:
            return

        # 只有"确实要再跑一次"的失败才推进代次。
        #
        # 代次的唯一作用是让下一次 run_id 变化，从而不命中运行时的幂等缓存。
        # 因此不能对所有非成功结果一律递增：
        # - CANCELLED 是用户主动叫停，job 也不会再被认领，递增只会把它记成一次失败尝试；
        # - NEEDS_RECONCILIATION 表示外部副作用不可确认，此时**重放比不动更危险**：
        #   代次不变时后续触发会命中缓存拿到同样的"待核查"结论（安全但卡住），
        #   递增则会真的再执行一遍可能已经生效的操作。卡住可以人工处理，重复副作用不行。
        # "人工确认后显式重跑"要等账本提供独立状态与显式代次推进，不在此处提前放行。
        if result.status == "FAILED":
            await self._advance_attempt(job)

        if result.status == "NEEDS_RECONCILIATION":
            # 不可确认外部副作用时不得静默重试：交由上层标记失败并等待人工处理。
            # 代次保持不变，因此重复触发只会拿到同一个结论，不会重复执行副作用。
            raise TogoException(
                f"Pi 运行结束但未收到业务完成信号，需要人工核查（外部副作用是否已生效）: "
                f"run_id={result.run_id}；确认无副作用后再显式重跑",
                ERROR_PI_RUN_NEEDS_RECONCILIATION,
            )
        raise TogoException(
            f"Pi 运行失败: run_id={result.run_id}, status={result.status}, error={result.error or '无'}",
            ERROR_PI_RUN_FAILED,
        )

    @staticmethod
    def _summarize_events(result: PiRunResult, *, max_chars: int = 300) -> str:
        """汇总一次运行的关键事件，供日志诊断使用。"""
        texts: list[str] = []
        tools: list[str] = []
        for event in result.events:
            payload = event.get("payload") or {}
            if event.get("eventType") == "run.message_end":
                text = str(payload.get("text") or "").strip()
                # 跳过与 prompt 完全相同的回显（部分网关会把输入当输出返回）。
                if text:
                    texts.append(text)
            elif event.get("eventType") == "run.tool_start":
                name = str(payload.get("toolName") or "")
                if name:
                    tools.append(name)
        joined = " | ".join(texts[-3:])[:max_chars]
        return f"tools={tools or '(无)'} text={joined or '(无)'}"

    async def _advance_attempt(self, job: GtScheduleJob) -> None:
        """把下一次运行的代次写回任务记录。

        写库而不是只放内存：进程重启后仍要从新代次开始，否则会再次命中旧结果。
        写失败只记日志、不覆盖原始错误 —— 它不该掩盖真正的运行失败原因。
        """
        from dal.db import gtScheduleJobManager

        current = self._attempt(job)
        task_data = dict(job.task_data or {})
        task_data["pi_attempt"] = current + 1
        try:
            await gtScheduleJobManager.update_job_task_data(job.id, task_data)
            # 同步内存对象，避免本次调用后续再算 attempt 时读到旧值。
            job.task_data = task_data
        except Exception:
            logger.exception("[PI] 写入下一次 attempt 失败: job_id=%s", job.id)

    # ─── 提示词与身份 ──────────────────────────────────────────

    def _build_turn_prompt(self, job: GtScheduleJob) -> str:
        """取本轮要交给 Pi 的提示词。

        与 host 管理的驱动不同，这里不需要再拼装：房间轮次与协作任务注入的
        都是完整 turn prompt，取最后一条 USER 消息内容即可，避免出现两套提示词格式。
        """
        history = self.host._history  # noqa: SLF001 - host 协议明确暴露该属性
        items: list[Any] = list(history) if hasattr(history, "__iter__") else []
        for item in reversed(items):
            # 用 value_of 而不是直接比较：DB 层可能返回枚举实例，测试替身可能给字符串。
            if OpenaiApiRole.value_of(getattr(item, "role", None)) != OpenaiApiRole.USER:
                continue
            message = getattr(item, "message", None)
            content = getattr(message, "content", None) if message is not None else None
            if isinstance(content, str) and content.strip():
                return content
        # 协作任务模式下 turn prompt 一定已被注入；走到这里说明上游状态异常，
        # 记录后按"无事可做"返回，由 job 正常收尾而不是让整轮崩掉。
        logger.warning(
            "[PI] history 中未找到本轮提示词: agent_id=%s, job_id=%s, job_type=%s",
            self.host.gt_agent.id, job.id, job.job_type,
        )
        return ""

    def _session_scope(self, job: GtScheduleJob) -> tuple[str, str]:
        """解析本次 run 应该落在哪个会话上（第一阶段语义）。

        - 房间轮次（ROOM_MESSAGE）→ `project`：按 Agent 长期复用，保持现有"跨房间连续"
          的记忆表现。第二阶段才切到 `room:<room_key>`。
        - 协作任务（TODO_TASK）→ `task` + `task:<agent_task_id>`：任务级隔离，
          同一任务的重试继续复用同一会话（失败上下文对重试有帮助）。

        区分这两者的意义：都叫 job，但一个是一次发言、一个是独立目标；
        不区分就会因为"复用"而让任务上下文漏进房间对话，或反过来。

        任务 job 缺 `agent_task_id` 属于数据/配置缺陷：既归不到某个任务，也无法
        与房间会话区分。这里抛错而不是回退到 Agent 会话 —— 回退会把任务上下文
        写进房间对话，并让本该任务级的执行悄悄退化成一次普通发言。
        """
        task_data = job.task_data or {}
        if job.job_type == ScheduleJobType.TODO_TASK:
            agent_task_id = task_data.get("agent_task_id")
            if not agent_task_id:
                raise TogoException(
                    f"任务级运行缺少 agent_task_id，无法确定会话作用域: job_id={job.id}",
                    ERROR_PI_TASK_SCOPE_MISSING,
                )
            return "task", f"task:{agent_task_id}"
        if job.job_type == ScheduleJobType.ROOM_MESSAGE and task_data.get("room_id"):
            # 第一阶段仍按 Agent 复用；第二阶段改为 f"room:{room_key}"。
            return "project", ""
        return "project", ""

    def _build_run_id(self, job: GtScheduleJob) -> str:
        """生成稳定的 run_id。

        由 job 与 attempt 共同决定：同一 job 的同一 attempt 重放会命中运行时的
        duplicate 分支，不会重复执行副作用工具；换 attempt 才是一次新的运行。
        """
        return f"job-{job.id}-a{self._attempt(job)}"

    def _attempt(self, job: GtScheduleJob) -> int:
        """读取本次 job 的执行代次，缺省为 1。"""
        raw = (job.task_data or {}).get("pi_attempt", 1)
        try:
            return max(1, int(raw))
        except (TypeError, ValueError):
            logger.warning("[PI] pi_attempt 非法，回退为 1: job_id=%s, value=%r", job.id, raw)
            return 1
