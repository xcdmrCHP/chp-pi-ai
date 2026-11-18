"""Pi 驱动对容器能力的态度：明确拒绝，而不是假装支持。

背景：容器执行原本由 TSP 驱动承载（它会切换 gtsp 的执行环境）。Pi-only 后该驱动被删除，
容器能力暂时没有驱动入口。这里锁定的是**用户可见行为**：

- `enter_container` 必须抛业务异常并带固定错误码，前端才能显示可读提示；
- `get_exec_env` 仍然可用且恒为宿主，面板不会因为拿不到状态而崩；
- 不允许"返回成功但实际没进容器"—— 那会让后续命令打在错误的执行环境里。
"""

from __future__ import annotations

import pytest

from constants import DriverType
from exception import TogoException


class _Host:
    """最小 host：只提供驱动构造与拒绝路径需要的字段。"""

    def __init__(self) -> None:
        self.gt_agent = type("GtAgent", (), {"id": 1, "name": "unit-agent"})()
        self.system_prompt = "系统提示"
        self.agent_workdir = "/tmp/pi-unit"
        self._history = type("History", (), {"__iter__": lambda _self: iter([])})()
        self.tool_registry = type("Registry", (), {})()


def _make_driver():
    """构造不启动运行时的 Pi 驱动。"""
    from service.agentService.driver.base import AgentDriverConfig
    from service.agentService.driver.piDriver import PiAgentDriver

    return PiAgentDriver(_Host(), AgentDriverConfig(driver_type=DriverType.PI))  # type: ignore[arg-type]


def test_enter_container_is_rejected_with_error_code() -> None:
    """进入容器必须显式失败：静默成功会把命令打到宿主。"""
    import asyncio

    driver = _make_driver()
    with pytest.raises(TogoException) as exc:
        # enter_container 是 async 接口，必须真正调度才走拒绝分支。
        asyncio.run(driver.enter_container("abc123"))
    assert exc.value.error_code == "driver_not_support_container"


def test_exec_env_is_host() -> None:
    """不支持容器时执行环境恒为宿主，面板据此渲染。"""
    state = _make_driver().get_exec_env()
    assert state.exec_env.value == "host"
    assert state.current_container_id is None


def test_exit_to_host_is_idempotent() -> None:
    """本来就在宿主，「切回宿主」应直接成功而不是报错。"""
    import asyncio

    assert asyncio.run(_make_driver().exit_to_host()) is True
