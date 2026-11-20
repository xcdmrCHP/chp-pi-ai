"""Pi Runtime 的 HTTP 客户端。

设计意图：Python 侧只通过这层访问 Node 运行时的内部接口，业务代码不直接拼 URL，
这样协议变更时只有一处需要改，也便于在测试里替换成假实现。

约束：
- 只允许访问回环地址；配置成外网地址直接拒绝，避免内部 token 泄露到网络。
- 所有请求带内部 token；运行时侧对非健康检查接口强制校验。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

import aiohttp

# 运行时只应部署在本机：Python 与 Node 是同机两个进程，跨机调用没有意义且放大攻击面。
_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}

# run 终态集合；轮询等待时以这些值为收敛条件。
_TERMINAL_RUN_STATES = {
    "SUCCEEDED",
    "FAILED",
    "CANCELLED",
    "NEEDS_RECONCILIATION",
}


class PiRuntimeError(RuntimeError):
    """Pi Runtime 调用失败，保留 HTTP 状态以便调用方区分终止与可重试错误。"""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        """允许无 HTTP 响应的旧调用继续只传消息，避免依赖异常文本判断状态。"""
        super().__init__(message)
        self.status_code = status_code


@dataclass
class PiRunResult:
    """一次 Pi 运行的最终结果。"""

    run_id: str
    status: str
    business_completed: bool
    events: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None

    @property
    def succeeded(self) -> bool:
        """成功判定要同时满足运行成功与业务完成，避免把"模型不说话了"当成功。"""
        return self.status == "SUCCEEDED" and self.business_completed


class PiRuntimeClient:
    """Pi Runtime 内部接口的瘦客户端。"""

    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        timeout_seconds: float = 30.0,
        poll_interval_seconds: float = 0.1,
    ) -> None:
        host = urlparse(base_url).hostname or ""
        if host not in _LOOPBACK_HOSTS:
            raise PiRuntimeError(f"Pi Runtime 只允许回环地址，当前为 {base_url!r}")
        if len(token) < 8:
            raise PiRuntimeError("内部 token 缺失或过短")
        self._base_url = base_url.rstrip("/")
        self._token = token
        self._timeout = aiohttp.ClientTimeout(total=timeout_seconds)
        self._poll_interval = poll_interval_seconds
        self._session: aiohttp.ClientSession | None = None
        # 会话引用缓存：键是 (agent_id, scope_key)。
        #
        # 只用 agent_id 做键是不够的 —— 同一 Agent 现在可能同时有"房间会话"和
        # "任务会话"（第一阶段按此拆分），只按 agent 缓存会让两者互相顶掉。
        self._session_refs: dict[tuple[int, str], str] = {}
        # 完整记录缓存（含 session_file）：账本要记文件路径，运行只要 ref。
        # 两者必须同源，不能各发一份请求，否则同一 scope 可能拿到不同结果。
        self._session_records: dict[tuple[int, str], dict[str, Any]] = {}

    async def __aenter__(self) -> "PiRuntimeClient":
        await self.start()
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.close()

    async def start(self) -> None:
        if self._session is None:
            self._session = aiohttp.ClientSession(timeout=self._timeout)

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()
            self._session = None

    @property
    def _headers(self) -> dict[str, str]:
        return {"x-internal-token": self._token}

    async def _request(self, method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        if self._session is None:
            raise PiRuntimeError("客户端尚未 start()")
        url = f"{self._base_url}{path}"
        # 网络层错误不重试：工具调用可能已在运行时侧产生副作用，盲目重试会重复执行。
        async with self._session.request(method, url, json=payload, headers=self._headers) as response:
            text = await response.text()
            if response.status >= 400:
                # 保留结构化状态码：未知 run 的 404 不应被采集器当作暂时故障反复重试。
                raise PiRuntimeError(
                    f"{method} {path} 失败: HTTP {response.status} {text[:300]}",
                    status_code=response.status,
                )
            if not text:
                return {}
            import json

            return json.loads(text)

    async def health(self) -> dict[str, Any]:
        """健康检查不需要 token，便于运维脚本快速判断运行时是否起来。"""
        if self._session is None:
            await self.start()
        assert self._session is not None
        async with self._session.get(f"{self._base_url}/internal/v1/health") as response:
            return await response.json()

    async def ensure_session(
        self,
        agent_id: int,
        project_id: int,
        cwd: str,
        session_mode: str = "project",
        scope_key: str = "",
    ) -> str:
        """取得（或首次创建）会话引用。

        Args:
            session_mode: ``project`` = 按 Agent 长期复用（房间轮次）；``task`` = 按
                ``scope_key`` 的任务级复用。**默认必须是 project**：默认 task 会让每次
                进程启动都新建会话，表现为"重启后 Agent 失忆"（实测踩到过）。
            scope_key: 任务级会话的业务作用域，如 ``task:123``。为空时只按 Agent 复用。
        """
        record = await self.ensure_session_record(
            agent_id=agent_id, project_id=project_id, cwd=cwd,
            session_mode=session_mode, scope_key=scope_key,
        )
        return str(record["session_ref"])

    async def ensure_session_record(
        self,
        agent_id: int,
        project_id: int,
        cwd: str,
        session_mode: str = "project",
        scope_key: str = "",
    ) -> dict[str, Any]:
        """取得会话的完整记录（含 `session_ref` 与 `session_file`）。

        与 `ensure_session` 的差别仅在于返回什么：账本要记会话文件路径，而每次运行
        只要一个 ref。让后者转发而不是各写一份请求，避免两处缓存不一致。
        """
        cache_key = (agent_id, scope_key)
        cached = self._session_records.get(cache_key)
        if cached is not None:
            return cached
        data = await self._request(
            "POST",
            "/internal/v1/sessions",
            {
                "agent_id": agent_id,
                "project_id": project_id,
                "cwd": cwd,
                "session_mode": session_mode,
                "scope_key": scope_key,
            },
        )
        session_ref = str(data.get("session_ref") or "")
        if not session_ref:
            raise PiRuntimeError("运行时未返回 session_ref")
        record = {
            "session_ref": session_ref,
            # 回退为空串而不是 None：账本把它存成 TEXT NOT NULL。
            "session_file": str(data.get("session_file") or ""),
            "cwd": cwd,
        }
        self._session_records[cache_key] = record
        self._session_refs[cache_key] = session_ref
        return record

    async def start_run(
        self,
        *,
        run_id: str,
        session_ref: str,
        prompt: str,
        system_prompt: str,
        lease_epoch: int,
        backend_base_url: str,
        fake_script: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """提交一次运行；重复提交同一 run_id 由运行时幂等处理。"""
        payload: dict[str, Any] = {
            "run_id": run_id,
            "session_ref": session_ref,
            "prompt": prompt,
            "system_prompt": system_prompt,
            "lease_epoch": lease_epoch,
            "backend_base_url": backend_base_url,
        }
        if fake_script is not None:
            payload["fake_script"] = fake_script
        return await self._request("POST", "/internal/v1/runs", payload)

    async def wait_run(self, run_id: str, *, timeout_seconds: float = 120.0) -> PiRunResult:
        """等待可结算的状态并取回事件，归档运行交由人工核查。"""
        deadline = asyncio.get_running_loop().time() + timeout_seconds
        while True:
            status_payload = await self._request("GET", f"/internal/v1/runs/{run_id}")
            status = str(status_payload.get("status"))
            # 归档只证明旧事件还在，不能确认原运行终态或外部副作用，必须独立转入待核查。
            if status == "ARCHIVED":
                status_payload = {
                    "status": "NEEDS_RECONCILIATION",
                    "business_completed": False,
                    "error": (
                        "Pi 运行时已重启，原运行终态不可知，外部操作可能已生效。"
                        "请先人工核查，避免重试造成重复操作。"
                    ),
                }
                break
            # 运行时已确认终态时可直接结算，即使这次状态查询耗尽了轮询预算。
            if status in _TERMINAL_RUN_STATES:
                break
            # 只有仍需等待的状态才走超时中断，由驱动决定如何收尾。
            if asyncio.get_running_loop().time() >= deadline:
                raise PiRuntimeError(f"run {run_id} 在 {timeout_seconds}s 内未结束")
            await asyncio.sleep(self._poll_interval)

        events_payload = await self._request("GET", f"/internal/v1/runs/{run_id}/events?after_seq=0")
        return PiRunResult(
            run_id=run_id,
            status=str(status_payload.get("status")),
            business_completed=bool(status_payload.get("business_completed")),
            events=list(events_payload.get("events") or []),
            error=status_payload.get("error"),
        )

    async def fetch_events(self, run_id: str, *, after_seq: int = 0) -> dict[str, Any]:
        """按游标拉取事件增量。

        单独暴露而不是只在 `wait_run` 里用：事件采集是持续进行的，
        与"运行是否结束"无关（结束前也该把已产生的事件落库）。
        """
        return await self._request(
            "GET", f"/internal/v1/runs/{run_id}/events?after_seq={int(after_seq)}"
        )

    async def ack_events(self, run_id: str, up_to_seq: int) -> dict[str, Any]:
        """确认已落库的事件边界；兼容旧运行时的失败降级由采集器负责。"""
        return await self._request(
            "POST", f"/internal/v1/runs/{run_id}/events/ack", {"up_to_seq": up_to_seq},
        )

    async def fetch_run_status(self, run_id: str) -> dict[str, Any]:
        """读取运行状态与 `event_count`，用于事件完整性对账。"""
        return await self._request("GET", f"/internal/v1/runs/{run_id}")

    async def abort_run(self, run_id: str, reason: str) -> dict[str, Any]:
        """请求中止运行；是否已产生副作用由调用方结合事件判定。"""
        return await self._request("POST", f"/internal/v1/runs/{run_id}/abort", {"reason": reason})

    async def steer_run(self, run_id: str, message: str, idempotency_key: str) -> dict[str, Any]:
        """向运行中注入一条消息（对应产品的"加急"能力）。"""
        return await self._request(
            "POST",
            f"/internal/v1/runs/{run_id}/steer",
            {"message": message, "idempotency_key": idempotency_key},
        )
