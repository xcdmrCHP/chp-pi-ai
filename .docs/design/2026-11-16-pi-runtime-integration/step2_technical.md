# Pi Runtime 接入与平台化：技术设计

> 状态：plan（**部分已实现**）。单 Agent 的 Pi 接入已落地并在真实模型上验收。
> 迁移 `0023_pi_run_ledger.sql` 已建立 `task_runs`，现有业务执行链已接入 Pi Run 账本。
> 完整的项目编排与业务 Attempt 尚未实现，Project / Repository / Model Pool / Worktree / 决策 / 知识 / 自动集成仍是平台化目标。
>
> 已落地部分的事实以 [step4_contract.md](./step4_contract.md) 与 `.docs/current/` 为准。
> 产品目标与验收见 [step1_product.md](./step1_product.md)，任务拆解见 [step3_tasks.md](./step3_tasks.md)。
> §11 的 P0.5 运行账本已落地：会话镜像、Run、租约（含续期与实时所有权）、工具回执、事件、
> 任务效果与两套人工核查均已接线。具体实现以当前代码与 0023–0026 迁移为准；房间投递、
> DONE 通知的跨 Run 身份与 Session DB 权威化仍是后续计划。

## 0. 落地状态速查

| 章节 | 内容 | 状态 |
|------|------|------|
| §1 | 所有权划分 | 已按此实现（Python 管业务，Node 管对话与工具循环） |
| §2 | 进程与目录结构 | 部分：`pi-runtime/` 与 `piDriver.py` 已存在；`resources/` 尚未创建 |
| §3 | 内部协议 | 部分：sessions / runs / events / abort / steer / tools.schema / tools.execute 已实现；`task_id`、`model_snapshot` 等字段未加 |
| §4 | 早期平台化数据库蓝图 | 保留作设计参考。实际 DDL 以迁移为准，当前最新为 `0026_task_effect_identity.sql` |
| §5 | 状态机 | 部分：Pi Run 状态已接入业务账本，完整业务 Attempt、Approval 和 Integration 尚未实现 |
| §6 | Workspace 与 Git | **未实现** |
| §7 | Model Pool 与资源装配 | **未实现**（模型只支持 models.json 的单 provider 引用） |
| §8 | 与现有实现的冲突决策 | 已全部落地（见 §8.1~§8.3） |
| §9 | 安全与可靠性 | 部分：已接入回环、内部 token、工具幂等及基础租约校验。预算、备份、WAL 压测未完成 |
| §10 | 已知风险 | 有效，新增风险见 step4_contract.md §10/§11/§12 |
| §11 | P0.5 运行账本与作用域会话 | 已落地：会话镜像、Run、Agent 租约（认领/续期/实时所有权）、工具回执、事件采集与本地缓冲、终态落库后 ack、任务效果与两套人工核查解除。`task_attempts` 仍无写入方；房间投递与 Session DB 权威化未做 |

## 1. 所有权划分（本设计的核心约束）

Pi SDK 自带完整的 Session、工具调用循环、上下文压缩与持久化。现有 Python 侧 `AgentTurnRunner` + `AgentHistoryStore` 也管这些。**两个系统同时管同一份对话历史、压缩和工具循环必然冲突**，因此先划清所有权：

| 能力 | 归属 |
|------|------|
| 团队、部门、成员、房间、群聊、任务、依赖、验收、运行排队与调度 | Python（本仓） |
| 模型对话、工具调用循环、上下文压缩、Pi Session 持久化、Skills/MCP/Extensions 运行 | Pi Runtime（Node） |
| 实时活动展示 | 目标由 Web 接收并渲染 Pi 事件 |

Python 数据库已有业务作用域到 `session_ref` 的会话镜像及运行账本。Node 仍通过
`sessions.index.json` 选择 `session_ref` 并管理 Pi Session。Pi 事件可用于展示与审计，禁止反向作为 Pi 的上下文来源。

`a25e0546` 已提供事件 DAL 的 `list_page`（默认 50 条、最多 200 条）和 `piRunEventQueryService`
的安全投影，完整性标记为 `unknown`。对 Web 的 HTTP 查询接口、WebSocket 推送和 UI 均未实现。

V1 面向单人程序员，本地或自托管的单个实例由同一位程序员所有并操作。Team、Dept 和成员用于组织 Agent。
同一人负责操作、审批与诊断，V1 无需多账号、RBAC 或独立运维账号，运行诊断也无需等待多用户授权系统。
实例 token、Origin 校验和 Agent 工具权限继续保留，V1 完整开发闭环的目标与验收范围保持不变。
见 [step1_product.md](./step1_product.md) 和 [roadmap](../../plans/roadmap.md)。

## 2. 进程与目录结构

```text
repository/
├── src/                       # Python 控制层（现有代码沿用）
│   └── service/agentService/driver/piDriver.py    # 新增：Pi 执行适配层
├── frontend/                  # 现有 Vue 3 Web
├── assets/migrate/            # 当前最新为 0026_task_effect_identity.sql，后续从未占用编号开始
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

以上字段属于早期平台化蓝图。现有 DDL 以实际迁移为准，当前最新为
`assets/migrate/0026_task_effect_identity.sql`。后续迁移必须从未占用的编号开始，
先兼容旧数据再加强约束，**已发布版本的迁移内容不可修改**。P0.5 的落地状态见 §11。

## 5. 状态机

Pi Run 状态已接入 `task_runs` 账本。下表保留平台化状态机目标，其中完整业务 Attempt、Approval 和 Integration 尚未实现。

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

**决策**：Pi Driver 声明 `host_managed_turn_loop = **False**`（该属性为 True 时宿主管线会自己驱动调模型/跑工具，与 Pi 内部循环冲突，正是 §1 要避免的事），由 `run_task_turn` 把整轮交给运行时。Pi Driver 拒绝通过 `enter_container` 切换执行环境。受控的 Docker 命令与文件工具已通过 `container_*` 接入，历史 Claude SDK Driver 已删除。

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
| 工期估计 | 蓝图以 4 人 18–20 周为估算基线，实际人力会影响交付排期 | 先验证「单 Agent 经 Pi 跑通 + 看板」里程碑，再按 V1 完整开发闭环安排后续交付 |
| 自动合并到 main | 风险最高的一步 | 第一版默认目标分支为独立 `integration/*`，合并 main 需显式开启 |

## 11. P0.5：运行账本与作用域会话（部分落地，后续约束仍为计划）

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

### 11.2 数据结构与约束（已建表，部分业务接线）

基础表结构由 `assets/migrate/0023_pi_run_ledger.sql` 建立，后续调整以 0024–0026 迁移为准。模型在
`src/model/dbModel/gt{PiSession,TaskAttempt,TaskRun,AgentRunLease,ToolInvocation,TaskEffect,RunEvent}.py`。
以下进度表记录业务接线，后文未落地的字段与约束仍按设计目标解读。

| 步骤 | 内容 | 状态 |
|------|------|------|
| 1 | `pi_sessions` 双写：运行时决定会话，Python 把结果同步进账本 | **已完成** |
| 2 | 租约 + `task_runs`：认领时在同一事务里落记录，并加待核查闸门 | **已完成** |
| 3 | 工具回执迁库：`piToolBridgeService` 内存表换 DB | **已完成** |
| 4 | `run_events` 落库：Python 按游标拉取、批量写库、缺口检测 | **已完成** |
| 5 | Node 侧事件本地持久化缓冲 + Python 确认（ack） | **已完成** |
| 6 | 事件确认延后到运行终态落库之后 | **已完成** |
| 7 | 待核查的人工解除通道（含迁移 0024） | **已完成** |
| 8 | `task_effects`（任务级副作用） | **已接线**：`update_task` 的真实状态流转按 `v1:{task}:{version}:{from}->{to}` 认领，UNKNOWN 阻断该任务自动变更。房间投递与 DONE 通知留给二期 |
| 9 | `task_attempts` | **尚无业务写入方**；当前一个 job attempt 对应一个 Run，业务尝试层未独立落库 |

已接线的业务表包括 `pi_sessions`、`agent_run_leases`、`task_runs`、`tool_invocations`、`run_events`
和 `task_effects`（仅 `update_task` 状态流转；`task_attempts` 仍未接线）。
工具调用的**运行上下文**（run → agent/房间/租约）仍在进程内存，重启后未结算的调用只能靠
`tool_invocations` 的状态判断，因此需要人工核查。

`run_events` 的写入方是 Python，Node 只生成事件与分配序号：数据库保持单一写入方，
迁移与事务语义不至于分裂。实现上：运行期间每 200ms 增量拉取，结束时 `_drain()` 追平
并对照运行时的 `event_count` 给出 `complete`，不完整时记 warning。

**Node 侧已补本地持久化缓冲**（`pi-runtime/src/runs/runEventStore.ts`）：事件产生即
同步追加到 `${dataDir}/run-events/<runId>.jsonl`，落盘失败只记 stderr、**不跳过该事件**
（跳过会在 seq 上留洞）。配套三处协议：

| 接口 | 行为 |
|------|------|
| `GET /runs/{id}/events` | run 不在内存时从磁盘回放 |
| `GET /runs/{id}` | 不在内存但盘上有数据 → `200 {status:"ARCHIVED", archived:true, event_count}` |
| `POST /runs/{id}/events/ack` | Python 确认后可裁剪/删除；运行中的 run 只裁剪不删文件 |

Python 只在 `complete` 为真时才 ack；不完整时保留缓冲并记 warning。旧版运行时没有该
端点时 ack 失败降级为 warning，不影响已完成的结算。启动时清理 7 天前的缓冲。

`ARCHIVED` 必须映射成 `NEEDS_RECONCILIATION` 而不是继续轮询或当成失败：Node 重启后
已经忘了那个 run 的真实终态，它可能成功、可能失败、可能已产生副作用。按超时或失败处理
都会走向重试，而重试正是要防的事。

**确认清理的顺序被反转了**：原先 `finalize()` 里 ack（删 Node 缓冲），之后才由
`_settle()` 写运行终态。中间崩溃就会出现"缓冲已删、账本没有待核查记录"，同一个 job
被重跑，而上一轮可能已产生副作用。

现在 `finalize()` 只做停止/追平/对账，`confirm()` 才 ack，且 `confirm()` 有两个条件：
`complete` 为真 **且** 账本里该 run 已在终态（`SUCCEEDED/FAILED/CANCELLED/NEEDS_RECONCILIATION`）。
调用顺序是 `finalize()` → `_settle()` → `finally: confirm()`。

副作用是把失败模式从"重复副作用"换成"缓冲滞留"：若在写终态与 ack 之间崩溃，
Node 缓冲会留着，由 7 天清理兜底——多占一点磁盘，不会重复执行。

**待核查原来是一条死路**：闸门会永久阻止该 job，但系统里没有任何解除动作，
错误文案让人"核对后再人工重试"，却不存在这个入口。迁移 0024 给 `task_runs` 加了
`reconciliation_resolution` / `reconciliation_note` / `reconciled_by` / `reconciled_at`，
闸门条件改为"最近一次 run 是 `NEEDS_RECONCILIATION` **且未解除**"。

解除分两种语义，因为后续动作相反：

| 结论 | 后续动作 | 理由 |
|------|----------|------|
| `NO_EFFECT_RETRY` | 推进 `pi_attempt`，job 保持 FAILED 等下次触发 | 确认副作用未生效。**必须换代次**：`run_id = job-{id}-a{attempt}`，不换会命中运行时 `duplicate/ARCHIVED`，刚解开又弹回待核查 |
| `EFFECT_CONFIRMED_DONE` | job 置 `COMPLETED`，不推进代次 | 确认副作用已生效、任务就此了结，再跑就是重复执行 |

入口是 `POST /schedule_jobs/<id>/reconciliation.json`，走 `BaseHandler.prepare()` 的
既有 token 鉴权。docstring 明确写着"这是人工解除通道，调用方必须已核对副作用"，
防止被当成自动重试的捷径。

实测（真实服务）：把一条 run 置为待核查、job 置 FAILED 后调解除接口 →
四列与操作者写入账本、`pi_attempt` 从 1 变 2、重复解除被拒（`reconciliation_not_resolvable`）；
随后触发消费，生成的是 `job-130-a2`（新代次）并 `SUCCEEDED`，闸门没有再拦。

事件表刻意不继承 `DbModelBase`：基类带 `updated_at`，而事件是**不可变的**，多一个
永远不该变的列会让人误以为事件可以修改。

`task_effects` 暂不接入的理由与 `effect_key` 的所有权：工具参数相同不等于同一业务操作
（同一房间发两条相同内容的消息可能是合法的），因此 `effect_key` 必须由**产生业务意图
的服务**定义（任务通知用 `task_id + 类型 + 目标`、消息投递用预先持久的 `message_intent_id`），
`tool_invocations.effect_key` 只作为参数指纹**记录不拦截**。事先无法确定稳定身份的
工具（`container_bash`、任意写文件）不做跨 Run 去重。

第 2 步的两处实现在驱动层而不是 `JobConsumer`，理由与后果都要记明：

- 一次 Pi 运行才对应一条 `task_runs`，而会话在驱动里才确定；放在消费循环会多一层
  传下去再传回来的胶水。Agent 级串行现有实现由"每 Agent 一个消费协程"保证，
  账本租约在此之上补的是**跨进程与崩溃恢复**能力。
- 认领返回三种结论：`claimed` / `busy` / `ledger_error`。`busy` 必须**跳过执行并报错**
  （否则两个进程会同时产生副作用，租约形同虚设）；`ledger_error` 继续执行
  （没有证据表明别人在跑，双写阶段不该让数据库抖动停掉所有 Agent）。

工具回执采用两级幂等：先查进程内缓存（快），再查账本（跨进程/重启可靠）。
账本结论分四种——`started` 执行、`duplicate` 返回旧结果、`conflict`（同 id 换参数）拒绝、
`unresolved` 拒绝。`unresolved` 覆盖 `PENDING` / `UNKNOWN` / `FAILED` 三态：后两者
无法区分"已生效"与"确定失败"，当成可重试就是重复副作用的来源。

`finish` 只在 `PENDING` 上回写终态，`UNKNOWN` 不会被随后到达的成功覆盖——否则账本会
声称"确认成功"，而实际可能执行了两次。运行结束时 `finalize_run` 把仍为 `PENDING`
的调用标成 `UNKNOWN` 并记 warning。

效果键（`effect_key`）只给"做了就留下痕迹"的工具计算（发消息、容器命令、写文件），
且**只记录不拦截**：两条内容相同的消息可能是合法的，是否构成同一动作需要业务判断，
留给任务级账本与人工核查。

待核查闸门**在消费层（`JobConsumer`）执行，不在驱动里**。原因是宿主的
`AgentTurnRunner.run_task_turn` 存在早于驱动的返回路径（`TODO_TASK` 任务无需处理、
房间无新消息），放在驱动里只能挡住一部分；而那些路径同样会把 job 标成 COMPLETED，
用一次空转把"副作用未知"静默变成成功。有测试专门证明这条绕过路径存在且已被挡住。

闸门按设计用账本反查，未改动 `schedule_jobs` 状态机：认领前查该 job 最近一次
run，若为 `NEEDS_RECONCILIATION` 则拒绝并给出可操作提示。实机验证过——把一个已
`FAILED`（可认领）的 job 复位并触发调度，闸门拦住它，且未产生新的 `task_runs` 行
（即没有再次尝试可能已生效的操作）。
新增的只有会话映射：`service/piSessionService.py` 在取会话时写 `pi_sessions`，
写库失败只告警（双写阶段不该让数据库抖动升级成"Agent 不能工作"）。

换代判定在这一步就已生效：同一作用域拿到不同的 `session_ref` 时，旧行归档、
新行 `generation + 1` 并记 `parent_session_id`，**不覆盖**。实机验证过：删掉 Node 的
`sessions.index.json` 模拟索引丢失后，账本出现 1 行 ARCHIVED + 1 行 ACTIVE（parent 指向旧行），
日志给出 `会话换代` 告警。首次创建不算换代——把它也记成换代会把真正的换代淹没在噪音里。

实现时确定的几处细节（与早期草案不同，均在迁移与模型注释里写明理由）：

- `agent_run_leases` 用自增 `id` + `agent_id` 唯一索引，**不用 `agent_id` 直接当主键**：
  模型基类自带自增 `id`，两者冲突会生成不存在的列。
- `rooms.uuid` 由迁移回填存量行；**新建房间由 `gtRoomManager.save_room` 生成**，
  更新分支刻意不带该字段（改名不得改变身份）。这条链路不接上，uuid 会保持 NULL，
  而部分唯一索引不比较 NULL，等于约束无效——有集成测试锁定。
- `scope_id` 为 `NOT NULL DEFAULT ''`：Agent 级作用域用空串，NULL 会被唯一索引忽略。

| 表 | 必需字段 | 唯一约束/索引与职责 |
|----|----------|---------------------|
| `pi_sessions` | `id`, `session_ref`, `team_id`, `agent_id`, `scope_type` (`agent/task/room`), `scope_id` (TEXT，Agent 级用空串；room 级存 `rooms.uuid`), `generation` (默认 0), `parent_session_id` (可空), `status` (`ACTIVE/CANDIDATE/ARCHIVED/CORRUPTED`), `session_file`, `cwd`, `config_version`, `last_run_id`, `last_used_at` | `session_ref` 唯一；`(team_id,agent_id,scope_type,scope_id,generation)` 唯一；同一 scope 仅一条 `ACTIVE` 的部分唯一索引；`parent_session_id` 保留换代来源。候选 fork 为 `CANDIDATE`，显式提升时先归档旧 ACTIVE，再激活新记录；多候选 fork 要补 `branch_key` 或独立 lineage，不能占同一 generation |
| `task_attempts` | `id`, `task_id` (指向 `agent_tasks`), `job_id` (可空，关联触发的 job), `attempt_no`, `generation`, `session_id`, `status` (`RUNNING/SUCCEEDED/FAILED/CANCELLED/NEEDS_RECONCILIATION`), `failure_category`, `retryable`, `switch_reason` | `(task_id,attempt_no)` 唯一；按 task 与时间检索；跨 job 的尝试号只增不重置，失败分类及换代原因可审计 |
| `task_runs` | `run_id`, `job_id`, `task_attempt_id` (房间轮次可空), `agent_id`, `team_id`, `session_id`, `job_attempt_no`, `room_id` / `room_uuid` / `room_key_snapshot` / `message_range` (房间来源可空), `status`, `lease_epoch`, `model_snapshot_json`, `config_version`, `started_at`, `finished_at`, `error_category` | `run_id` 唯一且 `(job_id,job_attempt_no)` 唯一；当前一个 job attempt 最多一个 run；模型快照记录实际 Provider/Model/参数，不保存凭据；`room_uuid` 是房间身份真相，`room_key_snapshot` 仅供展示与审计 |
| `agent_run_leases` | `agent_id` (主键), `run_id`, `lease_owner`, `lease_epoch`, `lease_until` | Agent 级唯一租约实现全局串行；条件认领与 fencing token 递增必须在同一 SQLite 写事务中完成；Node 端的 session 锁只作额外防护 |
| `tool_invocations` | `id`, `run_id`, `tool_call_id`, `tool_name`, `args_hash`, `effect_status` (`PENDING/SUCCEEDED/FAILED/UNKNOWN`), `result_json`, `started_at`, `finished_at` | `(run_id,tool_call_id)` 唯一；同 ID 不同参数哈希拒绝；记录每次调用和回执，不能只靠 run 内去重防止跨代次重复副作用 |
| `task_effects` | `id`, `task_id`, `effect_key`, `first_invocation_id`, `effect_status`, `verified_at`, `reconciliation_note` | `(task_id,effect_key)` 唯一；跨 job/run/generation 的副作用账本；有风险的外部操作必须提供稳定 effect_key，认领时先核对是否已有已完成/未知效果，UNKNOWN 不自动重复 |
| `run_events` | `id`, `run_id`, `seq`, `event_type`, `payload_json`, `occurred_at`, `created_at` | `(run_id,seq)` 唯一；写库后广播；以 `(run_id,seq)` 增量补齐，禁止只依赖 Node 内存事件缓冲 |

`pi_sessions` 的 `session_file` 由 Node 管理，不由业务 ID 拼出路径；不把本地绝对路径
直接下发浏览器。`scope_id` 一律归一为字符串。

**房间作用域用不可变 UUID，不用 `room_key`，也不用裸 `room_id`**（2026-11-19 核实）：

| 候选 | 改名（房间/团队/部门） | 删除后重建同名房间 | 跨 DB 重建 | 结论 |
|------|----------------------|-------------------|-----------|------|
| `room_key`（`name@team`） | 会变 → 会话失联 | **不变 → 新房间继承旧会话（串台）** | 会变 | 不可用 |
| `room_id`（AUTOINCREMENT） | 不变 | 新值 → 正确隔离 | 可能重排 → 串台 | 单库内可用 |
| `rooms.uuid`（新增） | 不变 | 新值 → 正确隔离 | 随数据走 | **选用** |

`room_key` 最危险的失败模式是**静默串台**：房间删掉再建一个同名的，key 完全一致，
旧会话会被新房间直接继承，且没有任何报错。而 `room_id` 只在单个 db 文件内稳定，
`sessions.index.json` 比 db 活得久时仍会错位。

落地方案：给 `rooms` 加 `uuid TEXT` + 部分唯一索引（照 `teams.uuid` 的既有写法，
`idx_teams_uuid ON teams(uuid) WHERE uuid IS NOT NULL`），创建房间时生成、永不修改、
永不复用；`sessionUtil` 也已有确定性 uuid5 的先例。`room_key` 保留为展示与日志用。
这一步属于 §11.2 迁移的一部分，不单独提前改表。

Session 可以换代，业务任务身份、已完成的外部副作用和审计链不能随之重置。
`parent_session_id` 是 lineage，不等于复制旧 JSONL；不自动把跨房间的私密内容灌入新会话。

### 11.3 事务、租约与副作用恢复

租约认领、周期续期、工具执行前的实时所有权校验、按代次条件结算，以及账本不可读时的
fail-closed（认领与待核查闸门均拒绝执行）均已落地。下列条目是这些机制的完整语义说明。

1. Python 在短事务中条件认领 job、确认 Agent 无有效租约、分配新的 `lease_epoch`
   与 run/attempt 记录，提交后才向 Node 启动 run。`agent_run_leases` 是跨进程互斥，
   当前每 Agent 一个 `JobConsumer` 仍保持。租约过期不等于旧 Worker 已停止，所有工具
   回调与结算须检查**当前租约持有人 + epoch + 未过期**；续租及接管都用 DB 时间与
   条件更新。

事务能力已核实（2026-11-19），不需要改 `db.py`：

- 业务事务唯一入口是 `src/model/dbModel/base.py` 的 `atomic()`，根事务发的是
  **`BEGIN IMMEDIATE`**（`ormService.py`），嵌套走 SAVEPOINT；块内所有查询复用同一
  连接（ContextVar），因此"条件 UPDATE → 查 rowcount → 提升 epoch → INSERT run"
  确实在同一事务里。
- 条件更新原语已有：`gtScheduleJobManager.transition_job_status` 用 UPDATE 的
  rowcount 判胜。它在 `atomic()` 外是裸 autocommit + 再次 SELECT，**入账本时必须
  包进事务**，否则是 TOCTOU。
- `busy_timeout` 实际为 30s（经 `sqlite3.connect(timeout=30)`）；peewee 的 `timeout`/
  `pragmas` 参数在异步路径上是死参数。**锁超时后异常直传调用方，全仓库没有退避重试**。
- 待补的四个小口子：`atomic()` 不返回值（认领结果只能靠 nonlocal 带出）；无锁超时
  重试；无 DB 时间表达式封装（租约过期不能用进程时钟）；未用 RETURNING（认领后要再
  SELECT，事务内安全）。
- **迁移执行器没有文件级原子性**：`src/db.py` 用 `conn.executescript(sql)`，而
  `executescript` 会先隐式提交挂起事务，多语句迁移"半截失败"是可能的，只靠
  `IF NOT EXISTS` 与本仓库的"可忽略错误"规则兜住。含 `ALTER` + 回填的账本迁移需
  单独处理（拆成单语句或改执行器），不能假设一个 .sql 文件是原子的。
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

   现有代码已给出该范式，直接照抄 `containerService/core.py` 的容器创建：
   事务内落预记录（含空占位字段）→ 提交后执行 docker → 成功回写 → 失败走
   best-effort 补偿并允许"需人工检查"。**不要**把 docker/HTTP 塞进 `atomic()`：
   `BEGIN IMMEDIATE` 会把全库写锁持有到外部调用返回，200ms 慢事务告警会立刻刷屏，
   且 `busy_timeout` 到期后所有写者一起失败。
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

当前 `NEEDS_RECONCILIATION` 的 job 仍可记为 `FAILED`。虽然 `FAILED` 在调度可认领集合内，
消费层会拦截尚未解除待核查的 job。人工确认可重试后，由 §11.2 的解除入口显式推进 `pi_attempt`。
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
及消息范围/游标，并在 Pi 会话里记录对应的 Run/scope 标记。

该标记机制已实测（2026-11-19，SDK 1.5.2，无需真实模型）：用 `appendCustomEntry`
写入 `chp.scope` 标记，再 `appendCompaction` 模拟压缩、`SessionManager.open` 重开：

| 断言 | 结果 |
|------|------|
| 压缩后标记仍保留 | 2/2 条 |
| 标记可读出房间归属 | `alpha@t1,beta@t1` |
| 压缩不物理删除历史消息 | 4 条仍全在 |
| 标记不进入模型上下文 | 投影里只有 `compaction`/`message` |
| 条目顺序保留可切分边界 | `scope:alpha > message > message > scope:beta > ...` |

关键依据：SDK 明确"Plain custom entries are display/state entries and do not
participate in context"，且压缩是"追加一条 compaction 条目"而非删除旧条目——
所以标记既不污染 prompt，也不会被压缩抹掉。这四条断言已固化进
`pi-runtime/scripts/smoke.mjs`，SDK 升级破坏该行为会立刻失败。

仅有 Pi JSONL 中混合的原文，事后无法可靠按房间拆分。第二阶段把 Agent 全局会话
只读归档、新建 `(agent, room uuid)` 会话；只交接经授权的该房间摘要与现有记忆服务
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

三项前置核验已于 2026-11-19 完成，结论已并入上文：房间标识改用 `rooms.uuid`
（`room_key` 会在删建同名房间时静默串台）；作用域标记经实测在压缩后保留且不进入
上下文，并有常驻回归测试；事务能力已足够（`atomic()` 已是 `BEGIN IMMEDIATE`），
但需注意 `atomic()` 不返回值、无锁超时重试、迁移执行器无文件级原子性。
新的前置未决项：`rooms.uuid` 需随 preset 导入导出一起持久化，否则换环境后仍会
失配；preset 的序列化字段需在迁移时一并补。
