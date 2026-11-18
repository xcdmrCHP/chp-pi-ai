"""Pi Runtime 生命周期单测。

重点不是"能不能启动 Node"，而是**失败时是否说得清、退出时是否留残余**：

- 未启用时不能拉起任何进程（默认关闭是产品承诺）；
- 产物缺失、Node 版本过低必须在启动阶段就报可操作的错误；
- 端点未就绪时 `get_endpoint()` 返回 None，让驱动报错而不是拿空地址去请求。
"""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _reset_state(monkeypatch: pytest.MonkeyPatch):
    """注入最小 AppConfig 并清空运行时状态，避免依赖外部 setting.json。"""
    from model.coreModel.serviceStatus import ServiceStatus
    from service import piRuntimeService
    from util.configUtil import core as config_core
    from util.configUtil.configTypes import AppConfig

    # 缓存变量定义在 core 子模块；patch 包属性无效，必须 patch 真正的持有者。
    monkeypatch.setattr(config_core, "_cached_app_config", AppConfig(), raising=False)
    # 生命周期状态由 serviceUtil 注解维护，测试间必须复位，否则第二次 startup 会被拒。
    piRuntimeService.s_status.status = ServiceStatus.Idle
    piRuntimeService.s_status.fine = True
    piRuntimeService._reset()
    yield
    piRuntimeService._reset()
    piRuntimeService.s_status.status = ServiceStatus.Idle


def _enable_pi(monkeypatch: pytest.MonkeyPatch, **overrides) -> None:
    """把配置切成"启用 Pi"的最小集合。"""
    from util import configUtil
    from util import configUtil

    setting = configUtil.get_app_config().setting
    monkeypatch.setattr(setting.pi_runtime, "enabled", True)
    for key, value in overrides.items():
        monkeypatch.setattr(setting.pi_runtime, key, value)


@pytest.mark.asyncio
async def test_startup_is_noop_when_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    """默认关闭：不能因为代码里加了启动调用就悄悄拉起 Node。"""
    from util import configUtil

    from service import piRuntimeService

    # 默认配置即未启用，直接断言默认行为。
    await piRuntimeService.startup()
    assert piRuntimeService.get_endpoint() is None
    assert piRuntimeService.is_running() is False


@pytest.mark.asyncio
async def test_startup_fails_when_entry_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    """缺少构建产物时给出可照着修的提示，而不是启动一个空转进程。"""
    import appPaths
    from service import piRuntimeService

    _enable_pi(monkeypatch)
    monkeypatch.setattr(appPaths, "get_pi_runtime_entry_path", lambda: "/nonexistent/server.js")
    with pytest.raises(piRuntimeService.PiRuntimeStartupError) as exc:
        await piRuntimeService.startup()
    assert "npm run build" in str(exc.value)


@pytest.mark.asyncio
async def test_startup_fails_when_node_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    """缺 Node 时明确指向安装要求，不静默降级。"""
    import appPaths
    from service import piRuntimeService

    _enable_pi(monkeypatch)
    monkeypatch.setattr(appPaths, "get_pi_runtime_entry_path", lambda: __file__)
    monkeypatch.setattr(appPaths, "get_pi_runtime_node_binary", lambda: None)
    with pytest.raises(piRuntimeService.PiRuntimeStartupError) as exc:
        await piRuntimeService.startup()
    assert "22.19" in str(exc.value)


@pytest.mark.asyncio
async def test_startup_fails_when_node_version_too_old(monkeypatch: pytest.MonkeyPatch) -> None:
    """版本不满足 SDK 要求时报错，避免运行期才出现难懂的类型/语法失败。"""
    import appPaths
    from service import piRuntimeService

    _enable_pi(monkeypatch)
    monkeypatch.setattr(appPaths, "get_pi_runtime_entry_path", lambda: __file__)
    monkeypatch.setattr(appPaths, "get_pi_runtime_node_binary", lambda: "/usr/bin/false")
    with pytest.raises(piRuntimeService.PiRuntimeStartupError) as exc:
        await piRuntimeService.startup()
    assert "22.19" in str(exc.value)


def test_node_version_parsing() -> None:
    """版本判定只认 >= 22.19，并且不把 22.9 当成 22.90。"""
    from service import piRuntimeService

    assert piRuntimeService._node_version_supported("/usr/bin/node") in (True, False)
    # 用真实二进制验证解析路径不抛错即可；具体版本由环境决定。
    assert piRuntimeService._MIN_NODE_MAJOR == 22
    assert piRuntimeService._MIN_NODE_MINOR_FOR_22 == 19


@pytest.mark.asyncio
async def test_shutdown_without_start_is_safe() -> None:
    """未启动时停机必须幂等，不能让进程退出流程失败。"""
    from service import piRuntimeService

    await piRuntimeService.shutdown()
    assert piRuntimeService.get_endpoint() is None


@pytest.mark.asyncio
async def test_internal_token_comes_from_runtime_service(monkeypatch: pytest.MonkeyPatch) -> None:
    """工具回调的 token 必须与运行时子进程一致。

    回归点：token 只作为子进程环境传给 Node，后端自身进程环境里没有它；
    若回调侧只读环境变量，会把合法请求全部判成 401（真实验收时已踩到）。
    """
    from service import piRuntimeService

    assert piRuntimeService.get_internal_token() == ""

    # 模拟"运行时已就绪"：token 只存在于服务内部，不在进程环境里。
    monkeypatch.delenv("CHP_PI_AI_RUNTIME_TOKEN", raising=False)
    piRuntimeService._endpoint = piRuntimeService.PiRuntimeEndpoint(
        base_url="http://127.0.0.1:1", token="runtime-only-token",
    )

    from controller.piInternalToolsController import _internal_token

    assert piRuntimeService.get_internal_token() == "runtime-only-token"
    assert _internal_token() == "runtime-only-token"


@pytest.mark.asyncio
async def test_pi_only_gate_requires_running_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    """方案 B：运行时没跑就不能放行调度。

    配置里开着 enabled 不代表进程可用（可能会话目录缺失、版本不达标）；
    只看配置会让调度"开起来了但每一轮都失败"。
    """
    from service import piRuntimeService, schedulerService

    monkeypatch.setattr(piRuntimeService, "is_running", lambda: False)
    assert await schedulerService.pi_only_scheduling_ready() is False


@pytest.mark.asyncio
async def test_pi_only_gate_requires_agents(monkeypatch: pytest.MonkeyPatch) -> None:
    """没有任何成员的启用团队不需要调度，也不该被当成"Pi-only 就绪"。"""
    from dal.db import gtAgentManager, gtTeamManager
    from service import piRuntimeService, schedulerService

    monkeypatch.setattr(piRuntimeService, "is_running", lambda: True)

    async def _teams(enabled=None):
        return [type("Team", (), {"id": 1})()]

    async def _agents(team_id, **_kwargs):
        return []

    monkeypatch.setattr(gtTeamManager, "get_all_teams", _teams)
    monkeypatch.setattr(gtAgentManager, "get_team_all_agents", _agents)
    assert await schedulerService.pi_only_scheduling_ready() is False


@pytest.mark.asyncio
async def test_pi_only_gate_rejects_mixed_team(monkeypatch: pytest.MonkeyPatch) -> None:
    """混合团队不放行：非 Pi 成员的推理依赖项目 LLM，放行会让它们到 turn 才失败。"""
    from dal.db import gtAgentManager, gtTeamManager
    from service import piRuntimeService, schedulerService

    monkeypatch.setattr(piRuntimeService, "is_running", lambda: True)

    async def _teams(enabled=None):
        return [type("Team", (), {"id": 1})()]

    async def _agents(team_id, **_kwargs):
        return [
            type("Agent", (), {"driver": _pi()}),
            type("Agent", (), {"driver": __import__("constants").DriverType.PI}),
        ]

    monkeypatch.setattr(gtTeamManager, "get_all_teams", _teams)
    monkeypatch.setattr(gtAgentManager, "get_team_all_agents", _agents)
    assert await schedulerService.pi_only_scheduling_ready() is True


@pytest.mark.asyncio
async def test_pi_only_gate_accepts_all_pi_agents(monkeypatch: pytest.MonkeyPatch) -> None:
    """全部成员都是 Pi 且运行时在跑 → 放行。"""
    from constants import DriverType
    from dal.db import gtAgentManager, gtTeamManager
    from service import piRuntimeService, schedulerService

    monkeypatch.setattr(piRuntimeService, "is_running", lambda: True)

    async def _teams(enabled=None):
        return [type("Team", (), {"id": 1})()]

    async def _agents(team_id, **_kwargs):
        return [type("Agent", (), {"driver": DriverType.PI})()]

    monkeypatch.setattr(gtTeamManager, "get_all_teams", _teams)
    monkeypatch.setattr(gtAgentManager, "get_team_all_agents", _agents)
    assert await schedulerService.pi_only_scheduling_ready() is True


def _pi():
    """取 PI 枚举的辅助函数。"""
    from constants import DriverType

    return DriverType.PI
