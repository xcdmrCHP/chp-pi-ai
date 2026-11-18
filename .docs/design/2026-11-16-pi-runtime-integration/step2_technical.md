# Pi Runtime 接入与平台化：技术设计

> 状态：plan（**部分已实现**）。单 Agent 的 Pi 接入已落地并在真实模型上验收；
> 平台化能力（Project / Repository / Model Pool / TaskRun / Worktree / 决策 / 知识 / 自动集成）
> 均**尚未实现**，不得当作现状引用。
>
> 已落地部分的事实以 [step4_contract.md](./step4_contract.md) 与 `.docs/current/` 为准；
> 产品目标与验收见 [step1_product.md](./step1_product.md)；任务拆解见 [step3_tasks.md](./step3_tasks.md)。

## 0. 落地状态速查

| 章节 | 内容 | 状态 |
|------|------|------|
| §1 | 所有权划分 | 已按此实现（Python 管业务，Node 管对话与工具循环） |
| §2 | 进程与目录结构 | 部分：`pi-runtime/` 与 `piDriver.py` 已存在；`resources/` 尚未创建 |
| §3 | 内部协议 | 部分：sessions / runs / events / abort / steer / tools.schema / tools.execute 已实现；`task_id`、`model_snapshot` 等字段未加 |
| §4 | 数据库结构 | **未实现**（尚无任何新表；迁移仍到 0021） |
| §5 | 状态机 | 部分：TaskRun / Approval / Integration 未实现；Run 状态已在运行时实现 |
| §6 | Workspace 与 Git | **未实现** |
| §7 | Model Pool 与资源装配 | **未实现**（模型只支持 models.json 的单 provider 引用） |
| §8 | 与现有实现的冲突决策 | 已全部落地（见 §8.1~§8.3） |
| §9 | 安全与可靠性 | 部分：回环 + 内部 token + 幂等 + 租约校验已落地；预算、备份、WAL 压测未做 |
| §10 | 已知风险 | 有效，新增风险见 step4_contract.md §10/§11/§12 |

## 1. 所有权划分（本设计的核心约束）

Pi SDK 自带完整的 Session、工具调用循环、上下文压缩与持久化。现有 Python 侧 `AgentTurnRunner` + `AgentHistoryStore` 也管这些。**两个系统同时管同一份对话历史、压缩和工具循环必然冲突**，因此先划清所有权：

| 能力 | 归属 |
|------|------|
| 团队、部门、成员、房间、群聊、任务、依赖、验收、运行排队与调度 | Python（本仓） |
| 模型对话、工具调用循环、上下文压缩、Pi Session 持久化、Skills/MCP/Extensions 运行 | Pi Runtime（Node） |
| 实时活动展示 | Web 接收 Pi 事件后渲染 |

因此数据库只保存 `agent_id → pi_session_ref` 映射与运行元数据；Pi 的事件可用于展示与审计，但**不得反向当作 Pi 的上下文来源**。

## 2. 进程与目录结构

```text
repository/
├── src/                       # Python 控制层（现有代码沿用）
│   └── service/agentService/driver/piDriver.py    # 新增：Pi 执行适配层
├── frontend/                  # 现有 Vue 3 Web
├── assets/migrate/            # 现有迁移至 0021；新增从 0022 起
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
| `POST /internal/v1/sessions` | `agent_id`, `project_id`, `cwd`, `session_mode` | `session_ref` |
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

迁移策略：按序写入 `assets/migrate/0022_*` 至 `0027_*`。先建兼容表与可空字段 → 回填历史 Team 对应 Project → 校验无丢数据 → 再逐步加强约束。**已发布版本的迁移内容不可修改**。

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

**决策**：`task_runs` 是 job 的**业务层扩展**，通过 `task_runs.job_id` 关联；租约字段加在 `task_runs` 上，消费链仍只有 `JobConsumer` 一条。不平行新建第二条消费者。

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
