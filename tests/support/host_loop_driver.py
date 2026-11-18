"""测试专用的 host-loop 驱动。

存在的理由：生产只剩 Pi 驱动，它的循环在 Node 里（`host_managed_turn_loop=False`）。
而房间轮次、工具编排、上下文压缩、协作任务这些**业务逻辑**仍然写在
`AgentTurnRunner` 的 host 循环里，要靠 `patch_infer` 注入剧本才能精确控制。

所以测试需要一个"走 host 循环"的替身：它不做任何推理，只把控制权交回
`AgentTurnRunner._run_turn_loop`。这样：

- 业务逻辑（谁该发言、消息同步、压缩触发、任务流转）保持完整覆盖；
- 不需要启动 Node 运行时，测试仍然是进程内、快速的；
- Pi 驱动自己的行为由 `tests/integration/test_pi_runtime_spike/` 与真实模型验收覆盖。

**这不是把旧驱动带回来**：它没有推理实现、没有工具桥、没有生产入口，
只存在于测试进程内，由 `conftest` 注入到 factory。
"""

from __future__ import annotations

from typing import Any

from model.dbModel.gtScheduleJob import GtScheduleJob

from service import funcToolService
from service.agentService import toolRegistry
from service.agentService.driver.base import AgentDriver, AgentDriverConfig, AgentTurnSetup

# 与旧 native 驱动一致的重试策略：模型"只说话不行动"时注入提示再试。
# 没有这段，剧本里的 tool_calls 一旦没被执行就会被判成 NO_ACTION 而直接失败。
_RUN_CHAT_TURN_HINT = (
    "你必须通过调用工具来行动。如果你不需要发言，或者已经完成了所有行动，"
    "请务必调用 finish_action 结束行动（即跳过）。"
)
_RUN_CHAT_TURN_MAX_RETRIES = 3


class HostLoopTestDriver(AgentDriver):
    """把一轮执行委托给宿主 turn 循环的驱动。"""

    def __init__(self, host: Any, config: AgentDriverConfig | None = None) -> None:
        super().__init__(host, config or AgentDriverConfig())
        self._started = False

    @property
    def host_managed_turn_loop(self) -> bool:
        """声明由宿主驱动循环：这样 `AgentTurnRunner` 才会跑 `_run_turn_loop`。"""
        return True

    @property
    def supports_steer(self) -> bool:
        """宿主管循环，运行中插话天然可用（与 Pi 的 False 形成对照）。"""
        return True

    @property
    def turn_setup(self) -> AgentTurnSetup:
        """与旧 native 驱动一致：失败行动注入提示并重试，避免"只说话"直接失败。"""
        return AgentTurnSetup(
            max_retries=_RUN_CHAT_TURN_MAX_RETRIES,
            hint_prompt=_RUN_CHAT_TURN_HINT,
        )

    async def startup(self) -> None:
        """注册工具到宿主注册表。

        这段装配是宿主循环的前提：注册表为空时，剧本里的 tool_calls 无法执行，
        整轮会被判成 NO_ACTION。装配逻辑必须与生产驱动保持一致
        （工具全集 + Agent 的 allow_tools 授权推导）。
        """
        await super().startup()
        self.host.tool_registry.clear()
        for tool in funcToolService.get_tools():
            function_name = tool.function.name
            self.host.tool_registry.register(
                tool,
                funcToolService.run_tool_call,
                marks_turn_finish=function_name == "finish_action",
                self_interrupt=function_name == "reload_team",
            )
        effective_specs = toolRegistry.build_runtime_allow_specs(
            self.config.options.get("tool_allow_specs"),
            is_root_leader=bool(self.config.options.get("is_root_leader")),
        )
        self.host.tool_registry.apply_tool_allow_specs(effective_specs)

    async def run_task_turn(self, job: GtScheduleJob, synced_count: int) -> None:
        """什么都不做。

        宿主循环由 `AgentTurnRunner.run_task_turn` 在 `host_managed_turn_loop=True`
        分支里直接推进，驱动不参与。
        """
        return None
