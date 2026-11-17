"""SPIKE-1/2/3 端到端验证：Python driver ↔ Pi Runtime ↔ 工具回调。

这是一个**验证性脚本**，不是正式测试套件的一部分：它需要 Node 运行时与
`pi-runtime/dist` 已构建，因此在 CI 默认套件里会被跳过（见文件末尾的 skip 条件）。

它回答三个问题：

- SPIKE-1：Pi Driver 能否落在现有 `AgentDriver` 抽象内（不改基类、不改枚举）；
- SPIKE-2：Node sidecar 能否按"父进程关 stdin → 自行退出"的语义收尾；
- SPIKE-3：一轮 run 的业务完成是否必须由 `finish_action` 确认，而非仅凭模型停下。
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import socket
import subprocess
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
RUNTIME_DIR = REPO_ROOT / "pi-runtime"
DIST_ENTRY = RUNTIME_DIR / "dist" / "server.js"
INTERNAL_TOKEN = "spike-internal-token"


def _node_available() -> bool:
    """Node 与编译产物都存在才跑该验证。"""
    return shutil.which("node") is not None and DIST_ENTRY.is_file()


pytestmark = pytest.mark.skipif(
    not _node_available(),
    reason="需要 node 与 pi-runtime/dist（先执行 cd pi-runtime && npm install && npm run build）",
)


def _free_port() -> int:
    """向内核要一个空闲端口，避免并行跑测试时端口冲突。"""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class _FakeHost:
    """最小 AgentDriverHost 实现：只提供 driver 真正读取的字段。

    用它而不是真实 Agent，是为了把验证集中在"抽象是否够用"上；
    真实装配需要的 room/history 语义属于 PR-004。
    """

    def __init__(self, user_prompt: str) -> None:
        self.gt_agent = type("GtAgent", (), {"id": 1, "name": "spike-agent"})()
        self.system_prompt = "你是验证用的 Agent。"
        self.agent_workdir = str(REPO_ROOT)
        self._history = type("History", (), {"messages": [type("Msg", (), {"role": "user", "content": user_prompt})()]})()
        self.tool_registry = type("Registry", (), {})()


def _start_runtime(port: int) -> subprocess.Popen[bytes]:
    """拉起 Node 运行时；stdin 由测试持有，用于验证 EOF 退出语义。"""
    env = {
        **os.environ,
        "CHP_PI_AI_RUNTIME_PORT": str(port),
        "CHP_PI_AI_RUNTIME_TOKEN": INTERNAL_TOKEN,
        "CHP_PI_AI_RUNTIME_MODEL_MODE": "fake",
    }
    return subprocess.Popen(  # noqa: S603 - 参数固定，无 shell
        ["node", str(DIST_ENTRY)],
        cwd=str(RUNTIME_DIR),
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


async def _start_internal_api(port: int, recorded: list[dict[str, Any]]) -> Any:
    """起一个只挂内部工具接口的最小 tornado app。

    内部 token 用 mock 注入而不是改进程环境变量：环境变量会被同进程其他用例继承，
    一旦有用例依赖它就会变成难查的跨用例污染。
    """
    import tornado.web
    from unittest.mock import patch

    # 不要在这里改 sys.path：tests/conftest.py 已经把 src 加入，重复插入会让同一模块
    # 出现两个实例，全局单例（ormService / configUtil）随之分裂。
    from controller.piInternalToolsController import (
        PiInternalToolsHandler,
        register_run,
        register_tool_handler,
    )

    async def send_chat_msg(run_id: str, args: dict[str, Any]) -> tuple[bool, str]:
        recorded.append({"run_id": run_id, "tool": "send_chat_msg", "args": args})
        return False, "消息已发送"

    async def finish_action(run_id: str, args: dict[str, Any]) -> tuple[bool, str]:
        recorded.append({"run_id": run_id, "tool": "finish_action", "args": args})
        return True, "本轮已结束"

    register_tool_handler("send_chat_msg", send_chat_msg)
    register_tool_handler("finish_action", finish_action)

    token_patcher = patch(
        "controller.piInternalToolsController._internal_token",
        return_value=INTERNAL_TOKEN,
    )
    token_patcher.start()

    app = tornado.web.Application([(r"/internal/v1/tools/execute", PiInternalToolsHandler)])
    server = app.listen(port, address="127.0.0.1")
    # 把 patcher 一起返回，由调用方在 finally 里停止，避免 patch 泄漏到后续用例。
    return server, register_run, token_patcher


async def _wait_ready(proc: subprocess.Popen[bytes], timeout: float = 20.0) -> None:
    """等 Node 打印 READY 行；超时直接失败，避免测试挂死。"""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        line = await asyncio.to_thread(proc.stdout.readline)  # type: ignore[union-attr]
        if b"[PI-RUNTIME] READY" in line:
            return
        if proc.poll() is not None:
            raise AssertionError(f"运行时提前退出: code={proc.returncode}")
    raise AssertionError("运行时未在超时内就绪")


@pytest.mark.asyncio
async def test_pi_driver_end_to_end(tmp_path: Path) -> None:
    """完整链路：driver 发起 run → Pi 调工具回调 Python → 业务完成信号确认。"""
    runtime_port = _free_port()
    api_port = _free_port()
    recorded: list[dict[str, Any]] = []

    runtime = _start_runtime(runtime_port)
    server, register_run, token_patcher = await _start_internal_api(api_port, recorded)
    try:
        await _wait_ready(runtime)

        from service.agentService.driver.base import AgentDriverConfig
        from service.agentService.driver.piDriver import PiAgentDriver

        host = _FakeHost("请向团队报告并在完成后结束本轮")
        driver = PiAgentDriver(
            host,  # type: ignore[arg-type]
            AgentDriverConfig(
                driver_type="native",  # 原型阶段不改 DriverType 枚举，仅用 options 指定运行时
                options={
                    "runtime_url": f"http://127.0.0.1:{runtime_port}",
                    "runtime_token": INTERNAL_TOKEN,
                    "backend_base_url": f"http://127.0.0.1:{api_port}",
                    "project_id": 1,
                },
            ),
        )

        # host_managed_turn_loop 必须为 False：Pi 拥有循环，宿主管线不能再驱动一遍。
        assert driver.host_managed_turn_loop is False

        await driver.startup()
        job = type("Job", (), {"id": 42, "task_data": {}})()

        # 预置运行上下文与剧本：脚本里让 Pi 先发言再结束。
        register_run("job-42-0", 1)

        original_start = driver._client.start_run  # type: ignore[union-attr]

        async def start_with_script(**kwargs: Any) -> dict[str, Any]:
            # 注入 fake 剧本，模拟"模型决定先发消息再结束本轮"
            kwargs["fake_script"] = {
                "text": "已报告",
                "tools": [
                    {"name": "send_chat_msg", "args": {"msg": "脚手架就绪"}},
                    {"name": "finish_action", "args": {"reason": "完成"}},
                ],
            }
            return await original_start(**kwargs)

        driver._client.start_run = start_with_script  # type: ignore[union-attr]

        await driver.run_task_turn(job, 0)  # type: ignore[arg-type]

        result = driver.last_run_result
        assert result is not None
        assert result.succeeded, f"运行未成功: status={result.status} error={result.error}"

        # 两条工具调用都被转发到 Python 并执行
        tools = [item["tool"] for item in recorded]
        assert tools == ["send_chat_msg", "finish_action"], tools
        await driver.shutdown()
    finally:
        server.stop()
        token_patcher.stop()
        # SPIKE-2：关闭 stdin 后运行时必须自行退出，不能留孤儿进程。
        if runtime.stdin is not None:
            runtime.stdin.close()
        try:
            code = await asyncio.to_thread(runtime.wait, 10)
        except subprocess.TimeoutExpired:  # pragma: no cover - 失败路径
            runtime.kill()
            raise AssertionError("运行时未在 stdin EOF 后退出") from None
        assert code == 0, f"运行时退出码异常: {code}"


@pytest.mark.asyncio
async def test_duplicate_finish_action_is_idempotent(tmp_path: Path) -> None:
    """同一 tool_call_id 重放只执行一次副作用。"""
    api_port = _free_port()
    recorded: list[dict[str, Any]] = []
    server, register_run, token_patcher = await _start_internal_api(api_port, recorded)
    try:
        import aiohttp

        register_run("run-dup", 1)
        url = f"http://127.0.0.1:{api_port}/internal/v1/tools/execute"
        payload = {
            "run_id": "run-dup",
            "lease_epoch": 1,
            "tool_call_id": "call-1",
            "tool_name": "send_chat_msg",
            "args": {"msg": "hi"},
        }
        headers = {"x-internal-token": INTERNAL_TOKEN}
        async with aiohttp.ClientSession() as session:
            async with session.post(url, json=payload, headers=headers) as first:
                first_payload = await first.json()
            async with session.post(url, json=payload, headers=headers) as second:
                second_payload = await second.json()

        assert first_payload["status"] == "ok"
        assert second_payload["status"] == "duplicate"
        assert len(recorded) == 1, "重复调用不应再次执行副作用"

        # 租约代次不匹配必须拒绝
        async with aiohttp.ClientSession() as session:
            async with session.post(url, json={**payload, "tool_call_id": "call-2", "lease_epoch": 2}, headers=headers) as resp:
                rejected = await resp.json()
        assert rejected["status"] == "rejected"
    finally:
        server.stop()
        token_patcher.stop()
