"""测试驱动注入的单一来源。

生产环境只剩 Pi 驱动，它的循环在 Node 运行时里（`host_managed_turn_loop=False`）。
而房间轮次、工具编排、上下文压缩这些业务逻辑仍写在 `AgentTurnRunner` 的宿主循环中，
测试需要靠 `patch_infer` 注入剧本才能精确控制，所以必须把驱动工厂指向
`HostLoopTestDriver`。

这份逻辑有两个使用方，必须共用同一份实现，否则两边会悄悄漂移：

1. `tests/conftest.py`：pytest 进程内 patch，覆盖直接调用业务的用例；
2. `tests/support/backend_bootstrap/sitecustomize.py`：后端子进程启动期注入，
   覆盖 `tests/api` 这类「业务跑在另一个解释器里」的用例。

之前只有第 1 个，于是后端子进程拿不到替身，`PiAgentDriver.startup()` 因缺少运行时
端点直接抛 `TogoException`，`tests/api` 全部无法就绪。
"""

from __future__ import annotations

import contextlib
from typing import Any, Iterator

# 工厂函数的被替换目标：这两处是仓库里全部调用点（`agentTurnRunner` 构造驱动、
# `driver/__init__` 的再导出）；漏掉任意一处都会让部分代码仍旧走真实 Pi 驱动。
_INJECTION_TARGETS = (
    "service.agentService.driver.factory.build_agent_driver",
    "service.agentService.agentTurnRunner.build_agent_driver",
)


def build_host_loop_driver(host: Any, driver_config: Any) -> Any:
    """构造测试专用驱动。

    延迟导入 `HostLoopTestDriver`：本模块会被解释器启动期的 `sitecustomize`
    调用，此时导入链越短越稳（它依赖 database 模型与工具服务）。
    """
    from tests.support.host_loop_driver import HostLoopTestDriver

    return HostLoopTestDriver(host, driver_config)


@contextlib.contextmanager
def host_loop_driver_patch() -> Iterator[None]:
    """进程内临时注入，作用域结束即还原。

    仅供 `tests/conftest.py` 使用。必须是上下文管理器而不是直接赋值：
    pytest 进程里还会导入真实驱动做类型检查与单元测试，永久替换会污染它们。
    """
    from unittest.mock import patch

    with contextlib.ExitStack() as stack:
        for target in _INJECTION_TARGETS:
            stack.enter_context(patch(target, build_host_loop_driver))
        yield


def install_host_loop_driver() -> None:
    """进程启动期永久注入，供后端子进程使用。

    子进程本身就是一次性的测试沙箱，没有「还原」的需求，因此直接赋值比
    patch 简单；同时不做静默降级——注入失败要让后端启动立刻报错，
    否则测试会退回「Pi 驱动缺少运行时」这个更难排查的报错。
    """
    import importlib

    for target in _INJECTION_TARGETS:
        module_path, _, attr_name = target.rpartition(".")
        module = importlib.import_module(module_path)
        setattr(module, attr_name, build_host_loop_driver)
