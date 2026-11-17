# Pi Runtime 接入：SPIKE 验证结论

> 状态：current（已验证结论）。本记录回答 `.docs/design/2026-11-16-pi-runtime-integration/step3_tasks.md` §0 的三个问题。
> 设计正文仍是 `plan`，本文只记录**已经跑出来的事实**。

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
cd pi-runtime && npm install && npm run build && node scripts/smoke.mjs
cd .. && .venv/bin/python -m pytest tests/integration/test_pi_runtime_spike -q
```

烟测无需 API 凭据：`modelResolver` 在 `CHP_PI_AI_RUNTIME_MODEL_MODE=fake` 下用 pi-ai 自带的 faux provider 编造脚本化回复，验证的是集成契约而非模型质量。切真实模型只需设 `CHP_PI_AI_RUNTIME_MODEL_MODE=real` 与 provider/model 环境变量。

## 对正式工单的影响

| 工单 | 变化 |
|------|------|
| PR-002 | 增加"Node 运行时打包进桌面/Docker"作为硬性前置，不能留到 PR-014 |
| PR-003 | `host_managed_turn_loop` 取 `False`；同时引入 `supports_steer` 能力位 |
| PR-004 | 工具回调已有幂等骨架，需接真实 `funcToolService` 与 room 上下文；补租约递增并发测试 |
| PR-007 | `task_runs.job_id → schedule_jobs.id`，消费链仍只有 `JobConsumer` |
