from __future__ import annotations

from typing import Any, Mapping

from constants import DriverType
from .base import AgentDriverConfig
from .piDriver import PiAgentDriver


def normalize_driver_config(role_template_cfg: Mapping[str, Any] | Any) -> AgentDriverConfig:
    """归一化驱动配置。

    Pi-only 后没有"默认驱动"可回退：`driver` 缺省或无法解析时一律给出 PI，
    而把"传了不认识的驱动名"交给 `build_agent_driver` 明确报错 ——
    静默回退会让配置错误看起来像正常运行。
    """
    if hasattr(role_template_cfg, "model_dump"):
        role_template_cfg = role_template_cfg.model_dump()

    driver_cfg = role_template_cfg.get("driver")
    driver_type = DriverType.value_of(driver_cfg) if driver_cfg else DriverType.PI
    return AgentDriverConfig(driver_type=driver_type or DriverType.PI, options={})


def build_agent_driver(host: Any, driver_config: AgentDriverConfig) -> PiAgentDriver:
    """创建 Agent 驱动。

    Pi-only：只认 PI。传入历史驱动名（native / claude_sdk / tsp）时直接抛错 ——
    那些实现已经删除，静默换成 PI 会让"配置没迁移成功"表现为"能跑但行为不对"。
    存量数据由迁移脚本 0022 统一成 PI。
    """
    driver_type = driver_config.driver_type
    if isinstance(driver_type, str):
        resolved = DriverType.value_of(driver_type)
        if resolved is None:
            raise ValueError(
                f"不支持的 agent driver 类型: {driver_type!r}（本版本只支持 pi）"
            )
        driver_type = resolved
        driver_config.driver_type = driver_type

    if driver_type != DriverType.PI:
        raise ValueError(
            f"agent driver {driver_type.value!r} 已被移除，本版本只支持 pi；"
            "请运行数据库迁移 0022 或把该 Agent 的 driver 改为 pi"
        )
    return PiAgentDriver(host, driver_config)
