import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../src"))
sys.path.insert(0, os.path.dirname(__file__))

# Ensure coverage output directory exists for pytest-cov (.coveragerc data_file/xml output).
os.makedirs(os.path.join(os.path.dirname(__file__), "../test_data/coverage"), exist_ok=True)

import pytest  # noqa: E402  (需在 sys.path 调整之后才能导入项目模块)


@pytest.fixture(autouse=True, scope="session")
def _use_host_loop_driver_for_tests():
    """把驱动工厂替换成测试专用的 host-loop 驱动。

    生产只剩 Pi 驱动，它的循环在 Node 里；直接用它会让每个集成用例都需要
    一个跑起来的 Node 运行时。而房间轮次、工具编排、压缩这些业务逻辑仍在
    `AgentTurnRunner` 的 host 循环里，需要靠 `patch_infer` 精确控制剧本。

    所以测试期把 factory 指向替身：业务逻辑覆盖不变，且不引入外部进程。
    Pi 驱动自身的行为由 `tests/integration/test_pi_runtime_spike/` 覆盖。
    """
    from unittest.mock import patch

    from service.agentService.driver import factory as factory_module
    from tests.support.host_loop_driver import HostLoopTestDriver

    def _build(host, driver_config):  # noqa: ANN001 - 与生产签名保持一致
        return HostLoopTestDriver(host, driver_config)

    with patch.object(factory_module, "build_agent_driver", _build), \
         patch("service.agentService.agentTurnRunner.build_agent_driver", _build):
        yield
