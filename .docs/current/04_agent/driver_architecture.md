# Agent Driver 可插拔设计

> 状态：current（当前实现事实；与代码不一致时以代码为准）

## 目标

把不同 agent 的"执行方式"从核心逻辑中抽离出来，做成可插拔 `driver`，支持：

- 当前的 `native` driver
- 当前的 `claude_sdk` driver
- 后续的 `gemini_cli` / `codex_cli` / 其他外部 agent driver

同时尽量保持以下稳定：

- `schedulerService` 不感知具体 driver
- `roomService` / `messageBus` 不感知具体 driver
- Agent 历史、持久化、状态发布逻辑仍然统一

## 核心思路

这里真正变化的不是 Agent 的"身份"，而是 Agent 的"执行策略"。

- `alice`、`bob`、`researcher` 这些差异主要体现在 prompt、model、历史和房间上下文
- `native`、`claude_sdk`、`gemini_cli` 的差异主要体现在如何执行一轮、如何接入外部系统、如何映射动作

因此更合适的建模方式是：

- `Agent` 负责对外 facade
- `AgentDriver` 负责可替换执行策略
- `AgentTurnRunner` 负责 turn 级逻辑与 driver 宿主能力

## 组件关系

```
Agent (facade)
 └── job_consumer: JobConsumer (任务管道)
      ├── 拥有: status, 消费协程
      └── _turn_runner: AgentTurnRunner (内部创建，实现 AgentDriverHost)
           ├── gt_agent, system_prompt, agent_workdir
           ├── _history: AgentHistoryStore    (自建)
           ├── tool_registry: AgentToolRegistry  (自建)
           ├── driver: AgentDriver            (自建，host=self)
           └── _execute_tool()                (Driver 回调)
```

## 运行流程

从调度角度看，链路是：

1. `schedulerService` 收到 `ROOM_AGENT_TURN`
2. scheduler 找到对应 `Agent`
3. scheduler 创建数据库任务并调用 `agent.start_consumer_task()`
4. `JobConsumer.consume()` 认领并执行任务
5. Consumer 调用 `turn_runner.run_task_turn(task)`
6. TurnRunner 完成房间消息同步后，调用 `self.driver.run_task_turn(task, synced_count)`
7. driver 用 TurnRunner 暴露的宿主能力完成这一轮

调度器只依赖 `Agent` 的稳定接口，不感知具体 driver 或内部组件。

## 代码位置

- `src/service/agentService/agent.py`
- `src/service/agentService/jobConsumer.py`
- `src/service/agentService/agentTurnRunner.py`
- `src/service/agentService/core.py`
- `src/service/agentService/driver/base.py`
- `src/service/agentService/driver/factory.py`
- `src/service/agentService/driver/nativeDriver.py`
- `src/service/agentService/driver/claudeSdkDriver.py`

## 当前接口

### `AgentDriverConfig`

定义在 `driver/base.py`。

```python
@dataclass
class AgentDriverConfig:
    driver_type: DriverType = DriverType.NATIVE
    options: dict[str, Any] = field(default_factory=dict)
```

职责：

- 保存 driver 类型
- 保存 driver 私有配置
- 作为 factory 的统一输入

### `AgentDriverHost`

定义在 `driver/base.py`。

它表示 driver 依赖的宿主协议。当前宿主是 `AgentTurnRunner` 实例（不是 `Agent`）。

```python
class AgentDriverHost(Protocol):
    gt_agent: GtAgent
    system_prompt: str
    agent_workdir: str
    _history: AgentHistoryStore
    tool_registry: AgentToolRegistry

    async def _execute_tool(self) -> None: ...
```

各 driver 对 host 的依赖情况：

| 访问项 | nativeDriver | tspDriver | claudeSdkDriver |
|--------|:---:|:---:|:---:|
| `host.gt_agent` | — | ✓ | ✓ |
| `host.system_prompt` | — | — | ✓ |
| `host.agent_workdir` | — | ✓ | — |
| `host._history` | — | — | ✓ |
| `host.tool_registry` | ✓ | ✓ | ✓ |
| `host._execute_tool()` | — | — | ✓ |

这层协议的价值是：

- driver 不需要知道持久化细节
- driver 不需要知道 scheduler 细节
- driver 只关心"如何把这一轮做完"

### `AgentDriver`

定义在 `driver/base.py`。

```python
class AgentDriver:
    def __init__(self, host: AgentDriverHost, config: AgentDriverConfig):
        self.host = host
        self.config = config

    async def startup(self) -> None: ...
    async def shutdown(self) -> None: ...
    async def run_task_turn(self, task: GtScheduleJob, synced_count: int) -> None: ...
```

两个能力属性必须分开看：

| 属性 | 回答的问题 | 用途 |
|------|-----------|------|
| `host_managed_turn_loop` | 「调模型 → 跑工具」的循环由谁驱动 | 决定 `AgentTurnRunner` 是否走自己的循环 |
| `supports_steer` | 能否在运行中向本轮插入消息 | 「加急」判定（`send_chat_msg`、房间/监督接口） |

`supports_steer` 默认沿用 `host_managed_turn_loop`（宿主管循环即可随时插话）；
把循环交给外部进程的驱动必须显式声明。`pi` 驱动当前是 `host_managed_turn_loop=False` 且
`supports_steer=False`：AI 的循环在 Node 里，而加急注入链路尚未接线，若声明为 `True`
消息会被当成已送达而静默丢失。两者分开表达，接线完成后只需改 `supports_steer` 一处。

职责：

- `startup`：初始化 driver 级资源（SDK client、外部进程句柄、会话对象）
- `shutdown`：释放 driver 资源
- `run_task_turn`：驱动某个任务的一轮发言

## `AgentTurnRunner` 的职责

`AgentTurnRunner` 是 driver 的宿主（host），定义在 `agentTurnRunner.py`。

TurnRunner 负责：

- Turn 级资源管理（自建 driver、tool_registry、_history）
- 房间消息同步（`pull_room_messages_to_history`）
- 推理调用（`_execute_infer`、`_infer_to_item`）
- 工具调用编排（`_run_tool`、`_execute_tool`）
- 执行 turn 主循环，并通过 `_advance_step()` 逐 step 推进当前房间发言

其中有两个概念需要区分：

- `turn`：处理“某个房间轮到当前 agent 发言”的整轮过程，对应 `run_task_turn(...)`
- `step`：turn 内部的一次推进动作，例如一次推理、一次执行工具、一次恢复待执行工具

`TurnStepResult` 用于描述单个 step 执行后的结果：

- `TURN_DONE`：当前 step 执行后，整个 turn 已完成
- `NO_ACTION`：当前 step 未产出可执行动作，需要按失败行动逻辑处理
- `CONTINUE`：当前 step 已完成，turn 继续推进到下一个 step

TurnRunner 构造时只接收值类型参数：

```python
class AgentTurnRunner:
    def __init__(
        self, *,
        gt_agent: GtAgent,
        system_prompt: str,
        agent_workdir: str = "",
        driver_config: AgentDriverConfig | None = None,
    ):
        self._history = AgentHistoryStore(gt_agent.id or 0)
        self.tool_registry = AgentToolRegistry()
        self.driver = build_agent_driver(self, driver_config or AgentDriverConfig())
```

## `Agent` facade 的职责

`Agent` 是纯 facade，定义在 `agent.py`，对外只暴露高层接口：

- **生命周期**：`startup()` / `close()`
- **任务管理**：`start_consumer_task()` / `stop_consumer_task()` / `resume_failed()`
- **历史操作**：`dump_history_messages()` / `inject_history_messages()`
- **状态属性**：`status` / `is_active`（当前调度 job 由 `AgentTurnRunner._current_job` 在 turn 内维护）
- **能力转发**：`host_managed_turn_loop` / `supports_steer`（直接读 driver，不做判断）

Agent 内部只持有 `gt_agent`、`system_prompt` 和 `job_consumer`。不直接持有 driver、history 或 tool_registry。

## Factory 设计

factory 位于 `driver/factory.py`。

它做两件事：

- `normalize_driver_config(agent_cfg)`：把配置文件里的 agent 配置归一化成 `AgentDriverConfig`
- `build_agent_driver(host, driver_config)`：根据 `driver_type` 创建具体 driver 实例
  （`NATIVE` / `CLAUDE_SDK` / `TSP` / `PI` 四个分支，未知值直接抛错而不是回退默认）

`PI` 分支还需要运行时端点：`agentService/core.py` 的 `_inject_pi_runtime_options`
在运行时确实就绪时才写入 `runtime_url` / `runtime_token` / `backend_base_url`，
未启用时不写这些键，让 Pi 驱动在 `startup()` 报明确错误而不是带着空地址发请求。

## 现有 driver 实现

### 已删除的驱动（历史）

`nativeDriver.py` / `claudeSdkDriver.py` / `tspDriver.py` 已删除。它们各自维护一套推理循环与
工具桥，Pi-only 之后没有存在价值。业务逻辑仍由 `AgentTurnRunner` 的 host 循环承载，
测试通过 `tests/support/host_loop_driver.py` 驱动它。

`Native Driver`

文件：`driver/nativeDriver.py`

主要逻辑：

- 使用 host 的 `tool_registry` 获取可用工具
- 调用 `host._infer(tools)` 执行模型推理
- 收到 tool_calls 后返回给 TurnRunner 的 `_dispatch_tool_calls()` 处理
- 检查当前 turn 是否通过 `send_chat_msg` 或 `finish_action` 完成
- 若某个 step 未产出可执行动作，则按 `turn_setup.max_retries` 注入 reminder 并重试

适合场景：

- 模型接口是 OpenAI-compatible chat completion
- 工具调用由当前系统 `funcToolService` 统一提供

### Claude SDK Driver

文件：`driver/claudeSdkDriver.py`

主要逻辑：

- 在 `startup()` 中建立持久 Claude SDK 会话
- 通过 MCP tool 暴露 `send_chat_msg` 和 `finish_action`
- 每轮把房间增量消息拼成 prompt 发给 SDK
- 直接调用 `host._execute_tool()` 执行工具
- 监听 SDK 流式消息
- 当工具返回表明"本轮结束"后主动 interrupt

适合场景：

- 需要长期会话状态
- 需要 SDK 自身的 tool / thinking / 多段消息能力

### Pi Agent Driver

文件：`driver/piDriver.py`，运行时在 `pi-runtime/`（Node + Pi SDK）。

主要逻辑：

- 在 `startup()` 中连接 Pi Runtime（Python 拉起并持有 Node 子进程，见 `service/piRuntimeService.py`）
- `run_task_turn()` 把本轮 prompt 交给运行时，Node 内部完成模型对话与工具循环
- 工具调用经 `POST /internal/v1/tools/execute` 回到 Python，由 `service/piToolBridgeService.py`
  执行租约校验、幂等与真实工具（复用 `funcToolService`）
- 结算要求「运行结束 **且** `finish_action` 被业务侧接受」，否则抛错让 job 标 FAILED

能力声明：`host_managed_turn_loop=False`（循环在 Node）、`supports_steer=False`（steer 注入未接线，
加急降级为普通消息）、`enter_container` 拒绝（与 Claude SDK 驱动一致）。

默认关闭：`setting.pi_runtime.enabled=false`。未启用时不会启动任何 Node 进程；
若仍有 Agent 使用 `pi` 驱动，驱动启动会抛明确错误，不静默降级。
接入契约见 `.docs/design/2026-11-16-pi-runtime-integration/step4_contract.md`。

## 统一动作设计

不管是哪种 driver，系统认可的核心动作目前只有两种：

- `send_chat_msg`
- `finish_action`

它们最终都由 `funcToolService/tools.py` 处理并落到统一后端语义：

- `send_chat_msg` → `ChatRoom.add_message(...)`
- `finish_action` → `ChatRoom.finish_turn(...)`

## 配置建议

### 推荐配置

```json
{
  "name": "alice",
  "model": "claude-sonnet",
  "driver": {
    "type": "claude_sdk",
    "allowed_tools": ["Read", "Write"],
    "max_turns": 100
  }
}
```

## 当前限制

- `native` driver 仍然沿用"模型推理 + 工具循环"的现状执行方式，尚未抽象为更高层动作协议
- "动作协议"还没有被单独抽成通用抽象
- `pi` driver 的 Session 引用、租约与幂等表仍在内存，进程重启即丢；重启后的运行需人工核查，
  不自动重放（持久化是后续工单）
- `pi` driver 只接业务工具，尚未开放文件写入与命令执行
- `pi` driver 的加急（steer）未接线，能力位如实为 `False`

## 推荐的后续演进

1. 把 agent 配置逐步切到 `driver.type`
2. 抽出统一的动作协议层
3. 新增 `gemini_cli` driver 并补完整测试
