# Agent Driver 可插拔设计

> 状态：current（当前实现事实；与代码不一致时以代码为准）

## 目标

把 agent 的"执行方式"从核心逻辑中抽离出来，做成可插拔 `driver`。当前平台**只保留一个实现**：

- `pi`——Pi Agent Runtime（Node sidecar）承载模型对话、工具循环、会话与压缩

历史上并存过 `native` / `claude_sdk` / `tsp` 三套驱动，已全部删除（各自维护一套推理循环与工具桥，
重复实现且行为分叉）。保留 `AgentDriver` 抽象与 `DriverType` 枚举，是因为抽象本身仍有分层价值，
不是因为还打算加回其它驱动；传旧驱动名会直接报错，不静默回退。

同时尽量保持以下稳定：

- `schedulerService` 不感知具体 driver
- `roomService` / `messageBus` 不感知具体 driver
- Agent 历史、持久化、状态发布逻辑仍然统一

## 核心思路

这里真正变化的不是 Agent 的"身份"，而是 Agent 的"执行策略"。

- `alice`、`bob`、`researcher` 这些差异主要体现在 prompt、model、历史和房间上下文
- 驱动之间的差异体现在"如何执行一轮、如何接入外部系统、如何映射动作"
- 当前只有一个执行引擎，差异只剩"宿主驱动循环"与"Pi 运行时内部循环"这一种历史对照
  （见 `tests/support/host_loop_driver.py`：它不是被带回来的旧驱动，而是用于回归业务逻辑的测试替身）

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
- `src/service/agentService/driver/piDriver.py`
- `pi-runtime/src/`（Node 运行时）

## 当前接口

### `AgentDriverConfig`

定义在 `driver/base.py`。

```python
@dataclass
class AgentDriverConfig:
    driver_type: DriverType = DriverType.PI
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

各 driver 对 host 的依赖情况（当前仅 `piDriver` 存活，下表保留作为历史对照）：

| 访问项 | nativeDriver（已删） | tspDriver（已删） | claudeSdkDriver（已删） |
|--------|:---:|:---:|:---:|
| `host.gt_agent` | — | ✓ | ✓ |
| `host.system_prompt` | — | — | ✓ |
| `host.agent_workdir` | — | ✓ | — |
| `host._history` | — | — | ✓ |
| `host.tool_registry` | ✓ | ✓ | ✓ |
| `host._execute_tool()` | — | — | ✓ |

`piDriver` 实际用到的是 `gt_agent`、`agent_workdir` 与 `_history`（读本轮提示词、收尾 active turn）；
工具循环在 Node 内，因此不需要 `tool_registry` 与 `_execute_tool()`。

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
  （**只认 `PI`**；未知值或已删除的历史驱动名（native / claude_sdk / tsp）直接抛错，
  不静默回退——静默回退会让“配置没迁移成功”表现为“能跑但行为不对”）

`PI` 分支还需要运行时端点：`agentService/core.py` 的 `_inject_pi_runtime_options`
在运行时确实就绪时才写入 `runtime_url` / `runtime_token` / `backend_base_url`，
未启用时不写这些键，让 Pi 驱动在 `startup()` 报明确错误而不是带着空地址发请求。

## 现有 driver 实现

### 已删除的驱动（历史）

`nativeDriver.py` / `claudeSdkDriver.py` / `tspDriver.py` 已删除，代码里不再存在。它们各自维护
一套推理循环与工具桥，Pi-only 之后没有存在价值。业务逻辑仍由 `AgentTurnRunner` 的宿主循环承载，
测试通过 `tests/support/host_loop_driver.py` 驱动它（测试替身，不是恢复旧驱动）。

### Pi Agent Driver

文件：`driver/piDriver.py`，运行时在 `pi-runtime/`（Node + Pi SDK）。

主要逻辑：

- 在 `startup()` 中连接 Pi Runtime（Python 拉起并持有 Node 子进程，见 `service/piRuntimeService.py`）
- 运行前先认领 Agent 级租约（`agent_run_leases`）、落运行记录（`task_runs`），再取会话（`pi_sessions`）
- `run_task_turn()` 把本轮 prompt 交给运行时，Node 内部完成模型对话与工具循环
- 工具调用经 `POST /internal/v1/tools/execute` 回到 Python，由 `service/piToolBridgeService.py`
  执行租约校验、幂等（`tool_invocations`）与真实工具（复用 `funcToolService`）
- 事件按游标拉取后落 `run_events`；运行终态写入后才确认运行时清理本地缓冲
- 结算要求「运行结束 **且** `finish_action` 被业务侧接受」，否则抛错让 job 标 FAILED；
  外部副作用不可确认时落 `NEEDS_RECONCILIATION`，由**消费层**闸门阻止自动重试

能力声明：`host_managed_turn_loop=False`（循环在 Node）、`supports_steer=False`（steer 注入未接线，
加急降级为普通消息）、`enter_container` 拒绝：容器的能力由工具层提供（见下节），
不是靠驱动去“切换执行环境”。

默认关闭：`setting.pi_runtime.enabled=false`。未启用时不会启动任何 Node 进程；
若仍有 Agent 使用 `pi` 驱动，驱动启动会抛明确错误，不静默降级。
接入契约见 `.docs/design/2026-11-16-pi-runtime-integration/step4_contract.md`。

## 工具与动作

系统向模型暴露的工具有三类，均由 Python 下发 schema（Node 不硬编码工具名）：

| 类别 | 例子 | 说明 |
|------|------|------|
| 核心动作 | `send_chat_msg`、`finish_action` | 前者落房间消息；后者是“本轮可以结束”的业务信号 |
| 业务工具 | `update_task`、`create_task`、`list_tasks`、`memory_*`、`load_skill` 等 | 按 Agent 的 `allow_tools` 授权推导 |
| 执行容器工具 | `container_bash`、`container_read_file`、`container_write_file`、`container_list_dir` | 仅当 `agent_container.enabled` 且 Docker 可用时暴露 |

“结束类工具”由 schema 的 `marks_turn_finish` 标记，运行时据此判断哪次工具成功即本轮结束，
不在 Node 里写死工具名。只有 `finish_action` 被业务侧接受才算本轮完成；
其它工具成功（包括 `send_chat_msg`）都不构成完成信号。

## 配置建议

### 推荐配置

```json
{
  "name": "alice",
  "driver": "pi"
}
```

`driver` 缺省时也归一为 `pi`；写历史驱动名会在创建驱动时报错。

## 当前限制

- **工具调用的运行上下文**（run → Agent/房间/租约）仍在进程内存；进程重启后未结算的调用只能靠
  `tool_invocations` 的状态判断，需人工核查，不自动重放。会话映射、租约、运行记录、工具回执、事件与
  任务效果均已落库（迁移 0023–0026）。
- `pi` driver 的加急（steer）未接线，能力位如实为 `False`：消息按普通消息送达，而不是静默丢弃。
- 运行事件已落库，并接入诊断页与显式 WS 订阅（设计见
  [运行事件推送](../../design/2026-11-20-ledger-followups/run-events-ui_design.md)）。
- 任务级副作用去重（`task_effects`）已接线 `update_task` 状态流转：按 (任务, 源状态事件, 原→目标) 认领，UNKNOWN 阻断该任务自动变更；设计见
  [任务副作用去重](../../design/2026-11-20-ledger-followups/task-effects-identity_design.md)。
- 会话映射目前仍由 Node 主导（DB 跟随记录）；切换为数据库权威的方案见
  [会话账本权威化](../../design/2026-11-20-ledger-followups/sessions-authority_design.md)，尚未实施。

## 后续演进

1. 把 Agent 配置统一到 `driver: pi`（存量由迁移 0022 归一）
2. 运行事件推送到前端诊断面板
3. 会话映射转为数据库权威（单 allocator，需维护窗口回滚）
