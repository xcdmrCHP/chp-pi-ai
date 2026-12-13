# 工程架构文档

> 状态：current（当前实现事实；与代码不一致时以代码为准）

> 版本：0.1.0  
> 更新时间：2025-07

---

## 1. 项目概览

本项目面向单人程序员：一人拥有本地或自托管实例，组织多个 AI Agent 协作完成开发任务；Team、Dept 与成员指 Agent 组织，不是人类账号或租户。系统提供 Web 前端、RESTful API 后端与 TUI 三种交互方式。

### 目录结构（顶层）

```
agent_team/
├── src/           # 后端 Python 源码
├── frontend/      # 前端 Vue3 源码
├── tui/           # 终端 UI（Textual）
├── tests/         # 测试代码
├── data/          # 运行时数据（SQLite DB）
├── run/           # PID 文件等运行时文件
├── docs/          # 文档
└── config/        # 配置文件（role_templates / teams 等）
```

---

## 2. 技术栈

| 层次 | 技术 |
|---|---|
| 后端框架 | Python + Tornado（asyncio 驱动） |
| LLM 调用 | LiteLLM 统一封装（支持 OpenAI / Anthropic / Google / DeepSeek） |
| ORM / 数据库 | Peewee + SQLite（`data/data.db`） |
| 前端 | Vue3 + TypeScript + Vite |
| TUI | Textual |
| 配置校验 | Pydantic v2（`AppConfig / SettingConfig / LlmServiceConfig` 等） |

---

## 3. 后端源码结构（`src/`）

```
src/
├── backend_main.py         # 启动入口（4 阶段启动流程）
├── desktopEntry.py         # Tauri 桌面 sidecar 入口
├── route.py                # Tornado 路由注册
├── constants.py            # 全局枚举定义
├── db.py                   # 数据库连接管理
├── exception.py            # 自定义异常
├── version.py              # 版本号
│
├── controller/             # HTTP 请求处理层（Tornado Handler）
│   ├── baseController.py       # 基类：鉴权、来源检查、统一响应
│   ├── agentController.py
│   ├── roomController.py
│   ├── teamController.py
│   ├── deptController.py
│   ├── roleTemplateController.py
│   ├── configController.py
│   ├── settingController.py
│   ├── activityController.py
│   ├── taskController.py            # 协作任务详情与事件时间线
│   ├── superviseController.py       # 监督指令
│   ├── reconciliationController.py  # Run/job 待核查人工解除
│   ├── runDiagnosticsController.py  # 运行诊断只读接口（/runs/*）
│   ├── taskEffectController.py      # 任务效果读取与人工核查
│   ├── piInternalToolsController.py # Pi Runtime 内部工具回调
│   ├── initController.py / systemController.py / thirdPartyController.py
│   └── wsController.py     # WebSocket 事件推送（固定主题 + 显式运行订阅）
│
├── service/                # 业务逻辑层
│   ├── messageBus.py           # 发布/订阅事件总线
│   ├── ormService.py           # ORM 初始化与数据库管理
│   ├── persistenceService.py   # 持久化状态恢复
│   ├── schedulerService.py     # 调度器（驱动房间轮次推进）
│   ├── taskService.py          # 协作任务状态机与事件
│   ├── taskEffectService.py    # 任务效果身份、认领与 UNKNOWN 阻断
│   ├── taskRunService.py       # 运行认领（租约 + 记录）、结算与待核查闸门
│   ├── piRuntimeService.py     # Node Runtime 进程生命周期
│   ├── piSessionService.py     # 会话申请与 DB 镜像记录
│   ├── piToolBridgeService.py  # 工具回调：所有权校验、幂等回执、执行
│   ├── piRunEventService.py    # 运行事件采集（拉取、落库、终态后 ack）
│   ├── piRunEventQueryService.py # 事件白名单投影与分页查询
│   ├── containerExecService.py # 受控 Docker 容器的命令/文件执行
│   ├── memoryService.py / skillService.py / exportService.py / updateService.py
│   ├── serviceUtil.py / deptService.py / presetService.py / roleTemplateService.py
│   │
│   ├── agentService/           # Agent 核心模块
│   │   ├── core.py                 # Agent 生命周期管理
│   │   ├── agent.py                # Agent 运行时实例
│   │   ├── agentTurnRunner.py      # Turn 内部逻辑（推理 + 工具调用编排）
│   │   ├── jobConsumer.py     # 任务消费者（含待核查闸门）
│   │   ├── agentHistoryStore.py    # 对话历史管理
│   │   ├── compact.py              # Token 预算 & 上下文压缩
│   │   ├── promptBuilder.py        # Prompt 构建
│   │   ├── toolRegistry.py         # 工具注册与执行
│   │   └── driver/                 # 驱动层（已收敛为 Pi）
│   │       ├── base.py                 # 驱动接口协议（AgentDriverHost）
│   │       ├── factory.py              # 驱动工厂（只产出 Pi）
│   │       ├── piDriver.py             # Pi Runtime 驱动（循环在 Node 侧）
│   │       └── piRuntimeClient.py      # Runtime HTTP 客户端
│   │
│   ├── funcToolService/        # 工具注册与执行服务
│   ├── roomService/            # 房间与工具调用上下文
│   ├── containerService/       # 容器沙箱管理
│   ├── llmService/             # LLM 服务管理（LiteLLM 封装）
│   └── thirdPartyService/      # 第三方检索服务
│
├── model/
│   ├── dbModel/                # Peewee ORM 模型
│   │   ├── gtAgent.py              # Agent 表
│   │   ├── gtRoom.py               # 聊天室表
│   │   ├── gtTeam.py               # 团队表
│   │   ├── gtDept.py               # 部门表
│   │   ├── gtRoleTemplate.py       # 角色模板表
│   │   ├── gtRoomMessage.py        # 消息表
│   │   ├── gtAgentHistory.py       # Agent 对话历史表
│   │   ├── gtScheduleJob.py        # 调度任务队列（schedule_jobs）
│   │   ├── gtAgentTask.py / gtAgentTaskEvent.py  # 协作任务与事件时间线
│   │   ├── gtAgentActivity.py      # Agent 活动记录表
│   │   ├── gtAgentMemory.py / gtAgentContainer.py
│   │   ├── gtPiSession.py          # 会话映射镜像
│   │   ├── gtTaskRun.py / gtTaskAttempt.py / gtAgentRunLease.py
│   │   ├── gtToolInvocation.py / gtTaskEffect.py / gtRunEvent.py
│   │   ├── gtSystemConfig.py       # 系统配置表
│   │   └── historyUsage.py         # Token 用量记录
│   │
│   └── coreModel/              # 运行时数据模型（非持久化）
│       ├── gtCoreChatModel.py      # 聊天消息 / 对话上下文
│       ├── gtCoreWebModel.py       # Web 层数据模型
│       └── gtCoreAgentEvent.py     # Agent 事件模型
│
├── dal/db/                     # 数据访问层（各 Manager）
│
└── util/                       # 工具函数
    ├── configTypes.py          # Pydantic 配置模型
    ├── configUtil.py           # 配置加载
    ├── llmApiUtil.py           # LLM API 工具函数
    ├── asyncUtil.py            # 异步工具
    ├── logUtil.py              # 日志初始化
    └── assertUtil.py           # 断言工具
```

---

## 4. 启动流程（`backend_main.py`，4 阶段）

```
阶段 1 / 基础 Service 启动
  messageBus → llmService → funcToolService → ormService
  → persistenceService → agentService → roomService
  → schedulerService → presetService

阶段 2 / 导入配置
  presetService.import_from_app_config()
  （导入 RoleTemplate / Team / Dept / Room 预设）

阶段 3 / 构建运行时
  agentService.load_all_team()      # 加载所有团队成员
  roomService.load_rooms_from_db()  # 从数据库恢复聊天室

阶段 4 / 恢复持久化状态
  agentService.restore_state()
  roomService.restore_state()
  schedulerService.start_scheduling()  # 开始调度
```

启动完成后，Tornado HTTP Server 在 `0.0.0.0:{port}`（默认 8180）监听。

---

## 5. 核心模块说明

### 5.1 事件总线（`messageBus`）

采用**发布/订阅**模式，所有跨模块通信通过 `MessageBusTopic` 枚举主题解耦。

| 主题 | 触发时机 |
|---|---|
| `ROOM_MSG_ADDED` | 房间新增消息 |
| `ROOM_STATUS_CHANGED` | 房间状态/发言人变更 |
| `AGENT_STATUS_CHANGED` | Agent 忙闲状态变更 |
| `AGENT_ACTIVITY_CHANGED` | Agent 活动记录变更 |

回调统一在 asyncio 事件循环中异步调度，避免慢订阅者阻塞发布链路。

### 5.2 聊天室（`roomService.ChatRoom`）

- 维护消息历史、参与者列表、每个 Agent 的消息读取进度
- 支持两种房间类型：`PRIVATE`（1v1 Human+Agent）和 `GROUP`（多 Agent 自治群聊）
- 轮次调度：`_turn_pos` 指针轮询参与者列表，`_turn_count` 记录完整轮次数
- 房间状态：`INIT → SCHEDULING → IDLE`

### 5.3 Agent Turn 执行（`agentTurnRunner.AgentTurnRunner`）

每次 Agent 发言对应一个 Turn，执行流程：

```
1. 同步房间新消息到 Agent 历史
2. 构建 Prompt（system prompt + 对话历史）
3. 调用 LLM Driver 推理
4. 解析工具调用 → 执行工具 → 将结果追加历史
5. 重复 3-4（host loop）直至 LLM 不再调用工具或达到重试上限
6. 将最终回复发送到房间
```

### 5.4 LLM 驱动层（`agentService/driver/`）

**Pi-only**：只剩 `PI` 一个驱动。

| 驱动类型 | 说明 | 循环归属 | 运行中插话 |
|---|---|---|---|
| `PI` | Pi Agent Runtime（Node sidecar，默认关闭） | **Node** | 暂不支持（如实降级） |

历史上并存过 `NATIVE` / `CLAUDE_SDK` / `TSP` 三套驱动（各自维护推理循环与工具桥），
已删除；存量记录由迁移 0022 归一为 `PI`，`build_agent_driver` 收到旧值会直接抛错。

`AgentTurnRunner` 仍保留 host 循环代码：房间消息同步、工具编排、上下文压缩等业务逻辑
仍在它里面，只是不再有生产驱动走这条路径（Pi 的循环在 Node）。
测试用 `tests/support/host_loop_driver.py` 驱动它，保持这些逻辑的回归覆盖。

「循环归属」由 `host_managed_turn_loop` 表达（`PI` 为 `False`）；
「运行中插话」由独立的 `supports_steer` 表达，两者**不能**互相推导。
`PI` 的 `supports_steer` 当前为 `False`：加急注入链路未接线，消息按普通消息降级并附说明。
接入预留见 `.docs/design/2026-11-16-pi-runtime-integration/step4_contract.md` §11。

**容器执行**（受控工具模式）：Pi 的命令执行与文件读写由 `containerExecService` 代理到
一个受控 Docker 容器（`container_bash` / `container_read_file` / `container_write_file` /
`container_list_dir`），挂载 Agent 私有目录（可写）与团队共享目录（只读）。
默认关闭（`setting.agent_container`），默认不出网，限 1 核 / 2G / 256 进程，以 uid 1000 运行。

「切换执行环境」这类入口（`enter_container` / `exit_to_host`）在 Pi 驱动上仍抛
`driver_not_support_container`：执行环境由执行容器固定承载，没有"在各种容器间切换"的概念。

### 5.5 上下文压缩（`compact.py`）

当对话历史 Token 数接近模型上下文窗口阈值时自动触发：

- 阈值由 `LlmServiceConfig.compact_trigger_ratio`（默认 0.85）控制
- 调用 LLM 对历史进行摘要压缩，保留关键信息
- 支持多种模型的上下文窗口长度内置默认值（可通过配置覆盖）

### 5.6 配置系统（`util/configTypes.py`）

使用 Pydantic v2 进行配置校验，主要配置模型层次：

```
AppConfig
├── setting: SettingConfig
│   ├── llm_services: List[LlmServiceConfig]   # LLM 服务列表
│   ├── persistence: PersistenceConfig          # 持久化配置
│   └── workspace_root: str                     # 工作区根目录
├── role_templates: List[RoleTemplateConfig]    # 角色模板
└── teams: List[TeamConfig]                     # 团队配置
    ├── agents: List[AgentConfig]
    ├── dept_tree: DeptNodeConfig               # 部门树（递归）
    └── preset_rooms: List[TeamRoomConfig]
```

---

## 6. API 路由（`route.py`）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET/POST | `/config/frontend.json` | 前端配置 |
| GET/POST | `/config/*.json` | 设置页：语言、LLM 测试、Skills/Tools 清单、第三方检索配置 |
| GET | `/system/status.json`、`/system/check_update.json` | 系统状态与更新检查 |
| POST | `/system/schedule/resume.json`、`/system/database/backup.json` | 恢复调度、数据库备份 |
| GET/POST | `/config/quick_init.json` | 快速初始化引导 |
| GET | `/role_templates/list.json` | 角色模板列表 |
| POST | `/role_templates/create.json` | 创建角色模板 |
| GET/PUT/DELETE | `/role_templates/{name}.json` | 角色模板详情/修改/删除 |
| GET | `/agents/list.json` | Agent 列表 |
| GET | `/agents/{id}.json` | Agent 详情 |
| POST | `/agents/{id}/resume.json`、`/stop.json`、`/compact.json`、`/supervise.json` | 恢复、停止、压缩、监督指令 |
| GET | `/agents/{id}/tasks.json`、`/teams/{id}/tasks.json` | 协作任务列表 |
| GET | `/teams/{id}/agents/{name}.json` | 团队 Agent 详情 |
| GET | `/rooms/list.json`、`/rooms/last_messages.json` | 房间列表与最近消息 |
| GET/POST | `/rooms/{id}/messages/list.json` | 房间消息列表/发送 |
| WS | `/ws/events.json` | WebSocket 实时事件推送 |
| GET | `/teams/list.json` | 团队列表 |
| POST | `/teams/create.json` | 创建团队 |
| GET/PUT/DELETE | `/teams/{id}.json` | 团队详情/修改/删除 |
| GET/POST | `/teams/{id}/rooms/*.json` | 团队房间的增删改查与成员配置 |
| GET/PUT | `/teams/{id}/dept_tree.json` | 部门树查询/更新 |
| GET | `/tasks/{id}.json` | 协作任务详情（含依赖摘要与时间线首屏） |
| GET | `/tasks/{id}/events.json` | 任务事件时间线（游标分页） |
| GET | `/tasks/{id}/effects.json` | 任务效果账本（跨 Run 状态流转身份） |
| PUT | `/tasks/{id}/binding.json` | 设置或清除任务的项目/仓库绑定（不写状态事件） |
| GET/POST | `/projects/list.json`、`/projects/create.json` | 项目列表（含仓库数量）与创建 |
| GET/PUT/DELETE | `/projects/{id}.json` | 项目详情、更新、删除（有绑定任务时拒绝删除） |
| GET/POST | `/projects/{id}/repositories/list.json`、`/create.json` | 项目下仓库列表与登记 |
| PUT/DELETE | `/projects/{id}/repositories/{repo_id}.json` | 仓库更新与删除（被任务引用时拒绝） |
| GET/DELETE | `/tasks/{id}/worktree.json` | 查看任务 worktree；仅终态任务可清理 |
| GET | `/tasks/{id}/diff.json` | 任务分支相对集成基线的 diff（审查用，只读） |
| POST | `/integration/batches/create.json` | 执行本地集成（单任务或批次；需 `integration.enabled`） |
| POST | `/tasks/{id}/review.json` | 人类操作者审批 REVIEWING 任务（通过→DONE，打回→IN_PROGRESS） |
| GET | `/integration/batches/{id}.json` | 集成批次详情（含逐仓库条目） |
| POST | `/integration/batches/{id}/rollback.json` | 回滚批次（只重置集成分支到 baseline） |
| GET | `/projects/{id}/integration/batches.json` | 项目最近的集成批次 |
| GET/POST | `/projects/{id}/documents.json`、`/documents/create.json` | 项目文档列表与新建（同时产生第 1 版） |
| GET/DELETE | `/documents/{id}.json` | 文档详情（`?version=N` 读历史版本）与删除 |
| POST | `/documents/{id}/versions/create.json` | 保存为新版本（不覆盖历史） |
| POST | `/task_effects/{id}/resolution.json` | 对 UNKNOWN 效果写出人工核查结论 |
| POST | `/schedule_jobs/{id}/reconciliation.json` | 人工解除 Run/job 待核查（两种语义） |
| GET | `/runs/list.json` | 运行列表（按 id 倒序，有界分页，支持 team/agent/job 过滤） |
| GET | `/runs/{run_id}.json` | 运行详情（白名单字段） |
| GET | `/runs/{run_id}/events.json` | 运行事件分页（白名单投影，完整性恒 `unknown`） |
| GET | `/activities.json` | 全局活动记录 |
| GET | `/agents/{id}/activities.json?exclude=TYPE` | Agent 活动记录，支持重复 `exclude` 参数排除指定类型（如 `?exclude=AGENT_STATE`） |
| POST | `/internal/v1/tools/schema` | **内部**：给 Pi Runtime 下发本次运行的工具清单 |
| POST | `/internal/v1/tools/execute` | **内部**：Pi Runtime 回调执行单次工具 |

`/internal/v1/*` 两个接口只服务本机 Node 进程：校验来源必须是回环地址 + 内部 token，
浏览器与外部网络不可用。它们不出现在前端 API 清单里，也不参与 CORS 白名单。

---

## 7. 前端（`frontend/`）

基于 **Vue3 + TypeScript + Vite** 构建的单页应用（SPA）。

### 页面结构

| 页面 | 文件 | 说明 |
|---|---|---|
| 控制台 | `ConsolePage.vue` | 主聊天界面 |
| 设置 | `SettingsPage.vue` | 系统设置 |
| 团队创建 | `TeamCreatePage.vue` | 创建/配置团队 |
| 团队详情 | `TeamDetailPage.vue` | 团队详情与管理 |
| 运行诊断列表 | `RunDiagnosticsPage.vue` | 最近运行、待核查筛选、分页 |
| 运行诊断详情 | `RunDetailPage.vue` | 运行终态、脱敏事件时间线、待核查核查表单 |

### 关键模块

- `api.ts`：封装所有后端 API 调用
- `teamStore.ts`：团队状态管理（Pinia/Reactive）
- `realtime/`：WebSocket 实时事件处理
- `composables/`：Vue Composable 函数
- `router.ts`：Vue Router 路由配置

---

## 8. 数据模型（`model/dbModel/`）

| 模型 | 表 | 说明 |
|---|---|---|
| `GtAgent` | gt_agent | Agent 配置与状态 |
| `GtRoom` | gt_room | 聊天室配置 |
| `GtTeam` | gt_team | 团队配置 |
| `GtDept` | gt_dept | 部门树节点 |
| `GtRoleTemplate` | gt_role_template | 角色模板 |
| `GtRoomMessage` | gt_room_message | 聊天消息记录 |
| `GtAgentHistory` | gt_agent_history | 宿主侧 turn 记录（Pi 模式下完整对话在 JSONL，不在这里） |
| `GtScheduleJob` | schedule_jobs | 调度任务队列 |
| `GtAgentTask` | agent_tasks | 协作任务队列 |
| `GtAgentActivity` | gt_agent_activity | Agent 活动记录（推理/工具调用） |
| `GtSystemConfig` | gt_system_config | 系统配置 KV 存储 |
| `HistoryUsage` | history_usage | Token 用量记录 |
| `GtPiSession` | pi_sessions | 会话映射镜像（Node 主导，DB 跟随） |
| `GtTaskRun` | task_runs | 每次运行的记录与终态、人工核查审计 |
| `GtTaskAttempt` | task_attempts | 业务尝试层（暂无写入方） |
| `GtAgentRunLease` | agent_run_leases | Agent 级租约（认领/续期/fencing epoch） |
| `GtToolInvocation` | tool_invocations | 工具调用回执（同一 Run 内幂等） |
| `GtTaskEffect` | task_effects | 任务状态流转的跨 Run 业务身份与核查结论 |
| `GtRunEvent` | run_events | 运行事件流（按 run_id + seq 唯一） |
| `GtProject` | projects | 项目（工作台入口，root_path 为普通目录） |
| `GtRepository` | repositories | 项目下的 Git 仓库（(project_id, name) 唯一） |
| `GtTaskWorktree` | task_worktrees | 任务级 Worktree 记录（(task_id, repository_id) 唯一） |
| `GtRepositoryLock` | repository_locks | 仓库级跨进程租约锁（repository_id 主键，到期可接管） |
| `GtIntegrationBatch` / `GtIntegrationItem` | integration_batches / integration_items | 本地集成批次与逐仓库条目（baseline 为回滚锚点） |
| `GtDocument` / `GtDocumentVersion` | documents / document_versions | 项目文档与不可变版本快照（版本号文档内递增） |

所有模型基于 Peewee ORM，数据库为 SQLite（`STORAGE_ROOT/data/data.db`，开发模式即
`dev_storage_root/data/data.db`）。表结构以 `assets/migrate/` 的迁移为准，当前最新为
`0031_documents.sql`。迁移 0027 给 `teams` 与 `agent_tasks` 加了可空的 `project_id`；0028 建
`task_worktrees`；0029 建 `repository_locks`；0030 建集成分批；0031 建 `documents` 与
`document_versions`（项目文档知识，版本只增不改）。

---

## 9. 枚举常量（`constants.py`）

| 枚举 | 说明 |
|---|---|
| `LlmServiceType` | LLM 服务类型（openai-compatible / anthropic / google / deepseek） |
| `DriverType` | Agent 驱动类型（只剩 `pi`） |
| `RoomType` | 房间类型（PRIVATE / GROUP） |
| `RoomState` | 房间状态（INIT / SCHEDULING / IDLE） |
| `AgentStatus` | Agent 状态（ACTIVE / IDLE / FAILED） |
| `EmployStatus` | 在职状态（ON_BOARD / OFF_BOARD） |
| `MessageBusTopic` | 事件总线主题（含 `RUN_EVENTS_COMMITTED` / `RUN_STATE_CHANGED` 运行唤醒） |
| `TaskStatus` | 协作任务状态（TODO / PENDING / IN_PROGRESS / ON_HOLD / REVIEWING / DONE / CANCELLED） |
| `ScheduleJobType` / `ScheduleJobStatus` | 调度 job 类型与状态（PENDING / RUNNING / COMPLETED / FAILED / CANCELLED） |
| `TaskRunStatus` | 运行账本状态（QUEUED / CLAIMED / RUNNING / SETTLING / SUCCEEDED / FAILED / CANCELLED / NEEDS_RECONCILIATION） |
| `EffectStatus` | 副作用状态（PENDING / SUCCEEDED / FAILED / UNKNOWN）；UNKNOWN 阻断自动重试 |
| `WorktreeStatus` | 任务 Worktree 状态（ACTIVE / REMOVED / FAILED） |
| `ReconciliationResolution` | 待核查解除语义（`NO_EFFECT_RETRY` / `EFFECT_CONFIRMED_DONE`） |
| `AgentActivityType` | 活动类型（LLM_INFER / TOOL_CALL / COMPACT / AGENT_STATE） |
| `AgentHistoryTag` | 历史记录标签（ROOM_TURN_BEGIN / COMPACT_SUMMARY 等） |
| `TurnStepResult` | Turn 步骤执行结果 |

---

## 10. 关键数据流

```
Operator / 前端
    │  HTTP POST /rooms/{id}/messages/send.json
    ▼
roomController → roomService.send_message()
    │  messageBus.publish(ROOM_MSG_ADDED)
    ▼
schedulerService（监听 ROOM_STATUS_CHANGED）
    │  调度下一个发言 Agent
    ▼
jobConsumer → AgentTurnRunner.run()
    │  1. 构建 Prompt
    │  2. 交 Pi Runtime 执行（唯一驱动；模型对话与工具循环在 Node 侧）
    │  3. 解析工具调用 → funcToolService 执行
    │  4. 追加历史 → 继续 host loop
    │  5. 发送回复到房间
    ▼
roomService.send_message()（Agent 回复）
    │  messageBus.publish(ROOM_MSG_ADDED)
    ▼
wsController → WebSocket 推送给前端
```
