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
    """Pi Runtime 调用失败。"""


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
        # 会话引用按 agent 缓存：Pi 侧上下文由 Session 承载，重复建会话会丢上下文。
        self._session_refs: dict[int, str] = {}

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
                raise PiRuntimeError(f"{method} {path} 失败: HTTP {response.status} {text[:300]}")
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

    async def ensure_session(self, agent_id: int, project_id: int, cwd: str, session_mode: str = "task") -> str:
        """取得（或首次创建）该 Agent 的会话引用。"""
        cached = self._session_refs.get(agent_id)
        if cached:
            return cached
        data = await self._request(
            "POST",
            "/internal/v1/sessions",
            {"agent_id": agent_id, "project_id": project_id, "cwd": cwd, "session_mode": session_mode},
        )
        session_ref = str(data.get("session_ref") or "")
        if not session_ref:
            raise PiRuntimeError("运行时未返回 session_ref")
        self._session_refs[agent_id] = session_ref
        return session_ref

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
        """轮询直到 run 进入终态，并取回全部事件。"""
        deadline = asyncio.get_running_loop().time() + timeout_seconds
        status_payload: dict[str, Any] = {}
        while True:
            status_payload = await self._request("GET", f"/internal/v1/runs/{run_id}")
            if str(status_payload.get("status")) in _TERMINAL_RUN_STATES:
                break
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
