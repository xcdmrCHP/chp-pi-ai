"""工厂行为：Pi-only 后的归一化与拒绝路径。

这两个方向都要锁住：

- 配置缺省 / 给枚举实例 → 归一成 PI（不含糊地回退）；
- 传历史驱动名（native / claude_sdk / tsp）→ 明确报错。静默替换成 PI 会让
  "数据库没迁移成功"表现为"能跑但行为不对"，比直接失败难查得多。
"""

import os
import sys

import pytest

from constants import DriverType
from service.agentService.driver import normalize_driver_config
from service.agentService.driver.factory import build_agent_driver

if os.name == "posix" and sys.platform == "darwin":
    os.environ.setdefault("OBJC_DISABLE_INITIALIZE_FORK_SAFETY", "YES")


class _Host:
    """Pi 驱动构造时会读取 system_prompt 拼工具行动约定，其余字段用不到。

    不用 MagicMock：真对象能让"驱动读了哪些字段"这件事在字段缺失时立刻暴露。
    """

    system_prompt = ""


def test_defaults_to_pi_when_driver_missing() -> None:
    """没配 driver 时给 PI：Pi-only 之后不存在"默认旧驱动"。"""
    cfg = normalize_driver_config({"name": "alice", "model": "test"})
    assert cfg.driver_type == DriverType.PI
    assert cfg.options == {}


def test_accepts_pi_as_string_and_enum() -> None:
    """字符串与枚举两种写法都要能归一。"""
    assert normalize_driver_config({"driver": "pi"}).driver_type == DriverType.PI
    assert normalize_driver_config({"driver": DriverType.PI}).driver_type == DriverType.PI


@pytest.mark.parametrize("legacy", ["native", "claude_sdk", "tsp"])
def test_build_rejects_removed_drivers(legacy: str) -> None:
    """历史驱动名必须报错，不能静默换成 PI。"""
    cfg = normalize_driver_config({"driver": legacy})
    # normalize 只做解析；旧值解析不出成员 → 归一为 PI，由 build 侧再判定。
    # 这里直接构造一个指向旧值的配置，模拟数据库中尚未迁移的行。
    from service.agentService.driver.base import AgentDriverConfig

    stale = AgentDriverConfig(driver_type=cfg.driver_type)
    # 旧值在当前枚举里已不存在，能表达"未迁移"的唯一方式是字符串
    stale.driver_type = legacy  # type: ignore[assignment]
    with pytest.raises(ValueError) as exc:
        build_agent_driver(_Host(), stale)
    assert "只支持 pi" in str(exc.value) or "不支持" in str(exc.value)


def test_build_returns_pi_driver() -> None:
    """合法配置返回 Pi 驱动实例。"""
    from service.agentService.driver.base import AgentDriverConfig
    from service.agentService.driver.piDriver import PiAgentDriver

    driver = build_agent_driver(_Host(), AgentDriverConfig(driver_type=DriverType.PI))
    assert isinstance(driver, PiAgentDriver)
