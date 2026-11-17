"""Pi Agent Driver：把一轮行动交给 Pi Runtime 执行。

与另外三个 driver 的关键差别（SPIKE-1 结论）：

- **循环所有权在 Pi**。因此 ``host_managed_turn_loop`` 必须是 ``False``：
  该属性为 ``True`` 时 `AgentTurnRunner._run_turn_loop` 会自己驱动"调模型 → 跑工具"，
  与 Pi 内部的循环同时存在，就会出现两套上下文、两套压缩。
- **不支持容器**。与 Claude SDK 驱动一致，显式拒绝 ``enter_container``，
  容器执行仍由 TSP 驱动提供。
- **加急能力不能复用 ``host_managed_turn_loop``**。现有代码用该属性判断"能否加急注入"，
  但 Pi 的中途注入走 Runtime 的 steer 接口，语义与 host 管理的循环无关。
  正式接入时应新增独立能力位（见 .docs/note/decisions/pi-runtime-adoption.md）。
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from model.dbModel.gtScheduleJob import GtScheduleJob

from .base import AgentDriver, AgentDriverConfig, AgentDriverHost, AgentTurnSetup
from .piRuntimeClient import PiRuntimeClient, PiRunResult

logger = logging.getLogger(__name__)

# 单轮等待上限：Pi 侧一次 run 可能包含多次工具往返，取值要宽于普通 LLM 请求。
_RUN_TIMEOUT_SECONDS = 180.0


class PiAgentDriver(AgentDriver):
    """基于 Pi Runtime 的 Agent 驱动。"""

    def __init__(self, host: AgentDriverHost, config: AgentDriverConfig) -> None:
        super().__init__(host, config)
        options = config.options or {}
        self._runtime_url = str(options.get("runtime_url") or "http://127.0.0.1:8181")
        self._runtime_token = str(options.get("runtime_token") or "")
        self._project_id = int(options.get("project_id") or 0)
        # 供内部工具回调写回业务副作用；由装配方注入（见 piInternalTools）。
        self._backend_base_url = str(options.get("backend_base_url") or "")
        self._client: PiRuntimeClient | None = None

    @property
    def host_managed_turn_loop(self) -> bool:
        """Pi 自己跑工具循环，宿主管线不能再驱动一遍。"""
        return False

    @property
    def turn_setup(self) -> AgentTurnSetup:
        # 重试交给运行时与 lease 机制，宿主管线不做额外重试，避免重复执行副作用工具。
        return AgentTurnSetup(max_retries=0)

    async def startup(self) -> None:
        await super().startup()
        self._client = PiRuntimeClient(self._runtime_url, self._runtime_token)
        await self._client.start()
        health = await self._client.health()
        logger.info(
            "[PI] 运行时已连接: %s model_mode=%s sessions=%s",
            self._runtime_url,
            health.get("model_mode"),
            health.get("sessions"),
        )
        await self._client.ensure_session(
            agent_id=self.host.gt_agent.id,
            project_id=self._project_id,
            cwd=self.host.agent_workdir,
        )

    async def shutdown(self) -> None:
        if self._client is not None:
            await self._client.close()
            self._client = None
        await super().shutdown()

    async def cancel_turn(self) -> None:
        """人工取消：通知运行中止，让 Pi 侧尽快收敛而不是继续消耗 token。"""
        run_id = getattr(self, "_active_run_id", None)
        if self._client is not None and run_id:
            await self._client.abort_run(run_id, "人工取消")

    async def run_task_turn(self, job: GtScheduleJob, synced_count: int) -> None:
        """执行一轮：把已注入 history 的提示词交给 Pi，等运行结束后写回结果。"""
        if self._client is None:
            raise RuntimeError("PiAgentDriver 未启动，请先调用 startup()")

        prompt = self._last_user_prompt()
        if not prompt:
            logger.info("[PI] 无待处理提示词，跳过本轮: agent_id=%s", self.host.gt_agent.id)
            return

        session_ref = await self._client.ensure_session(
            agent_id=self.host.gt_agent.id,
            project_id=self._project_id,
            cwd=self.host.agent_workdir,
        )
        # run_id 与 job 绑定，保证同一调度记录重放时幂等。
        run_id = f"job-{job.id}-{uuid.uuid4().hex[:8]}"
        self._active_run_id = run_id

        try:
            await self._client.start_run(
                run_id=run_id,
                session_ref=session_ref,
                prompt=prompt,
                system_prompt=self.host.system_prompt,
                lease_epoch=1,
                backend_base_url=self._backend_base_url,
            )
            result = await self._client.wait_run(run_id, timeout_seconds=_RUN_TIMEOUT_SECONDS)
        finally:
            self._active_run_id = None

        self._log_result(job, result)
        self._record_result(result)

    def _last_user_prompt(self) -> str:
        """从 host 的历史里取最后一条用户消息作为本轮提示词。

        原型阶段只取最近一条：完整的多轮同步需要与 `AgentHistoryStore` 的
        turn 标签配合，属于 PR-004 的范围。
        """
        history = self.host._history  # noqa: SLF001 - host 协议明确暴露该属性
        messages: list[Any] = getattr(history, "messages", []) or []
        for message in reversed(messages):
            if getattr(message, "role", None) == "user":
                content = getattr(message, "content", "")
                if isinstance(content, str):
                    return content
            # 兼容 GtAgentHistory 包装对象
            inner = getattr(message, "message", None)
            if inner is not None and getattr(inner, "role", None) == "user":
                content = getattr(inner, "content", "")
                if isinstance(content, str):
                    return content
        return ""

    def _log_result(self, job: GtScheduleJob, result: PiRunResult) -> None:
        """结算日志：把 run 终态与事件条数写清楚，便于对照 Pi 侧与业务侧状态。"""
        logger.info(
            "[PI] run 结束: agent_id=%s job_id=%s run_id=%s status=%s business_completed=%s events=%d error=%s",
            self.host.gt_agent.id,
            job.id,
            result.run_id,
            result.status,
            result.business_completed,
            len(result.events),
            result.error,
        )

    def _record_result(self, result: PiRunResult) -> None:
        """把运行结果挂到 host 上，供上层写 history 与活动日志。

        原型阶段只记录到日志，不直接写库：history 写入需要遵守 turn 标签约定，
        留给 PR-004 与工具回调一起做，避免这里出现第二套写入口。
        """
        self.last_run_result = result
