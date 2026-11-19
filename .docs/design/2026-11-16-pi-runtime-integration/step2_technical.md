# Pi Runtime 接入与平台化：技术设计

> 状态：plan（**部分已实现**）。单 Agent 的 Pi 接入已落地并在真实模型上验收；
> 平台化能力（Project / Repository / Model Pool / TaskRun / Worktree / 决策 / 知识 / 自动集成）
> 均**尚未实现**，不得当作现状引用。
>
> 已落地部分的事实以 [step4_contract.md](./step4_contract.md) 与 `.docs/current/` 为准；
> 产品目标与验收见 [step1_product.md](./step1_product.md)；任务拆解见 [step3_tasks.md](./step3_tasks.md)。
> §11 是 **P0.5 运行账本的待实施设计**，不是当前数据库结构或已经批准的迁移脚本；
> 本轮只固化已确认的会话/并发/重试原则及可评审的数据契约，不代表开始实施。

## 0. 落地状态速查

| 章节 | 内容 | 状态 |
|------|------|------|
| §1 | 所有权划分 | 已按此实现（Python 管业务，Node 管对话与工具循环） |
| §2 | 进程与目录结构 | 部分：`pi-runtime/` 与 `piDriver.py` 已存在；`resources/` 尚未创建 |
| §3 | 内部协议 | 部分：sessions / runs / events / abort / steer / tools.schema / tools.execute 已实现；`task_id`、`model_snapshot` 等字段未加 |
| §4 | 早期平台化数据库蓝图 | 未实现；当前迁移已到 0022，P0.5 的实际落地顺序与字段以 §11 为准 |
| §5 | 状态机 | 部分：TaskRun / Approval / Integration 未实现；Run 状态已在运行时实现 |
| §6 | Workspace 与 Git | **未实现** |
| §7 | Model Pool 与资源装配 | **未实现**（模型只支持 models.json 的单 provider 引用） |
| §8 | 与现有实现的冲突决策 | 已全部落地（见 §8.1~§8.3） |
| §9 | 安全与可靠性 | 部分：回环 + 内部 token + 幂等 + 租约校验已落地；预算、备份、WAL 压测未做 |
| §10 | 已知风险 | 有效，新增风险见 step4_contract.md §10/§11/§12 |
| §11 | P0.5 运行账本与作用域会话 | 待实施的专项设计；不属于已实现契约 |

## 1. 所有权划分（本设计的核心约束）

Pi SDK 自带完整的 Session、工具调用循环、上下文压缩与持久化。现有 Python 侧 `AgentTurnRunner` + `AgentHistoryStore` 也管这些。**两个系统同时管同一份对话历史、压缩和工具循环必然冲突**，因此先划清所有权：

| 能力 | 归属 |
|------|------|
| 团队、部门、成员、房间、群聊、任务、依赖、验收、运行排队与调度 | Python（本仓） |
| 模型对话、工具调用循环、上下文压缩、Pi Session 持久化、Skills/MCP/Extensions 运行 | Pi Runtime（Node） |
| 实时活动展示 | Web 接收 Pi 事件后渲染 |

因此数据库计划保存业务作用域到 `session_ref` 的映射与运行账本；**当前**映射仍在 Node 的
`sessions.index.json` 中。Pi 的事件可用于展示与审计，但**不得反向当作 Pi 的上下文来源**。

## 2. 进程与目录结构

```text
repository/
├── src/                       # Python 控制层（现有代码沿用）
│   └── service/agentService/driver/piDriver.py    # 新增：Pi 执行适配层
├── frontend/                  # 现有 Vue 3 Web
├── assets/migrate/            # 当前最新迁移为 0022；后续从未占用编号开始
├── pi-runtime/                # 新增：Node TypeScript 服务
│   ├── src/server.ts
│   ├── src/sessions/sessionRegistry.ts
│   ├── src/runs/runExecutor.ts
│   ├── src/runs/eventAdapter.ts
│   ├── src/models/modelResolver.ts
│   ├── src/resources/resourceLoader.ts
│   ├── src/tools/togoBridge.ts
│   └── src/security/runtimePolicy.ts
└── tests/
```

依赖与运行时约束（已核实）：

- Pi SDK 固定 `@earendil-works/pi-*` **1.5.2**（与上游 Pi Web 0.17.0 的 `package.json` 一致），用锁文件固定。
- Node.js **>= 22.19.0**（SDK `engines` 声明）。本机 24.x 满足。
- 不整体复制 Pi Web 的 Next.js UI。

## 3. Python ↔ Node 内部协议

| 方法与路径 | 入参关键字段 | 结果 |
|---|---|---|
| `POST /internal/v1/sessions` | `agent_id`, `project_id`（当前传 team ID）, `cwd`, `session_mode`, `scope_key` | `session_ref` |
| `POST /internal/v1/runs` | `run_id`, `task_id`, `task_version`, `model_snapshot`, `policy_version`, `workspace_id`, `prompt` | accepted / duplicate / conflict |
| `GET /internal/v1/runs/{id}` | `run_id` | 当前执行与结算状态 |
| `GET /internal/v1/runs/{id}/events?after_seq=N` | 游标 | 已持久化事件增量 |
| `POST /internal/v1/runs/{id}/steer` | `message`, `idempotency_key` | queued / handled / rejected |
| `POST /internal/v1/runs/{id}/abort` | `reason` | cancellation accepted / settled |
| `POST /internal/v1/tools/execute` | `run_id`, `lease_epoch`, `tool_call_id`, `tool_name`, `args` | 执行结果或幂等旧结果 |
| `POST /internal/v1/tools/schema`（Node 反向调用 Python） | `run_id` | 该运行可用的工具 schema + `marks_turn_finish` 标记 |

协议约束：

- 用 JSON Schema 或 OpenAPI 定义，TS 与 Python 类型从同一份版本化契约生成或校验。
- Runtime 仅监听回环地址，使用内部认证；**浏览器不得直接调用 Runtime 管理接口**。
- 事件统一含 `event_id`、`run_id`、`seq`、`event_type`、`occurred_at`、`payload`；数据库提交后才向 WebSocket 广播；重连按 `seq` 补齐。
- 结算以 Pi 运行结束信号**加业务状态校验**为准，单个事件不等于 Task 完成。

## 4. 数据库结构（逻辑级）

| 表 | 核心字段与索引 |
|---|---|
| `projects` | `id`, `name`, `root_path`, `status`, `created_at`, `updated_at` |
| `repositories` | `id`, `git_common_dir`（唯一）, `default_branch`, `created_at` |
| `project_repositories` | `project_id`, `repository_id`, `alias`, `target_branch`；项目+仓库唯一 |
| `project_agents` | `project_id`, `agent_id`, `role_template_id`, `model_pool_id`；项目+Agent 唯一 |
| `model_pools` | `id`, `name`, `strategy`, `version`（priority / round_robin） |
| `model_pool_members` | `pool_id`, `provider_id`, `model_id`, `priority`, `weight`, `enabled` |
| `project_policy_versions` | `project_id`, `version`, `config_json`, `is_active` |
| `plan_versions` | `project_id`, `version`, `status`, `plan_json` |
| `agent_tasks`（扩展） | `project_id`, `task_version`, `acceptance_json`, `blocked_reason` |
| `task_dependencies` | `task_id`, `dependency_type`, `target_id`, `expected_version` |
| `task_runs` | `run_id`, `task_id`, `agent_id`, `status`, `attempt`, `lease_owner`, `lease_until`, `lease_epoch`, `pi_session_ref`, `policy_version`, `model_snapshot_json` |
| `run_events` | `id`, `run_id`, `seq`, `event_type`, `payload`, `created_at`；run+seq 唯一 |
| `tool_invocations` | `id`, `run_id`, `tool_call_id`, `args_hash`, `effect_status`, `result_json`；run+call 唯一 |
| `run_workspaces` | `id`, `run_id`, `root_path`, `state` |
| `run_worktrees` | `run_id`, `repository_id`, `worktree_path`, `branch`, `base_commit`, `head_commit`, `state` |
| `decision_requests` | `id`, `project_id`, `task_id`, `question`, `options_json`, `evidence_json`, `status` |
| `decisions` | `id`, `request_id`, `choice`, `validity_state`, `implementation_state`, `decider_id`, `supersedes_id` |
| `approvals` | `id`, `project_id`, `action_type`, `subject_id`, `status`, `approver`, `resolved_at` |
| `documents` | `id`, `project_id`, `title`, `type`, `current_version`, `updated_at` |
| `document_versions` | `document_id`, `version`, `body`, `author`, `created_at`；文档+版本唯一 |
| `knowledge_items` | `id`, `project_id`, `type`, `body`, `verification_state`, `current_version` |
| `knowledge_sources` | `knowledge_id`, `source_type`, `source_id`, `revision` |
| `artifacts` | `id`, `project_id`, `task_run_id`, `kind`, `content_or_storage_ref`, `hash` |
| `integration_batches` | `id`, `project_id`, `state`, `policy_version`, `created_at` |
| `integration_items` | `batch_id`, `repository_id`, `old_target_commit`, `new_target_commit`, `state`, `evidence_json` |

以上是早期平台化蓝图，不能直接作为 P0.5 的 DDL。当前最新迁移为
`assets/migrate/0022_unify_agent_driver_to_pi.sql`；后续必须从未占用的编号开始，先兼容
旧数据再加强约束，**已发布版本的迁移内容不可修改**。P0.5 具体契约见 §11。

## 5. 状态机

| 实体 | 状态 |
|---|---|
| Task | TODO → READY → IN_PROGRESS → IN_REVIEW → DONE；另有 PAUSED / CANCELLED |
| TaskRun | QUEUED → CLAIMED → RUNNING → SETTLING → SUCCEEDED；另有 FAILED / CANCELLED / NEEDS_RECONCILIATION |
| Approval | PENDING → APPROVED / REJECTED / REVOKED / EXPIRED |
| Integration | PENDING → VALIDATING → READY → MERGING → MERGED；另有 CONFLICT / FAILED / PARTIAL |

依赖等待、审批等待、资源等待作为 Task 的**结构化阻塞原因**保存，不无限增加状态枚举。

调度与租约：

- Scheduler 只为满足依赖、预算、权限与并发约束的 Task 创建 Run。
- 消费者在同一事务内完成条件认领与 `lease_epoch` 增长；Worker 周期心跳；所有结算检查 `lease_epoch` 仍有效。
- 超时 Run 进入待核查：核对 Pi Session、工具执行日志、文件成果后再恢复或新建尝试。
- **不可确认外部副作用时不得静默重试。**

## 6. Workspace 与 Git

```text
project-root/                   # 普通目录，不创建 .git
├── repos/frontend/             # 可选代码仓库
├── repos/backend/
├── scratch/
└── exports/

application-data/
├── app.db
├── pi-sessions/
├── task-runs/<run-id>/
│   ├── repos/frontend/         # TaskRun Worktree
│   └── temp/
└── backups/
```

- 仓库身份用规范化的 **Git Common Dir** 识别；同一仓库可被多项目引用，但**合并锁按仓库身份共用**。
- 每个有写代码权限的 TaskRun 为所需仓库创建独立 Worktree 与分支；Pi 的 cwd 可以是普通 TaskRun 目录，代码工具按仓库注册表访问许可子目录。
- 用户自选目录需校验路径、符号链接、Git 子模块与仓库所有权。

自动合并顺序：保存任务分支提交 → 检查范围与敏感文件 → 测试/构建/Review → 候选环境验证合并 → 取仓库集成锁 → 重新检查目标 HEAD 与工作目录状态 → 受控合并 → 保存前后提交 → 更新 IntegrationBatch 与 Task。

保护规则：目标分支在用户工作目录检出时，只在其干净、稳定并满足授权条件时更新；不在其他 Worktree 绕过 Git 的检出保护直接改目标引用；多仓库允许 PARTIAL；失败不强制 reset 用户分支；远程推送默认关闭。

## 7. Model Pool 与资源装配

每次运行先按工具调用、多模态、上下文长度等**能力**筛选成员，再按优先级或轮询选择，并记录真实 Provider、Model、价格与能力快照。模型出错时，只在**确认无未结算副作用**的安全边界内自动切换。本地与外部模型同等参与路由，实际接口地址对用户可见。

Skills / MCP / Extensions 按项目与 Agent 资源配置，由 Pi `ResourceLoader` 装配。集成时必须显式处理 Pi 的内置 MCP、Codemode、Tool Search 扩展，不能假设与 Pi CLI 行为完全一致。终端专用 Extension UI 用 Web 确认框/输入框适配；不支持的复杂组件标记不兼容，**不得静默放行授权动作**。

## 8. 与现有实现的冲突与决策

设计评审中发现三处必须先决的冲突，处理方式如下（详见 `.docs/note/decisions/pi-runtime-adoption.md`）。

### 8.1 `task_runs` 与现有 `schedule_jobs` 的关系

现状：`gtScheduleJob.py` 的 `schedule_jobs(agent_id, job_type, task_data, status, error_message)` 已经是"scheduler 投递给 Agent 的一次执行单元"，由 `agentService/jobConsumer.py` 消费。

**决策**：`task_runs` 通过 `job_id` 关联既有 `schedule_jobs`，消费链仍只有
`JobConsumer` 一条，不平行新建第二条消费者。早期方案把租约字段放在 Run 上，
P0.5 改为独立 Agent 级租约（§11.2），保证跨不同 Session 的同一 Agent 仍然串行。

P0.5 细化：`task_runs` 是一次实际 Pi 调用的运行记录，`task_attempts` 是独立协作任务
的一次业务尝试，两者不能混作同一层；Agent 级互斥需要独立于单条 run 的租约记录，见 §11。

### 8.2 Task 状态枚举改名

现状 `TaskStatus`：`TODO / PENDING / IN_PROGRESS / ON_HOLD / REVIEWING / DONE / CANCELLED`。

**决策**：不采用本设计的 `READY / IN_REVIEW / PAUSED` 新词，改为**只新增** `READY`，沿用现有 `PENDING / ON_HOLD / REVIEWING`。理由：`update_task` 工具 schema、`agent_task_events` 历史数据、前端看板都直接依赖现有值，改名属于破坏性变更，收益仅是措辞统一，不值当。

### 8.3 Driver 接口远大于"加个文件"

现状 `AgentDriver` 要求实现 `host_managed_turn_loop`、`get_exec_env`、`enter_container`、`AgentTurnSetup`；其中 `host_managed_turn_loop` 被 `send_chat_msg` 的加急注入、`roomController`、`superviseController` 直接依赖。

**决策**：Pi Driver 声明 `host_managed_turn_loop = **False**`（该属性为 True 时宿主管线会自己驱动调模型/跑工具，与 Pi 内部循环冲突，正是 §1 要避免的事），由 `run_task_turn` 把整轮交给运行时；并显式拒绝容器执行（与 Claude SDK Driver 一致）。

加急消息走运行时的 `steer` 接口，但**不能复用 `host_managed_turn_loop` 作为判据**——现有代码用它判断"能否加急"，语义会冲突，需新增独立能力位。该结论已由 SPIKE 验证，见 `.docs/note/decisions/pi-runtime-adoption.md`。

## 9. 安全、可靠性与运维

| 领域 | 实施要求 |
|---|---|
| 运行隔离 | 代码任务优先在沙盒执行；Worktree 本身不隔离进程 |
| 工具权限 | 按 Agent + Task + Workspace 判定读写、网络与危险命令 |
| 扩展安全 | 初期受信任来源白名单；Extension 在 Pi 进程中可执行代码 |
| 秘钥 | 存于受控后端存储，不进前端状态、不进 Agent 日志 |
| 预算 | 每轮模型调用前检查预计成本与项目上限；统计实际用量 |
| 运行恢复 | 租约、执行代次、幂等键、待核查状态、事件重放 |
| SQLite | WAL、`busy_timeout`、短事务、并发写入测试（现有约束见 `.docs/current/03_dal/sqlite_transaction_concurrency.md`） |
| 备份 | SQLite 在线备份 API + Pi Session + 附件 + 元数据 |
| 数据迁移 | 历史 Team 归入兼容项目；先备份、再迁移、再核验 |
| Git 保护 | 不覆盖用户未提交修改、不强制删 Worktree、不默认推送 |

## 10. 已知风险

| 风险 | 说明 | 缓解 |
|------|------|------|
| 双 sidecar 打包 | 现有桌面形态是 Tauri → PyInstaller 后端；再加 Node（≥22.19）运行时，打包、生命周期、退出顺序都要重做 | 在 PR-002 就验证打包，不拖到发布阶段 |
| Pi SDK 版本漂移 | 事件格式随小版本变化 | `eventAdapter.ts` 加契约测试 + 锁文件固定 |
| 工期估计 | 蓝图基线 4 人 18-20 周；实际人力若不足需砍范围 | 先交付「单 Agent 经 Pi 跑通 + 看板」，其余按验证结果排期 |
| 自动合并到 main | 风险最高的一步 | 第一版默认目标分支为独立 `integration/*`，合并 main 需显式开启 |

## 11. P0.5：运行账本与作用域会话（待实施）

> 本节只设计运行事实、恢复和审计基础设施；不在 P0.5 引入 Experience Store、
> Skill 自动发布、策略自优化、热 Session 缓存或房间级切换。现有 Python
> `memoryService` 与文件式 Skill 不能被描述为这些新能力。

### 11.1 身份、状态真相源与作用域

| 层次 | 身份与粒度 | 状态真相源 | 关系 |
|------|------------|------------|------|
| 协作任务 | `agent_tasks.id`，可跨多个 job | 现有任务状态 | `TODO_TASK` 才关联；房间轮次没有任务 ID |
| 调度 Job | `schedule_jobs.id`，一次投递 | `schedule_jobs.status` | 继续由 `JobConsumer` 认领与结算；`ROOM_MESSAGE` 也是 job |
| 业务 Attempt | `(task_id, attempt_no)`，任务的一次尝试 | 新 `task_attempts.status` | 仅独立任务需要；可关联不同 job；取消不计入连续失败 |
| Pi Run | `run_id = job-{job_id}-a{pi_attempt}`，一次 Pi 执行 | 新 `task_runs.status` | 当前 **一个 job attempt 对应一个 run**；未来 1:N 先另行定义触发语义 |
| Pi Session | `(team_id, agent_id, scope_type, scope_id, generation)` | DB 记录业务映射，Pi JSONL 记录上下文 | 同一 Session 可承载多个 Run；Run 不等于 Session |

`project_id` 目前不是持久化业务实体；现有内部协议中的 `project_id` 实际由 team ID
填入。P0.5 只以真实存在的 `team_id` 建约束，不凭空增加 Project 表/外键；Project
平台化时再迁移，不能把同一个 ID 当作两个不同实体。

`job.status` 继续表示调度可消费性（PENDING/RUNNING/COMPLETED/FAILED/CANCELLED），
`task_attempts.status` 表示独立任务一次尝试的业务结论，`task_runs.status` 表示 Pi 执行
及待核查状态。**不得用 Run 的成功覆盖 Job 的失败，也不得把 Job 的 FAILED 当成
副作用可安全重放**。结束顺序：持久化工具回执和 Run 终态，核对 `finish_action` 的
业务接受信号，在同一 DB 事务中更新 Attempt（如有）与 Job；对前端广播只发生在提交后。
崩溃造成状态不一致时先进入待核查，由恢复程序按账本与业务表核对，禁止只看单列重放。

第一阶段 `ROOM_MESSAGE` 用 `(team_id, agent_id, 'agent', '')` 长期复用，保留跨房间
连续的现有行为；`TODO_TASK` 用 `(team_id, agent_id, 'task', agent_task_id)`，跨同一任务
的 job/attempt 复用。**不得**把所有 `schedule_jobs` 当成独立任务来建 Session。
任务缺失合法 `agent_task_id` 时拒绝任务级执行并报可核查错误，不能默默落入 Agent
会话。驱动侧已改为直接报错（`pi_task_scope_missing`，有单测），不再是回退。
同一 Agent 同时仅一个
独立 Run；不同 Agent 可以并行，`steer` 只属于当前 Run，不能抢一个新执行位。
**阶段一的跨房间共享上下文是当前兼容行为，不是房间隐私隔离承诺**；敏感信息
不得仅因房间不同就认为已隔离，阶段二完成后才具备会话层房间隔离。
排队保留现有 job 顺序作为初始策略；长任务饥饿的公平性另外定义，不修改当前优先级。

### 11.2 拟新增的数据结构与约束

下表为**逻辑模型，不是已经可执行的迁移 SQL**；字段类型、外键及删除策略需在
迁移评审时用 SQLite/Peewee 验证。所有新表保留创建/更新时间与可定位的错误原因；
持久化 JSON 字段需限制体积并保护敏感内容。

| 表 | 必需字段 | 唯一约束/索引与职责 |
|----|----------|---------------------|
| `pi_sessions` | `id`, `session_ref`, `team_id`, `agent_id`, `scope_type` (`agent/task/room`), `scope_id` (TEXT，Agent 级用空串), `generation` (默认 0), `parent_session_id` (可空), `status` (`ACTIVE/CANDIDATE/ARCHIVED/CORRUPTED`), `session_file`, `cwd`, `config_version`, `last_run_id`, `last_used_at` | `session_ref` 唯一；`(team_id,agent_id,scope_type,scope_id,generation)` 唯一；同一 scope 仅一条 `ACTIVE` 的部分唯一索引；`parent_session_id` 保留换代来源。候选 fork 为 `CANDIDATE`，显式提升时先归档旧 ACTIVE，再激活新记录；多候选 fork 要补 `branch_key` 或独立 lineage，不能占同一 generation |
| `task_attempts` | `id`, `task_id` (指向 `agent_tasks`), `job_id` (可空，关联触发的 job), `attempt_no`, `generation`, `session_id`, `status` (`RUNNING/SUCCEEDED/FAILED/CANCELLED/NEEDS_RECONCILIATION`), `failure_category`, `retryable`, `switch_reason` | `(task_id,attempt_no)` 唯一；按 task 与时间检索；跨 job 的尝试号只增不重置，失败分类及换代原因可审计 |
| `task_runs` | `run_id`, `job_id`, `task_attempt_id` (房间轮次可空), `agent_id`, `team_id`, `session_id`, `job_attempt_no`, `room_id` / `room_key_snapshot` / `message_range` (房间来源可空), `status`, `lease_epoch`, `model_snapshot_json`, `config_version`, `started_at`, `finished_at`, `error_category` | `run_id` 唯一且 `(job_id,job_attempt_no)` 唯一；当前一个 job attempt 最多一个 run；模型快照记录实际 Provider/Model/参数，不保存凭据；房间来源用于后续安全交接 |
| `agent_run_leases` | `agent_id` (主键), `run_id`, `lease_owner`, `lease_epoch`, `lease_until` | Agent 级唯一租约实现全局串行；条件认领与 fencing token 递增必须在同一 SQLite 写事务中完成；Node 端的 session 锁只作额外防护 |
| `tool_invocations` | `id`, `run_id`, `tool_call_id`, `tool_name`, `args_hash`, `effect_status` (`PENDING/SUCCEEDED/FAILED/UNKNOWN`), `result_json`, `started_at`, `finished_at` | `(run_id,tool_call_id)` 唯一；同 ID 不同参数哈希拒绝；记录每次调用和回执，不能只靠 run 内去重防止跨代次重复副作用 |
| `task_effects` | `id`, `task_id`, `effect_key`, `first_invocation_id`, `effect_status`, `verified_at`, `reconciliation_note` | `(task_id,effect_key)` 唯一；跨 job/run/generation 的副作用账本；有风险的外部操作必须提供稳定 effect_key，认领时先核对是否已有已完成/未知效果，UNKNOWN 不自动重复 |
| `run_events` | `id`, `run_id`, `seq`, `event_type`, `payload_json`, `occurred_at`, `created_at` | `(run_id,seq)` 唯一；写库后广播；以 `(run_id,seq)` 增量补齐，禁止只依赖 Node 内存事件缓冲 |

`pi_sessions` 的 `session_file` 由 Node 管理，不由业务 ID 拼出路径；不把本地绝对路径
直接下发浏览器。`scope_id` 一律归一为字符串；第二阶段房间会话使用稳定 `room_key`
而非自增 `room_id`，但需先确认房间重命名/复用 key 的规则。Session 可以换代，
业务任务身份、已完成的外部副作用和审计链不能随之重置。`parent_session_id` 是 lineage，
不等于复制旧 JSONL；不自动把跨房间的私密内容灌入新会话。

### 11.3 事务、租约与副作用恢复

1. Python 在短事务中条件认领 job、确认 Agent 无有效租约、分配新的 `lease_epoch`
   与 run/attempt 记录，提交后才向 Node 启动 run。`agent_run_leases` 是跨进程互斥，
   当前每 Agent 一个 `JobConsumer` 仍保持；SQLite 的单写者限制用短事务和
   `busy_timeout` 处理。租约过期不等于旧 Worker 已停止，所有工具回调与结算须检查
   **当前租约持有人 + epoch + 未过期**；续租及接管都用 DB 时间与条件更新。
2. 启动协议以 `run_id` 幂等；同 ID 重放必须比较 session、prompt/配置摘要及代次，
   不一致拒绝。Node 侧进程内 RunRegistry 只是执行缓存，DB 才保存跨重启事实。
   Node 重启后不能因为 JSONL 可恢复就直接重放旧 prompt。索引或 JSONL 缺失时
   不得仅凭逻辑 key 创建新 Session 来“恢复”有副作用的未结算 Run。
3. 有副作用的工具先落 `PENDING` 意图再执行，再落回执；与同一 SQLite 数据库
   同事务可提交的业务写入，回执与业务变更必须一起提交。外部系统/Docker 命令
   不能用一次 DB 事务覆盖执行过程：超时或崩溃后标 `UNKNOWN`，检查外部结果或
   让人工核查，**不得**仅凭 `tool_call_id` 或换 Session 再执行一次。任务级效果
   须在 `task_effects` 用稳定 `effect_key` 认领并核对，无法验证则保持阻塞；
   房间发言等无 Task 的效果另以稳定消息 ID/业务幂等键约束，不伪造 task_id。
   对无法生成可靠 `effect_key` 的任意命令，明确禁止自动重试，由人工核对结果。
4. Run 事件由 Node 赋连续 seq；接收方幂等写入 `run_events` 后才向 Web 广播。
   事件缺口按游标补齐；若 Node 已重启且事件从未落库，记录缺口并标记待核查，
   不捏造成功事件。事件和 Pi JSONL 都不是 job 的完成信号。
5. 启动恢复扫描 `RUNNING` job、未终结 Run、过期租约和 `PENDING/UNKNOWN` 的工具；
   只释放已确认无活动执行者的租约，对未知副作用保留待核查。人工取消独立记录
   `CANCELLED`，不计入失败阈值；对于已处理工具副作用仍须审计。

`piDriver._advance_attempt` 原先在任意非成功结果后把 JSON 里的 `pi_attempt` 加一，
现已收紧为**仅 `FAILED` 推进**（`CANCELLED` 与 `NEEDS_RECONCILIATION` 不推进，各有单测）。
理由：代次的作用只是让下一次 `run_id` 变化以避开运行时幂等缓存；对待核查状态推进
代次，等于把"可能已生效的外部操作"再执行一遍。

仍未解决：`NEEDS_RECONCILIATION` 的 job 目前被记成 `FAILED`，而 `FAILED` 属于
`get_first_unfinished_job` 的可认领集合，下一次触发仍会重新消费它。保持代次不变使
重放只会命中缓存、不会重复副作用，但表现为"卡住且反复失败"。账本落地时须给待核查
一个**不可自动认领**的独立状态，并把"人工确认后显式重跑"做成显式代次推进。
迁移期保留旧 `pi_attempt` 作为既有 job 的读取回退，不能让 JSON 与新表各自推进。
旧 job/会话只回填可验证的映射与状态，不能把缺少工具回执的历史 run 伪造为成功。

### 11.4 失败分类、换代与第二阶段房间隔离

| 类别 | 处理 | 是否计入“上下文相关连续失败” |
|------|------|---------------------------|
| Provider 超时/限流 | 退避或切模型，确认没有未知副作用后再重试 | 否 |
| 工具参数错误 | 原 Task Session 纠正 | 默认否 |
| 外部工具结果未知 | 停止自动重试，核查副作用 | 否 |
| 权限拒绝 / 用户取消 | 阻塞待授权 / 取消 | 否 |
| 输出不合目标 / 持续错误推理 | 原 Session 先继续；依据可核查验收记录分类 | **仅确认属于上下文问题时** |
| 无法分类 / 仅 `NEEDS_RECONCILIATION` | 待核查，不推断为上下文污染 | 否 |

同一任务累计**连续 3 次已确认**上下文相关失败后才允许自动换 generation，
默认最多自动换 1 次；两个阈值均可配置，写入每次切换的触发原因和配置快照。
未具备可靠分类器前只记录类别并交人工决定，不能用“没有成功工具调用”直接判定
上下文污染。新 Session 只交接经核实的任务目标、约束、成果、Workspace 状态及
外部副作用摘要，不继承失败推理链；同一任务的 effect ledger 保持连续。
当前容器是 Agent 粒度，generation 换代不代表容器重建；未来 Task 级 Workspace
及容器隔离需另做决策。对于 `agent`/`room` 会话，一个 Job 的失败不触发整体换代。

**第一阶段即记录来源**：每次房间 Run 必须在 DB 记入 `room_id`、当时的 `room_key`
及消息范围/游标，并在 Pi 会话里记录对应的 Run/scope 标记；标记机制须先用 SDK
验证，确保与自动压缩/重启恢复兼容。
仅有 Pi JSONL 中混合的原文，事后无法可靠按房间拆分。第二阶段把 Agent 全局会话
只读归档、新建 `(agent,room_key)` 会话；只交接经授权的该房间摘要与现有记忆服务
许可共享的内容，不自动复制旧全局 Session。压缩已丢失来源或缺少 scope 标记的
历史，明确标为**无法自动迁移**，由用户选择重建或人工交接。

### 11.5 配置变化、数据保护与验收门槛

Pi 当前每 Run 创建 `AgentSession` 并在结束时 `dispose()`，没有热对象复用；P0.5
不先造 LRU。若后续引入热缓存，每次获取前必须比较权限/工具集/模型及系统提示
的 `config_version`，变化后释放热对象并用当前授权清单重建；所有工具执行时仍由
Python 再次授权，历史中出现过工具不代表现在仍有权。权限边界重大变化可归档
旧 Session，而不是把高权限上下文原样复制进新会话。

Pi JSONL、事件负载、工具回执可能包含私有对话、路径与命令输出：禁止写入模型
凭据、前端响应只给授权范围的数据；备份需同时覆盖 SQLite、索引与 Pi JSONL，
恢复时核对文件/DB 映射，损坏或缺失则待核查而非悄悄创建空 Session。`sessions.index.json`
迁入 DB 的阶段采用可重复核对的双读/单写切换方案；切换完成前不删除原索引，
需对并发创建、空 JSONL（首次写入前尚不存在）及部分写入做故障注入验证。

实施前的验收清单：同 Agent 双房间保持当前语义、同任务跨 job/attempt 复用、不同
任务隔离；重复认领只能有一条 Agent 有效租约；崩溃后未知副作用不重放；事件
断线补齐与缺口告警；Node/Python 重启保留会话与账本；权限收紧后无旧工具可用；
连续三次合格失败最多换一代，超时/取消/未知结果不换；第二阶段迁移不跨房间泄漏。
这些用例未通过前不得将本节状态改为 current。

落地前还需评审核对：`room_key` 在重命名/删除重建后的身份语义、Pi SDK 自定义
scope 标记在压缩后的保留方式、SQLite 事务与外部工具效果的协调边界。三项
核验结果要进入迁移与故障演练用例，不凭文档推定 SDK/数据库已经保证它们。
