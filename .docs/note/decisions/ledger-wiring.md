# 运行账本的接线取舍

> 状态：current（已实现的接线决策）。设计细节见
> [`2026-11-16-pi-runtime-integration/step2_technical.md`](../../design/2026-11-16-pi-runtime-integration/step2_technical.md) §11，
> 以及 [执行契约](../../design/2026-11-16-pi-runtime-integration/step4_contract.md)。

## 背景

Pi 运行账本（迁移 0023/0024，后续 0025/0026 补齐任务效果索引与业务身份）从"只有表"到"真正接线"的过程中，有六个地方**看起来是细节、
实际决定了安全语义**。这份记录只解释为什么这样定，不复述表结构。

## 决策与原因

### 1. 待核查闸门放在消费层，且必须在任务自动置位之前

**决策**：`JobConsumer.consume()` 在调用 turn runner 之前判定
`taskRunService.needs_reconciliation(job_id)`；判定为真时抛错，job 记 FAILED。
闸门不在驱动里。

**原因**：`AgentTurnRunner.run_task_turn()` 存在两条早于驱动的返回路径——`TODO_TASK` 任务不再
需要处理、房间没有新消息。闸门放在驱动里时，这两条路径直接绕过它，而 job 照样被标成
COMPLETED：一次"什么都没做"的空转把未知的副作用静默变成成功。

**第二个顺序问题**：置位（`TODO → IN_PROGRESS`）原本发生在闸门之前。被拦下的 job 会把任务
留在"进行中"却没有任何执行者。因此闸门必须早于置位，两者都在同一个 `try` 内，拒绝时仍走
既有失败分支。

**验证**：`tests/unit/service/agentService/test_job_consumer.py` 的用例先让 `claim_task` 执行
真实状态副作用，再断言"未被调用"且"任务仍是 TODO"。只断言调用次数无法防止将来换一种置位写法。

### 2. 事件确认（ack）必须晚于运行终态落库

**决策**：`RunEventCollector.finalize()` 只做停止、追平、对账；`confirm()` 才 ack，且要求
两个条件同时成立：事件对账完整 **且** `task_runs` 里该 run 已进入终态。调用顺序是
`finalize → _settle → finally: confirm`。

**原因**：原先在 `finalize()` 里 ack，而它在 `_settle()` **之前**执行。中间崩溃就会"缓冲已删、
账本没有待核查记录"，同一 job 被重跑，而上一轮可能已产生副作用。查账本而不是信任调用顺序，
是为了让"终态落库前不得清理"成为可断言的不变量。

**已知影响**：失败模式从"重复副作用"变成"缓冲滞留"——多占磁盘（7 天清理兜底），不会做错事。

### 3. 账本不可用时，有副作用的工具失败闭合

**决策**：工具回执账本写失败时，`send_chat_msg` / 容器命令 / 写文件 / `finish_action` 直接拒绝；
只读工具放行。

**原因**：没有回执就无法判断"是否已经执行过"。把内存缓存当数据库故障时的安全网是错的——
内存缓存在重启后什么都不剩，而这正是需要账本的场景。

### 4. 解除待核查有两种语义，不能合并

**决策**：`NO_EFFECT_RETRY`（确认未生效）推进 `pi_attempt` 并保留 FAILED；`EFFECT_CONFIRMED_DONE`
（确认已生效）把 job 置 COMPLETED、不推进代次。重复解除抛错。

**原因**：两者后续动作相反。`NO_EFFECT_RETRY` 不换代次的话，`run_id = job-{id}-a{attempt}`
会命中运行时的 `duplicate/ARCHIVED` 分支，刚解开又弹回待核查。

## 已知影响

- 运行账本的写入方目前只有 Python（Node 只生成事件与分配序号）；`task_effects` 已由 `update_task` 状态流转写入。
- 工具调用的**运行上下文**（run → Agent/房间/租约）仍在进程内存，重启后未结算调用需人工核查。
- 事件已落库并从磁盘缓冲可回放；前端只经 `/runs/*` 与显式 WS 订阅读取脱敏投影，不接收原始事件载荷。

## 可核实依据

- `src/service/agentService/jobConsumer.py`（闸门与置位顺序）
- `src/service/piRunEventService.py`（`finalize` / `confirm`）
- `src/service/piToolBridgeService.py`（失败闭合工具集合）
- `src/service/taskRunService.py`（解除语义、代次推进）
- 迁移 `assets/migrate/0023_pi_run_ledger.sql`、`0024_reconciliation_resolution.sql`、
  `0025_task_effect_status_index.sql`、`0026_task_effect_identity.sql`

## 未验证的边界

- 归档清理与待核查入账之间的极窄窗口（Python 在写终态前崩溃）仍可能重放；已在
  `step2_technical.md` §11 记录，关闭它需要"确认清理"与"待核查入账"成为一个原子事实。
- 多实例部署未验证：当前假设一个 `dataDir` 由一个 Runtime 独占。

### 5. 账本不可读时失败闭合，而不是"当成没问题"

**决策**：`taskRunService.claim()` 在账本异常时返回 `LEDGER_ERROR`，驱动据此**拒绝本轮**；
`needs_reconciliation()` 读失败改为抛错，消费层把 job 记 FAILED。

**原因**：旧行为假设"数据库抖动时别停掉所有 Agent"。但没有运行记录就没有代次、回执与
恢复依据，继续执行等于在故障期间放弃 fencing；而闸门读不出来就放行，会重跑可能已生效的
外部操作。停一轮可以人工恢复，重复副作用不能。

### 6. 任务效果身份用"源状态事件 + 原→目标"，不用参数哈希

**决策**：`task_effects.effect_key = v1:{task_id}:{status_version}:{from}->{to}`，由服务端在
写事务内构造；`status_version` 取最近一条 `to_status` 非空的任务事件 id。

**原因**：工具回执账本的 `(run_id, tool_call_id)` 只在一个 Run 内有效，参数哈希又无法区分
"同内容两次合法发言"。状态流转的业务身份必须基于"基于哪个版本、从什么状态转到什么状态"。
带版本的请求先判重放（同键已有成功效果即返回重复），再判自环评论，避免重放被写成评论。
