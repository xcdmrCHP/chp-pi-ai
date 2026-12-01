# Pi Runtime 接入：决策与验证结论

> 状态：current（已落地并在真实模型上验收）。本记录包含两部分：
> SPIKE 阶段的三项结论，以及正式接入后**真实验收暴露的缺陷与修正**。
> 设计正文见 `.docs/design/2026-11-16-pi-runtime-integration/`，
> 已实现的行为契约见 [`step4_contract.md`](../../design/2026-11-16-pi-runtime-integration/step4_contract.md)。
>
> 决策要点：Pi 承载模型对话与工具循环，Python 只管业务；`host_managed_turn_loop=False`；
> `supports_steer` 是独立能力位；结算必须有 `finish_action` 业务信号；工具清单由 Python 下发。

## 背景

正式开工前有三个前提没验证：Pi Driver 能否塞进现有 `AgentDriver` 抽象、Node sidecar 能否纳入现有生命周期管理、`task_runs` 与 `schedule_jobs` 的关系是否成立。为避免写完全部设计才发现抽象不匹配，先做了一次性原型。

原型代码（保留，作为正式实现的起点）：

- `pi-runtime/`：Node + TypeScript 服务，Pi SDK 1.5.2，内部 HTTP 接口 7 个
- `src/service/agentService/driver/piRuntimeClient.py`：Python 侧瘦客户端
- `src/service/agentService/driver/piDriver.py`：`AgentDriver` 实现
- `src/controller/piInternalToolsController.py`：工具回调 + 幂等 + 租约校验
- `tests/integration/test_pi_runtime_spike/`：端到端验证（无凭据时可跑）

## SPIKE-1：Pi 能落在现有 Driver 抽象内，但必须翻转一个属性

**结论：能，`AgentDriver` 基类不需要改。**

实际情况：基类提供 `startup / shutdown / cancel_turn / run_task_turn / turn_setup / get_exec_env / enter_container` 与 `host_managed_turn_loop`，`PiAgentDriver` 全部可实现或继承默认拒绝。

**修正一处原设计判断**：`step2_technical.md` §8.3 原本写"Pi Driver 声明 `host_managed_turn_loop = True`"，这是错的。该属性为 `True` 时 `AgentTurnRunner._run_turn_loop` 会自己驱动"调模型 → 跑工具"循环，而 Pi 内部已经有完整循环 —— 两者同时存在就是两套上下文与两套压缩，正是设计文档 §1 要避免的事。

正确取值是 **`False`**：由 `run_task_turn` 把整轮交给运行时。原型里已按此实现并有断言。

连带发现：现有代码把 `host_managed_turn_loop` 当作"能否加急注入"的判据（`funcToolService/tools.py`、`roomController`、`superviseController`）。Pi 的中途注入走运行时的 `steer` 接口，与"循环由谁驱动"无关。**正式接入必须新增独立能力位**（如 `supports_steer`），不能复用该属性，否则 Pi Agent 的加急功能会被误判为不可用。

## SPIKE-2：Node sidecar 能沿用现有的单 sidecar 生命周期

**结论：能，且用的是同一套语义。**

现有桌面形态用"父进程持有 stdin，读到 EOF 自行退出"保证无孤儿进程（`src/desktopEntry.py` + `tauri/src-tauri/src/backend.rs`）。Node 运行时按同样方式实现（`server.ts` 监听 `stdin` 的 `end` 事件）。实测：

- 打印 `[PI-RUNTIME] READY ...` 行，Python 侧据此判断就绪，不靠轮询端口猜状态
- 关闭 stdin 后运行时以 code=0 退出，无残留进程

**但打包仍是空白**：PyInstaller 之后还要多带一个 Node 运行时（≥22.19.0）与 `pi-runtime/node_modules`。桌面与 Docker 都要改，属于 PR-002 的前置条件，不能拖到发布阶段。

## SPIKE-3：`task_runs` 与 `schedule_jobs` 可以共存，但要靠外键而非新消费链

**结论：可以，`task_runs.job_id` 关联 `schedule_jobs`，租约字段放 `task_runs`。**

原型验证的部分：`run_id` 与 job 绑定（`job-<id>-<随机>`）、同一 `run_id` 重复提交返回 `duplicate` 而非重复执行、工具回调按 `(run_id, tool_call_id)` 幂等、租约代次不匹配直接 `rejected`。

尚未验证：真实 `JobConsumer` 接入后的并发认领与 lease 递增。这部分必须在 PR-007 用并发测试覆盖，不能只测顺序路径。

## 另一个发现：Pi 的结算需要业务信号

原型里把结算规则写成"Pi 运行结束 **且** `finish_action` 已被业务侧接受"才判 `SUCCEEDED`，否则 `NEEDS_RECONCILIATION`。实测有效：一个只发消息不结束的剧本确实没被判成功。

同时观察到 SDK 行为：Pi 的 `terminate` 只在**整批工具结果**都要求终止时才提前结束。`send_chat_msg` 与 `finish_action` 同批调用时，模型会再多跑一个 turn。这符合 SDK 文档（"Mixed batches continue normally"），不是缺陷，但意味着 `finish_action` 之后可能多一次模型调用 —— 正式接入时建议在系统提示里要求 `finish_action` 单独调用，以省 token。

## 复现方式

```bash
# 运行时自身协议（无需凭据）
cd pi-runtime && npm install && npm run build && node scripts/smoke.mjs

# Python ↔ Node 端到端（无需凭据，fake 模型）
cd .. && .venv/bin/python -m pytest tests/integration/test_pi_runtime_spike -q

# 真实模型：在 setting.json 配 pi_runtime.enabled=true + model_mode=real + model_ref
./scripts/start_backend.sh
# 然后把某个 Agent 的 driver 改为 pi，向它的控制房发一条消息
```

烟测无需 API 凭据：`modelResolver` 在 `CHP_PI_AI_RUNTIME_MODEL_MODE=fake` 下用 pi-ai 自带的 faux provider 编造脚本化回复，验证的是集成契约而非模型质量。切真实模型只需设 `CHP_PI_AI_RUNTIME_MODEL_MODE=real` 与 provider/model 环境变量。

## 正式接入后的真实验收（2026-11-17）

模型 `ae-commandcode/deepseek-v4.1-flash`（OpenAI 兼容端点），在运行中的源码服务里
跑完一轮：`SUCCEEDED` / `business_completed=True` / Agent 在聊天室实际发言。

这一轮暴露了三个 **fake 模式测不出来** 的缺陷，全部已修：

### 1. 工具回调 401

token 只作为**子进程**环境传给 Node，Python 侧却读自己的 `os.environ`（为空），
于是 Node 带着正确 token 打过来，服务端期望值是空串。

修正：`piRuntimeService.get_internal_token()` 作为单一来源，controller 从它取；
环境变量仅作手工联调回落。这条教训适用于任何"子进程凭据"场景：
**给子进程的配置不等于本进程的配置**。

### 2. 工具 schema 与业务签名漂移

Node 侧硬编码了 `finish_action(reason)` 与 `send_chat_msg(msg)`，
而 Python 真实签名是 `confirm_no_need_talk` 和 `(room_name, msg, insert_immediately)`。
模型每次调用都被判成参数错误，日志里是一串 `Invalid arguments for function`。

修正：新增 `POST /internal/v1/tools/schema`，运行时在启动 run 前向 Python 拉取
OpenAI function schema，Node 里不再出现任何业务工具名；结束类工具由 schema 的
`marks_turn_finish` 标记。**协议定义只能有一份**，否则两边必然漂移。

### 3. 失败重试拿到旧结果

`attempt` 只在内存（默认 1），job 重跑时复用同一 `run_id`，运行时按幂等返回上次结果。
日志里表现为"两次执行、events 都是 41、完全相同" —— 等于永远不重试。

修正：失败时把 `pi_attempt` 递增并落库（新增 `update_job_task_data`），
重试才是一次真正的新运行；同时给运行日志补了 `_summarize_events`（模型文本 + 工具名），
正是它让"工具调用成功但返回 401"一眼可见。

## 三项架构决策（2026-11-18）

### 1. 采用持久化 Session（Pi `AgentSession`）

原先每次 run 都 `new Agent()`，**跨轮没有上下文**：Agent 看不到自己上一轮说过什么，
更谈不上自动压缩。改用 Pi 的 `SessionManager`（JSONL 持久化）+ `createAgentSession`：

- 会话文件按 `dataDir/sessions/<agent_id>/` 存放，`agent_id → 文件` 的映射落盘
  `sessions.index.json`（映射丢了等于所有上下文断成新会话）；
- 同一 Agent 复用同一会话，`session_mode=task` 才另开（隔离任务用）；
- 自动与手动压缩都由会话层负责。

实测（真实模型）：同一 session 连续两轮能答出第一轮告知的口令；Node 重启后
用同一 `session_ref` 仍能恢复。

踩到两个坑，都写进了契约文档 §10.1：
- 省略 `modelRuntime` 时 SDK 会新建默认运行时读 `~/.pi/agent/auth.json`，
  自定义 provider 永远「No API key found」；
- `noTools: "all"` 会连自定义工具一起禁用 → 模型只说话不调工具 → 落到待核查。
  正确值是 `"builtin"` + 显式 `tools` 白名单。

### 2. 收敛为 Pi-only，删除另外三个驱动

`native` / `claude_sdk` / `tsp` 三套驱动各自维护推理循环与工具桥，行为分叉且重复实现。
删除后：`DriverType` 只剩 `PI`；工厂只造 Pi，传旧值**直接抛错**（不静默替换，
否则"迁移没成功"会表现为"能跑但行为不对"）；存量由迁移 0022 归一。

测试策略：房间轮次、工具编排、压缩这些业务逻辑仍在 `AgentTurnRunner` 的 host 循环里，
测试用 `tests/support/host_loop_driver.py` 驱动它 —— 不是把旧驱动带回来，
而是保留"宿主侧装配 + 业务逻辑"的回归覆盖，且不必启动 Node。

### 3. 接受容器执行的功能回退（待恢复）

容器执行原本由 TSP 驱动承载（切换 gtsp 执行环境）。驱动删除后**没有入口**：

- `containerService` 完整保留（解析目标、校验状态、注入 gtsp、创建容器都在）；
- `enter_container` 在 Pi 驱动上明确抛 `driver_not_support_container`，前端能看到可读提示；
- 容器工具不再对任何驱动暴露（有测试锁定，防止再次出现在不支持的驱动上）。

恢复路径：把 Docker 执行接成 Pi 的工具（受控工具模式），并补 CPU/内存/pids/网络限制。
在那之前，容器相关 API 会明确报错，不会静默失效。

## 会话复用粒度（2026-11-18）

结论：**默认复用、按作用域复用、Agent 级串行**。

| 决策 | 结果 |
|------|------|
| 并发 | 同一 Agent 同时只有一个独立 Run（现有 JobConsumer 已是串行）；不同 Agent 可并行 |
| 复用键 | `(agent_id, scope_key)`，不是 `agent_id` |
| 房间轮次（第一阶段） | `project` 模式，按 Agent 复用，保持跨房间连续 |
| 协作任务 | `task` 模式 + `task:<id>`，任务级隔离，重试复用同一会话 |
| 房间级隔离 | 第二阶段再切 `room:<room_key>`，需先把旧会话归档并只迁移相关历史 |

踩到的两个坑（都已在契约文档里写明）：

1. **默认 `session_mode=task`** 导致每次启动新建会话。跨轮还记得是假象——Python 侧有内存缓存。
2. **用"文件是否存在"判定会话有效性**：Pi 在首次写入 entry 前不创建 JSONL，
   于是每个新会话都被当成失效、每次请求都重建。复用键命中记录就直接返回，不看文件。

为什么不是"每次失败换新会话"：失败重试本来就是继续干活，保留失败上下文对重试有帮助；
只有"连续空转"才值得换一代（阈值 3、可按失败类型细分），且换代要继承任务目标与
已完成副作用的记录，不能连幂等账本一起重置。

## 已知限制与未决项

| 项 | 现状 | 归属 |
|----|------|------|
| 加急（steer） | `supports_steer=False`，明确降级；接线清单见 step4_contract §11。租约与事件账本已落库，原先的前置条件已满足，剩下的是注入链路本身未接线 | 待接 |
| `Pi-only` 部署 | **已实施方案 B**：全部成员为 `pi` 且运行时就绪时放行调度（`schedulerService.pi_only_scheduling_ready`）。混合驱动团队仍需项目 LLM | 已完成 |
| 模型不调工具 | 无纠正机制（宿主有 `hint_prompt` 重试），落到 NEEDS_RECONCILIATION 并由消费层闸门挡住重试 | 待议 |
| 对话写入 history | 仅 `send_chat_msg` 的发言落房间消息，LLM 对话不入 `agent_history` | 待议 |
| 会话 / 租约 / 工具回执 / 事件落库 | **已落地**（迁移 0023–0026）：`pi_sessions`、`agent_run_leases`、`task_runs`、`tool_invocations`、`run_events`。仍留在内存的只有工具调用的运行上下文（run → Agent/房间/租约），重启后未结算调用按待核查处理 | 已完成（仅运行上下文待迁） |
| 容器执行 | **已恢复**：受控 Docker 容器工具（`container_bash` 等），默认关闭、无网络、有资源配额 | 已完成 |
| 事件推前端 | 事件已落库并可从磁盘缓冲回放，但**尚未推 WebSocket**；设计见 design/2026-11-20-ledger-followups | 待实施 |

## 对正式工单的影响

| 工单 | 变化 |
|------|------|
| PR-002 | 增加"Node 运行时打包进桌面/Docker"作为硬性前置，不能留到 PR-014 |
| PR-003 | `host_managed_turn_loop` 取 `False`；同时引入 `supports_steer` 能力位 |
| PR-004 | 工具回调已有幂等骨架，需接真实 `funcToolService` 与 room 上下文；补租约递增并发测试 |
| PR-007 | `task_runs.job_id → schedule_jobs.id`，消费链仍只有 `JobConsumer` |
