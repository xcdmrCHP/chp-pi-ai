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


@pytest.fixture(autouse=True)
def _stub_tool_ledger(monkeypatch: pytest.MonkeyPatch):
    """把工具回执账本降级成"总是首次认领"。

    本文件验证的是驱动与运行时的协议，不启动数据库；而账本不可用时**有副作用的工具
    会被失败闭合拒绝**（刻意的安全行为）。不替换的话，这里会因为"没有数据库"
    而拒绝执行工具，测不到协议本身。账本行为由 `tests/integration/test_tool_invocation_ledger`
    覆盖。
    """
    from service import piToolBridgeService

    class _Recorder:
        id = 1

    async def fake_claim(**kwargs):
        return _Recorder(), piToolBridgeService.gtToolInvocationManager.CLAIM_STARTED, "digest"

    async def fake_finish(invocation_id, *, status, result=None):
        return None

    monkeypatch.setattr(piToolBridgeService.gtToolInvocationManager, "claim", fake_claim)
    monkeypatch.setattr(piToolBridgeService.gtToolInvocationManager, "finish", fake_finish)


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
        # 贴近真实 AgentHistoryStore：可迭代的 history item + close_active_turn。
        # 后者是 Pi 驱动结算后必须调用的（否则调度侧会一直认为"上一轮没结束"）。
        message = type("Msg", (), {"content": user_prompt})()
        item = type("Item", (), {"role": "user", "message": message})()
        closed: list[str] = []

        async def _close(note: str) -> None:
            closed.append(note)

        self.closed_turns = closed
        self._history = type("History", (), {
            "__iter__": lambda _self: iter([item]),
            "close_active_turn": staticmethod(_close),
        })()
        self.tool_registry = type("Registry", (), {})()


def _start_runtime(port: int, data_dir: Path) -> subprocess.Popen[bytes]:
    """拉起 Node 运行时；stdin 由测试持有，用于验证 EOF 退出语义。

    `data_dir` 必须给：运行时会拒绝在无数据目录的情况下启动，
    以免把会话索引与凭据写进工作区（真实踩到过）。
    """
    env = {
        **os.environ,
        "CHP_PI_AI_RUNTIME_PORT": str(port),
        "CHP_PI_AI_RUNTIME_TOKEN": INTERNAL_TOKEN,
        "CHP_PI_AI_RUNTIME_MODEL_MODE": "fake",
        "CHP_PI_AI_RUNTIME_DATA_DIR": str(data_dir),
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
        PiInternalToolSchemaHandler,
        PiInternalToolsHandler,
    )
    from service import piToolBridgeService, funcToolService

    async def fake_run_tool_call(function_args: str, context=None):
        """替代真实工具执行，只在测试里记录调用并返回业务结论。"""
        payload = json.loads(function_args or "{}")
        tool_name = getattr(context, "tool_name", "")
        recorded.append({"tool": tool_name, "args": payload})
        if tool_name == "finish_action":
            return {"success": True, "message": "本轮已结束"}
        return {"success": True, "message": "消息已发送"}

    func_tool_patcher = patch.object(funcToolService, "run_tool_call", fake_run_tool_call)
    func_tool_patcher.start()

    async def fake_describe_tools(run_id: str):
        """固定工具清单：真实实现要查 DB 取 Agent 授权，本验证只关心协议与链路。"""
        run_ctx = piToolBridgeService._runs.get(run_id)
        if run_ctx is None:
            return {"status": "rejected", "message": "未知运行", "tools": []}
        return {
            "status": "ok",
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": "send_chat_msg",
                        "description": "在当前聊天室发送一条消息",
                        "parameters": {
                            "type": "object",
                            "properties": {"room_name": {"type": "string"}, "msg": {"type": "string"}},
                            "required": ["room_name", "msg"],
                        },
                    },
                },
                {
                    "type": "function",
                    "function": {
                        "name": "finish_action",
                        "description": "结束本轮行动",
                        "parameters": {"type": "object", "properties": {}},
                    },
                    "marks_turn_finish": True,
                },
            ],
        }

    describe_patcher = patch.object(piToolBridgeService, "describe_tools", fake_describe_tools)
    describe_patcher.start()

    token_patcher = patch(
        "controller.piInternalToolsController._internal_token",
        return_value=INTERNAL_TOKEN,
    )
    token_patcher.start()

    app = tornado.web.Application([
        (r"/internal/v1/tools/execute", PiInternalToolsHandler),
        (r"/internal/v1/tools/schema", PiInternalToolSchemaHandler),
    ])
    server = app.listen(port, address="127.0.0.1")

    # 工具执行前会实时校验租约所有权（读库）。本 SPIKE 验证的是协议与幂等链路，
    # 不启动数据库，因此把所有权判定替换成"仍持有"；真实校验由
    # tests/integration/test_run_ledger 与 test_tool_invocation_ledger 覆盖。
    async def fake_owns(agent_id: int, run_id: str, lease_epoch: int) -> bool:
        return True

    owns_patcher = patch.object(piToolBridgeService.gtAgentRunLeaseManager, "owns", fake_owns)
    owns_patcher.start()

    # 把 patcher 一起返回，由调用方在 finally 里停止，避免 patch 泄漏到后续用例。
    return server, piToolBridgeService, (token_patcher, func_tool_patcher, describe_patcher, owns_patcher)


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

    runtime = _start_runtime(runtime_port, tmp_path / "pi-data")
    server, bridge, patchers = await _start_internal_api(api_port, recorded)
    try:
        await _wait_ready(runtime)

        from unittest.mock import AsyncMock, patch

        from constants import DriverType
        from service.agentService.driver import piDriver as pi_driver_module
        from service.agentService.driver.base import AgentDriverConfig
        from service.agentService.driver.piDriver import PiAgentDriver

        # 活动记录需要真实 GtAgent（team_id 等），本验证只关心驱动行为，替换为可断言的替身。
        add_activity = AsyncMock()
        activity_patcher = patch.object(pi_driver_module.agentActivityService, "add_activity", add_activity)
        activity_patcher.start()

        # 运行账本要真实数据库；本 SPIKE 验证协议链路，不启动库。
        # 账本不可用时驱动现在会拒绝执行（失败闭合），这里替换成"认领成功"，
        # 账本自身的语义由 tests/integration/test_run_ledger 覆盖。
        from service import taskRunService

        class _SpikeClaim:
            run_id = "job-42-a1"
            task_run_id = 1
            lease_epoch = 1

        async def fake_claim(*args: Any, **kwargs: Any):
            return taskRunService.ClaimOutcome(claim=_SpikeClaim(), reason=taskRunService.CLAIMED)

        async def fake_finish(*args: Any, **kwargs: Any) -> None:
            return None

        async def fake_mark_running(*args: Any, **kwargs: Any) -> None:
            return None

        claim_patcher = patch.object(taskRunService, "claim", fake_claim)
        finish_patcher = patch.object(taskRunService, "finish", fake_finish)
        mark_running_patcher = patch.object(taskRunService, "mark_running", fake_mark_running)
        claim_patcher.start()
        finish_patcher.start()
        mark_running_patcher.start()

        host = _FakeHost("请向团队报告并在完成后结束本轮")
        driver = PiAgentDriver(
            host,  # type: ignore[arg-type]
            AgentDriverConfig(
                driver_type=DriverType.PI,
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
        # steer 注入尚未接线，能力位如实为 False（加急会降级为普通消息）。
        assert driver.supports_steer is False

        await driver.startup()
        job = type("Job", (), {"id": 42, "task_data": {}, "job_type": "ROOM_MESSAGE"})()

        original_start = driver._client.start_run  # type: ignore[union-attr]

        async def start_with_script(**kwargs: Any) -> dict[str, Any]:
            # 注入 fake 剧本，模拟"模型决定先发消息再结束本轮"
            kwargs["fake_script"] = {
                "text": "已报告",
                "tools": [
                    {"name": "send_chat_msg", "args": {"room_name": "研发部", "msg": "脚手架就绪"}},
                    {"name": "finish_action", "args": {}},
                ],
            }
            return await original_start(**kwargs)

        driver._client.start_run = start_with_script  # type: ignore[union-attr]

        await driver.run_task_turn(job, 0)  # type: ignore[arg-type]

        result = driver.last_run_result
        assert result is not None
        assert result.succeeded, f"运行未成功: status={result.status} error={result.error}"
        # run_id 由 job 与 attempt 决定，重放时才能命中运行时的 duplicate 分支。
        assert result.run_id == "job-42-a1", result.run_id
        # 结算必须落一条活动记录，状态取自 run 结果。
        assert add_activity.await_count == 1

        # 两条工具调用都被转发到 Python 并执行
        tools = [item["tool"] for item in recorded]
        assert tools == ["send_chat_msg", "finish_action"], tools
        await driver.shutdown()
        activity_patcher.stop()
        claim_patcher.stop()
        finish_patcher.stop()
        mark_running_patcher.stop()
    finally:
        server.stop()
        for patcher in patchers:
            patcher.stop()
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
    server, bridge, patchers = await _start_internal_api(api_port, recorded)
    try:
        import aiohttp

        bridge.register_run(
            "run-dup", agent_id=1, team_id=1, lease_epoch=1, room_id=None, job_id=1
        )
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
        for patcher in patchers:
            patcher.stop()
        bridge.reset()
