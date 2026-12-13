# chp-pi-ai 产品路线图与历史研发里程碑

> 状态：plan（产品目标、实施顺序及历史里程碑；未完成条目不得当作当前能力）。

## 当前产品：chp-pi-ai 首个可用产品版本

产品面向**单人程序员**，一人拥有本地或自托管实例，使用多个 Agent 完成软件开发。Team、Dept、成员均为 Agent 组织；不建设多账号、RBAC、人类团队管理或独立运维账号。实例认证、回环/Origin、Agent 工具权限、危险操作审批继续保留；用户本人负责操作、裁决、诊断和恢复。

本节的“产品 V1”与下文历史 **V1 双 Agent 单房间**、**V29 Pi 接入研发里程碑**、`src/version.py` 软件版本号分别管理，不改软件版本、不表示已发布。范围与验收见[产品蓝图](../design/2026-11-16-pi-runtime-integration/step1_product.md)，工单映射见[开发任务表](../design/2026-11-16-pi-runtime-integration/step3_tasks.md)。

### 产品 V1 必需闭环

真实两仓库需求从自然语言输入、版本化计划与拆解，经过 **2 Worker 独立 Worktree 并行编码、测试与审查、本地集成**。同时具备单人决策审批、项目文档知识版本、实际模型/Token/费用与预算、4 Agent 负载稳定、未知副作用核查、脏工作区保护和备份恢复。

默认本地集成目标是 `integration/*`，修改 `main` 须明确授权，push 单独授权。首期以**本地 Web** 验收，不新增面向用户的 CLI，不将停机运维命令当成恢复产品入口；现有 Docker、TUI、桌面运行或构建形态不等于每个平台都已达到 V1 发布条件。

### 当前基础与差距（基线 e6a2d941）

| 范围 | 已实现基础 | 产品 V1 剩余 |
|------|------------|--------------|
| 执行 | Pi-only、Session JSONL、受控 Docker 工具与 Python 业务调度 | 最终目标环境的完整开发任务验收；业务 steer 仍延期 |
| 运行账本 | `pi_sessions` 镜像、Agent 租约（认领/续期/实时所有权）、Run、工具回执、事件、任务效果与两套人工核查审计 | `task_attempts` 仍无业务写入方；房间投递/DONE 通知的跨 Run 身份留给二期 |
| 诊断 | `a25e0546` 安全分页查询；已接 HTTP 查询接口、WS 显式订阅与补读、Vue「运行诊断」页与待核查人工核查表单 | 采集完整性摘要尚未持久化，`completeness_status` 仍恒为 `unknown`；生产压测下的订阅/队列配额未验证 |
| 所有权与失败安全 | 租约认领/续期/实时校验、按代次条件结算；认领与待核查闸门在账本不可读时失败闭合 | 目标环境的故障注入演练（DB 抖动、接管、慢续期）与压测 |
| Session 恢复 | Node 选择、Python 镜像，普通轮次 Agent 级、任务 Agent×Task 复用 | DB 权威恢复尚未做；当前单实例索引与 JSONL 一起保全，验证索引/文件缺失场景。房间级隔离另按阶段迁移 |
| 项目开发 | Project/Repository 与任务绑定（0027）；任务在独立 Worktree 执行（0028，含临时容器）；跨进程仓库锁（0029）；集成批次与回滚（0030）；审查 Diff 与人工审批、项目页/任务绑定/审查/批次界面 | 自动化测试门禁、AI 冲突解决、带真实提交的端到端演练 |
| 决策与知识 | 项目文档知识已实现（版本只增不改）；版本化计划与结构化决策未做 | 版本化计划、单人决策审批；文档知识已有，但 Agent 私有 memory/Skills 仍不等于项目知识库 |
| 模型成本 | Pi 配置和部分活动信息 | 模型选择与实际用量快照、项目/任务/Agent/模型成本归因、预算暂停 |

已通过的历史局部或全量测试只说明对应版本和场景，不代表最新 V1 全流程已验收。本轮定位修订不运行或宣称新的代码测试。

### 实施顺序

| 顺序 | 交付批次 | 完成证据 |
|------|----------|----------|
| 1 | 运行诊断 HTTP/WS/Vue 与单人可操作核查（已实现，待目标环境验收） | 沿用单实例访问控制；可查看已提交事件、正确终态与未知完整性，断线补齐；用户可完成核查而无需第二账号 |
| 2 | 任务效果身份与所有权可靠性（已实现，待故障演练） | 已接 `status_version` 契约、效果认领/阻断/核查与所有权校验；剩余是目标环境故障验证 |
| 3 | Project/Repository、Worktree、审查与本地集成（3-A/3-B/3-C 已完成到集成引擎、回滚与前端审查/批次页；AI 冲突解决未做） | 真实两个仓库与双 Worker，保护用户脏工作区，集成失败或 PARTIAL 保留可恢复证据 |
| 4 | 单人计划/决策、文档知识版本、模型/成本/预算（文档知识已完成；计划/决策/成本未做） | 计划可修改追溯，审批只恢复受影响任务，知识版本不丢，预算耗尽暂停 |
| 5 | 端到端、恢复与发布验收 | 4 Agent 负载、浏览器/Node/Python 故障、安装升级、备份恢复及真实需求到本地集成全部通过 |

上述顺序按依赖增量实施：第 3 批项目元数据、第 4 批模型与计划可提前设计；预算须在最终并发验收前接通。会话 DB 权威化是关闭恢复缺口的专项方案，需单独切换/回滚验证，不因已有镜像而标完成。`status_version` 必填形式、任务效果核查入口等具体契约仍需设计，不把旧提案视为已批准。

在线策略学习、自动 Skill 发布、完整 Experience Learning、完整扩展市场和业务 steer 不作为本地 Web 产品 V1 前置；多账号与人类团队管理不在产品范围。

---

## 历史项目概述与研发里程碑

以下保留原聊天系统的研发沿革。历史“多租户”等名称描述当时的 Agent 数据分组设计，不表示现在要建设人类多账号产品；其目标和阶段编号不能替代上方产品 V1 的定义。

历史起点是支持多个 AI Agent 互相聊天的演示系统，每个 Agent 通过配置定义角色和性格，在多个聊天室中通信。早期条目主要描述后端演进；当前产品 V1 同时覆盖 Web 工作台和完整开发闭环。

---

## 历史版本概览

### V1: 双 Agent 单房间

实现最简单的多 Agent 聊天场景，验证核心概念：

- 固定两个 Agent（Alice 和 Bob），每个通过配置文件定义
- 在单个聊天室中轮流对话
- 使用 asyncio 实现基础调度机制
- 固定轮次后自动结束对话
- 验证 Agent 能表现出配置的性格特征

### V2: 多 Agent 单房间

扩展 V1，验证架构的可扩展性：

- 支持从配置文件动态加载任意数量的 Agent（3+ 个）
- 实现基于 asyncio 的消息队列机制
- 在单个聊天室内，多个 Agent 轮流对话
- 验证调度器能正确处理多个 Agent 的并发请求

### V3: 多 Agent 多房间

扩展 V2，支持更复杂的场景：

- 支持创建多个独立的聊天室
- Agent 可以选择加入不同的聊天室
- Agent 可以同时在多个聊天室中活跃
- 消息正确路由到对应的聊天室
- Agent 能感知聊天室内的其他参与者
- 各聊天室之间数据完全隔离：同名 Agent 在不同房间是独立实例，各自只感知本房间的消息历史

### V3.1: 跨房间上下文感知

扩展 V3，打破房间数据隔离：

- 同时参与多个房间的 Agent 能感知其他房间的消息历史
- Agent 可在当前房间发言时引用其他房间的话题内容
- 支持通过配置开关控制是否启用跨房间感知
- 各房间的发言规则和并发调度机制保持不变

### V3.2: 以 Agent 为中心的事件驱动调度

重构调度模型，从房间视角改为 Agent 视角：

- 每个 Agent 持有独立的事件队列，被动接收来自各房间的新消息事件
- 调度器并发启动所有 Agent 的事件循环，不再控制发言顺序
- Agent 主动消费事件队列，自行决定何时在哪个房间发言
- 跨房间上下文感知能力保留（同 V3.1）
- 发言顺序由事件到达顺序自然决定，更贴近真实的异步通信模型

### V3.3: 自动化测试 (已完成)

引入单元测试与集成测试，为后续功能开发提供质量保障：

- 为核心模块（`agentService`、`roomService`、`schedulerService`、`funcToolService`）编写单元测试
- 使用 mock 隔离外部依赖（LLM API、消息总线），确保测试稳定可重复
- 编写集成测试，验证多 Agent 完整对话流程（消息路由、轮次调度、tool call 执行）
- 配置 CI 自动运行测试，覆盖率达到基准线
- 建立测试目录结构与命名规范，为后续版本测试提供模板

### V4: Web API 与实时可视化接入 (已完成)

在现有 service 层之上暴露 HTTP + WebSocket 接口，供可视化程序和外部系统实时接入：

- 提供 REST 接口，查询 Agent 列表、Room 列表及消息历史
- 提供 WebSocket 接口，订阅实时消息事件（Agent 发言、状态变更）
- 客户端无需轮询，服务端主动推送新消息
- 支持多客户端同时订阅，互不干扰
- 接口设计与 service 层解耦，不侵入核心调度逻辑

### V5: 终端可视化前端 (已完成)

基于 V4 的 HTTP/WebSocket 接口，开发终端 TUI 前端：

- 用 Textual 实现终端聊天室观察界面，风格类似桌面聊天软件
- 左侧房间列表 + 成员展示，键盘或鼠标切换房间
- 右侧实时滚动的对话气泡，不同 Agent 左右分列
- 通过 WebSocket 实时接收新消息，无需轮询
- 非当前房间有新消息时显示未读角标
- 纯观察模式（只读），与后端进程完全解耦

### V6: 交互式协作 (交互简化版)

引入人类“操作者”角色，并对房间进行类型化隔离以简化交互逻辑：

- **房间分类**：
    - **单聊 (Private)**：1 人类 + 1 Agent，采用严格的回合制交互，人类不发言 Agent 不动。
    - **群聊 (Group)**：多 Agent 自治模拟，人类仅作为观察者（同 V5）。
- **交互 TUI**：在单聊房间界面激活输入框，支持人类发送消息。
- **混合通信**：采用 HTTP POST 发送人类消息，WebSocket 实时订阅并展示回复。
- **逻辑简化**：避开多 Agent 并发抢答，优先打通“人类输入 -> Agent 定向回复”的核心链路。

### V7: 团队化组织与多租户隔离 (已完成)

引入 "Team" 概念作为顶层容器，支持更复杂的并发模拟场景：

- **顶层容器**：引入 Team 概念，将相关的 Agent 和 Room 进行逻辑分组管理。
- **资源标识符**：统一采用命名空间格式标识 Agent 和 Room，确保在多团队并发时的全局唯一性。
- **配置隔离**：不同 Team 拥有独立的成员名单、房间配置和运行参数，实现多租户级别的逻辑隔离。
- **多团队并发**：支持同时启动多个独立的团队模拟任务，各团队调度逻辑互不干扰。
- **扩展上下文模型**：同团队内的 Agent 跨房间共享对话感知，为复杂的跨场景协作奠定基础。

### V8: Agent 执行能力

集成 Claude Code Agent SDK，赋予 Agent 真实的执行能力，使其从"只会说话"升级为"能动手做事"：

- **执行能力**：Agent 可按配置读写文件、运行代码、搜索网络，并将执行结果以自然语言反馈到聊天室
- **混合协作**：普通对话 Agent 与具备执行能力的 Agent 可在同一聊天室共存协作

### V9: 数据持久化与重启恢复

在现有运行时能力之上补齐状态落盘与恢复机制，使服务在重启后可以恢复之前的状态，为后续手动继续运行提供基础：

- **状态持久化**：将 Team、Agent、Room、消息历史、事件队列和关键运行状态持久化到本地存储
- **重启恢复**：服务启动时自动加载最近一次快照或日志，恢复房间上下文、Agent 视图与调度状态
- **手动续跑**：恢复完成后默认不自动恢复聊天室调度，需由用户显式触发继续运行
- **消息连续性**：避免服务重启后丢失历史消息、未处理事件或房间成员关系，确保对话可连续进行
- **一致性保障**：为消息写入、事件消费和状态更新设计明确的落盘时机，降低异常退出导致的数据不一致风险
- **可观测与运维**：提供持久化开关、存储目录配置、状态检查与恢复日志，便于排查恢复过程中的问题

### V10: 组织树与部门管理

将 Team 内的成员关系从扁平列表升级为层级组织树，引入 Leader 与部门概念，支持对组织结构的动态编辑：

- **组织树模型**：Team 内成员以树形层级组织，每个节点可拥有任意数量的直接下属，根节点为团队最高负责人
- **Leader 与部门**：凡拥有至少一名直接下属的成员自动成为 Leader；Leader 与其所有直接下属共同构成一个部门
- **部门元数据**：每个部门可独立配置部门名称和部门职责描述文本，用于丰富 Agent 的上下文感知与 Prompt 构造
- **组织树编辑**：支持对现有组织树进行动态调整，包括新增下属关系、变更汇报线、提升或下移成员层级
- **休闲状态**：从组织树中移除某成员时，该成员不会被删除，而是进入"休闲（idle）"状态，保留其配置与历史上下文，可随时重新挂载到组织树中
- **上下文注入**：Agent 在生成回复时，自动感知所在部门的名称、职责和汇报链，为角色扮演与分工协作提供结构化背景

### V11: Agent 活动记录与运行态可观测性

为 Agent 增加独立的“活动记录（Activity Record）”对象，在运行过程中持续记录并广播关键行为，便于前端实时展示 Agent 正在做什么，并帮助定位运行期问题：

- **活动记录模型**：新增独立于消息历史的 `AgentActivityRecord` 领域对象，记录 `agent_id`、`team_id`、活动类型、状态、开始/结束时间、摘要文案、错误信息及扩展元数据；房间归属等可选上下文统一放入扩展元数据
- **关键活动覆盖**：至少覆盖大模型推理、工具调用、上下文压缩（compact）等高频运行阶段；context overflow 重试过程拆解为失败的推理、compact 和重试推理，而不是单独定义 `overflow_retry` 活动类型；调度等待不单独定义 `scheduler_wait` 活动类型，而是继续通过 Agent 的“激活 / 休眠”状态切换表达当前运行态，并在切换时追加对应的 `activate / idle` 活动记录
- **推理流式更新**：`llm_infer` 活动记录在模型流式返回时持续刷新当前已收到的 token 数，并向前端持续广播，便于实时展示推理进度
- **状态流转**：每条活动记录支持 `started / succeeded / failed / cancelled` 等状态，能够表达“开始执行”“执行成功”“执行失败”“被中断”这类生命周期
- **持久化存储**：活动记录写入独立存储，和消息历史解耦，支持按 Agent / Team / 时间窗口查询，并可按扩展元数据过滤房间等上下文，便于问题回放与运行审计
- **实时广播**：后端通过 WebSocket 主动广播活动事件，前端可实时订阅并展示 Agent 当前动作、耗时和失败原因，无需轮询推断
- **前端展示**：在 TUI / Web 前端中展示“Agent 正在推理”“正在调用工具”“正在压缩上下文”等运行态提示，降低用户对系统内部状态的不确定感
- **问题定位**：通过活动记录串联一次 turn 内的关键步骤，帮助快速判断问题发生在 LLM、tool、compact、调度还是持久化环节
- **消息历史解耦**：活动记录不等价于聊天消息，不直接进入对话上下文，避免为了调试和展示目的污染 Agent 的历史消息窗口

### V12: 大模型服务配置与动态切换

将 LLM 服务配置从静态文件提升为 Web Console 可视化管理能力，支持运行时动态切换：

- **服务列表管理**：在 Web Console 的"大模型服务管理"页面查看、新增、编辑、删除 LLM 服务配置，替换原有占位内容
- **默认服务切换**：运行时切换当前活跃的 LLM 服务，Agent 下一次推理自动使用新配置，无需重启后端
- **启用 / 禁用**：单独开关控制服务是否参与候选，禁用后不出现在可切换列表中
- **配置持久化**：Web Console 中的修改写回 `setting.json`，重启后配置不丢失
- **字段校验**：后端在保存前校验必填字段、URL 格式、类型枚举等
- **API Key 保护**：列表接口中 API Key 当前阶段明文返回，后续再加密

### V13: 快速初始化引导

为首次使用的用户提供自动化的配置向导，降低上手门槛：

- **启动检测**：后端启动时自动检测是否已配置大模型服务，若 `setting.json` 中无有效 LLM 配置则标记为"未初始化"状态
- **自动弹出**：用户访问 Web Console 时，若后端处于"未初始化"状态，自动弹出"快速初始化"引导弹窗，无需用户手动跳转
- **极简表单**：引导弹窗提供精简表单，仅要求用户填写必要信息（API 地址、API Key、模型名称），其他参数使用默认值或后续在管理页面调整
- **可用性测试**：配置完成后提供"测试连接"按钮，后端发起一次简单的推理请求验证服务可用性，实时反馈测试结果（成功 / 失败原因）
- **一键完成**：测试通过后点击"完成"按钮，自动保存配置到 `setting.json`，标记系统为"已初始化"状态，关闭弹窗进入正常工作界面
- **跳过引导**：支持"跳过"选项，用户可选择暂不配置，手动关闭弹窗进入主界面，后续通过"大模型服务管理"页面完成配置
- **系统状态接口**：提供系统状态查询接口（`/system/status.json`），返回包含初始化状态在内的系统运行状态，前端据此判断是否需要触发引导流程
- **TUI 兼容**：TUI 前端通过系统状态接口查询初始化状态，未初始化时提示用户手动编辑 `setting.json` 或通过 Web Console 完成配置

### V14: Agent 团队感知与协作能力

为 Agent 提供一组内置工具函数，使其能够主动感知所在团队的组织结构、房间状态和同伴运行状况，并在必要时唤醒失败的同伴，实现 Agent 层面的自主协作：

- **组织与房间查询**：Agent 可通过工具函数查询当前所属 Team 的基本信息、组织树结构、房间列表及房间内成员，在对话中自然地引用团队上下文
- **同伴状态查询**：Agent 可查询同 Team 内其他 Agent 的当前运行状态（idle / running / failed 等），了解同伴是否在线、是否正常工作
- **失败唤醒（wake_up）**：当 Agent 发现同伴处于 failed 状态时，可调用 `wake_up` 工具函数请求后端重新激活该 Agent，触发其重新进入调度循环
- **安全约束**：`wake_up` 仅允许唤醒同 Team 内的 Agent，且目标 Agent 必须处于 failed 状态；对非法调用返回明确错误信息，防止滥用
- **工具注册**：新增工具通过现有 `funcToolService` 机制注册，使用 `_context` 注入调用者身份，复用已有的权限与上下文隔离能力
- **Prompt 增强**：在 Agent 的系统提示中注入团队感知工具的使用说明，引导 Agent 在合适场景下主动查询和协作，而非盲目等待调度

### V15: 房间工作中状态展示

优化房间中的运行态反馈，让用户在 Agent 处理房间任务时能够明确看到“当前谁在工作”，降低长时间无消息时的理解成本：

- **工作中可见**：当 Agent 正在处理房间任务时，界面能明确显示当前工作中的 Agent，而不是完全静默
- **私聊与群聊都可见**：私聊房间和群聊房间都提供一致的“当前处理中”反馈，但不改现有消息写入逻辑
- **失败状态可识别**：若当前处理中的 Agent 失败，界面上的工作中提示能够及时结束或切换为失败状态，避免误导用户
- **前端体验统一**：Web / TUI 前端都能看到一致的工作状态提示，不依赖额外手动刷新
- **范围可控**：该版本先解决展示层可见性问题，不引入消息排队、消息状态升级等更重的数据模型改造

### V17: 人工干预与 Agent 停止能力

为人类操作者提供实时干预手段，当 Agent 执行过程中出现异常或不符合预期的行为时，可随时强制中断，避免无效消耗或错误扩散：

- **停止单个 Agent**：Web/TUI 界面提供"停止"操作入口，人类可在任意时刻中断指定 Agent 的当前执行任务（推理、工具调用均可中断）
- **后端接口**：新增 HTTP 接口，接收停止请求后向目标 Agent 发送取消信号，终止当前正在执行的 turn
- **状态流转**：被停止的 Agent 当前 turn 以 `cancelled` 状态结束，Agent 本身回到 `IDLE` 状态，可继续正常参与后续调度
- **私聊消息收尾**：私聊房间中若有 `TYPING` 占位消息，停止时按取消流程处理，避免消息永远停留在输入中状态
- **上下文感知**：停止后向 Agent 对话历史写入中断说明，Agent 下次被调度时能感知到上一轮未完成，不会基于残缺上下文产生混乱
- **活动记录**：利用 V11 的活动记录机制记录"被人工停止"事件，保留操作痕迹
- **范围约束**：本版本只支持停止单个 Agent 的当前任务，不提供批量停止或停止整个 Team 的能力

### V16: 私聊消息排队与占位提交（暂缓）

在 V15 的展示反馈基础上，进一步升级私聊房间的消息模型，使 Agent 的输入中状态直接体现在消息流中，并在完成后原地变为最终消息：

- **私聊占位消息**：当 Agent 处理私聊房间发言任务时，消息流中出现明确的输入中占位
- **原地变为结果**：Agent 完成当前轮发言后，占位消息在原位置变为最终消息，不再额外新增一条重复消息
- **消息顺序稳定**：私聊房间中后续消息与占位消息保持自然时序，不出现完成后跳位或乱序
- **异常流程闭环**：当 Agent 失败、取消或未产出有效回复时，占位消息能被正确收尾，避免长期停留在输入中状态
- **支持重启恢复**：相关状态进入持久化模型，重启后仍能恢复私聊消息的可见性和推进状态

### V18: 国际化（i18n）支持

为前端界面和内置预置内容提供多语言支持，首批覆盖中文和英文，架构上允许后续仅通过新增资源文件即可扩展其他语言：

- **前端界面多语言**：Web 前端所有用户可见的界面文案（菜单项、按钮标签、提示信息、状态文本、对话框标题等）从硬编码中文抽取为翻译 key，通过 i18n 资源文件加载
- **语言切换**：Web Console 顶栏和 macOS 系统托盘菜单均提供语言切换入口，用户可在中文 / 英文之间即时切换，语言偏好存储在后端配置中，多端共享
- **资源文件组织**：翻译资源按语言代码组织（如 `zh-CN.json`、`en.json`），新增语言时只需添加对应资源文件，无需修改框架代码或组件逻辑
- **Preset 多语言**：内置预置内容采用单文件内嵌多语言方案（`display_name` 多语言字段），导入时将多语言数据存入 DB 的 `i18n` 字段，语言切换时直接读取对应版本
- **Preset 去重**：Team 配置携带 UUID，防止切换语言后重复导入
- **TUI 兼容**：TUI 前端的固定文案（面板标题、状态标签、提示文字）同步支持多语言，复用相同的翻译 key 体系
- **扩展性保障**：架构设计确保新增语言（如日文、韩文等）只需添加资源文件和预置翻译，不涉及代码结构变更或数据库迁移

### V19: HTTP API 鉴权

为后端 HTTP API 与 WebSocket 接口提供可选的鉴权能力，防止未授权访问：

- **可选启用**：鉴权功能通过 `setting.json` 中的 `auth.enabled` 字段控制，默认关闭，向后兼容
- **Token 认证**：用户输入访问 token（配置文件中预设），前端存储 token 后在每次请求中携带
- **全接口覆盖**：启用鉴权后，除系统状态接口外的所有 HTTP API 需携带 token，WebSocket 通过认证消息发送 token
- **前端自动认证**：前端自动检测鉴权状态，输入 token 后自动存储并在请求中携带，WebSocket 连接后发送认证消息
- **统一错误响应**：鉴权失败统一返回 HTTP 401 状态码，包含标准化的错误码和中文描述

### V20: 运行中上下文插入能力

- 私聊房间中 Agent 工作期间发送的普通消息，在 Agent 本轮结束后才出现（出现在 Agent 回复之后）
- 私聊房间中发送消息时，可选择"即时插入"，在 Agent 当前步骤完成后立即注入上下文
- 工具执行期间即时消息不中断当前动作，等当前工具完成后才注入
- 仅支持私聊房间；当前先支持 host-managed 工作流

### V21: Agent 监督指令与控制房间

在 V20 的基础上，为人类操作者提供真正可用的“运行中追加指令”体验，使其能够一边观察 Agent 的执行过程，一边及时纠偏：

- **活动窗口直接下指令**：操作者可在 Agent 的状态 / 活动窗口中直接输入补充要求、纠偏建议或临时约束，无需切换到别的界面
- **首次使用自动建通道**：当操作者第一次给某个 Agent 发送追加指令时，系统自动建立对应的私聊控制房间，避免默认界面一开始就堆满大量单聊
- **指令尽快生效**：追加指令发出后，会在当前工作过程里尽快影响 Agent 的后续行为，而不是只能等整轮完全结束后才起作用
- **正式沟通规则不变**：操作者虽然能通过活动记录观察 Agent 的执行轨迹，但 Agent 若要正式回复操作者或团队，仍需通过房间消息明确表达，避免“看得到执行过程”与“正式沟通”混淆
- **全过程可追溯**：追加指令及其后续响应都会保留在对应的私聊控制房间中，便于回看一次干预是如何发生、又带来了什么结果

### V22: Agent Task 系统

为 Agent 团队引入轻量级的结构化任务管理能力，使 Agent 间协作从"消息流中约定"升级为"可追踪、可验收的正式任务"：

- **结构化任务创建**：Agent 可通过工具创建任务，显式指定执行人、验收人、优先级和依赖关系
- **完整状态机**：任务经历 TODO / PENDING / IN_PROGRESS / ON_HOLD / REVIEWING / DONE / CANCELLED 状态，变更操作受权限约束
- **依赖自动协调**：前置任务未完成时新任务自动进入 PENDING，系统拒绝跳过依赖直接开始
- **验收流程**：有 manager 的任务须经 assignee 提交 → manager 审核，支持打回返工
- **全团队透明**：团队内所有任务对所有 Agent 可见，按 team_id 隔离；本版本仅提供 Agent 工具层，不含前端界面

### V23: Skill 系统

为 Agent 引入 Skill（技能包）机制，使 Agent 能够按需获取专业领域的完整知识指引，实现"按角色授权、按需加载"的能力增强：

- **Skill 资源**：系统内置 Skill 目录，每个 Skill 由一段 Markdown 指引文本描述（包含名称、简介和详细操作规范），可附带许可等附属文件
- **系统感知**：后端启动时自动扫描 Skill 目录，解析各 Skill 的名称与简介，构建全局技能清单
- **Agent 粒度授权**：每个 Agent 可配置允许访问的 Skill 列表，未授权的 Skill 对 Agent 不可见
- **Prompt 概要注入**：Agent 的系统提示词中自动注入其已授权 Skill 的名称与简介摘要，使其知道有哪些技能可用
- **按需加载详情**：Agent 可通过 `load_skill` 工具按名称加载某个 Skill 的完整指引内容，深入了解后按规范执行；未授权的 Skill 加载请求将被拒绝
- **前端配置**：Agent 编辑界面中展示可选 Skill 列表，支持勾选授权，配置随 Agent 持久化

### V24: 模型配置体系重构

重构 LLM 模型配置体系，解决当前"服务与模型耦合"的架构问题，支持更灵活的多模型管理：

- **服务内多模型**：一个 LLM 服务可包含多个模型，每个模型拥有独立属性（名称、启用状态、多模态支持、思考模式配置、Token 预算等）
- **全局默认模型槽位**：取消 `default_llm_server`，改为主模型（primary）、轻量级模型（lightweight）、读图模型（vision）三个语义化槽位
- **Agent 灵活绑定**：Agent 可绑定到槽位名称（如 "primary"），也可直接指定具体模型（如 "gpt-4o@openai-main"），未配置时默认使用主模型
- **思考模式配置**：模型级的思考/推理模式开关与 Token 预算，适配 Claude、QwQ 等支持思考链的模型
- **多模态标记**：每个模型可标记是否支持多模态（读图），vision 槽位只能配置多模态模型
- **向后兼容**：旧格式配置自动迁移为新格式，用户无感升级

### V25: Agent 历史消息类型与多模态扩展

重构 Agent 历史消息的存储与发送格式，为工具结果（如图片）等结构化信息提供存放位置：

- **自定义消息类型**：`GtAgentHistory.message` 从 `OpenAIMessage` 改为独立的自定义类型 `AgentMessage`（不继承），承载 openai 语义字段 + `attachments`（附件/图片），存储侧 `content` 恒为纯文本
- **多模态发送**：`OpenAIMessage.content` 支持多模态 content block（text / image_url），图片附件仅在 `user` 角色消息中转换为视觉块（OpenAI 规范限制）
- **统一转换边界**：模型层 `build()` 与 Store 层只接受 `AgentMessage`，`OpenAIMessage` 由调用方先经 `AgentMessage.from_openai()` 转换；读取侧 `openai_message` 统一转换回 `OpenAIMessage`，中间业务逻辑零改动
- **向后兼容**：DB 列不变，旧 `OpenAIMessage` JSON 可直接读回，无迁移

### V26: Service 生命周期注解化

统一进程级 Service 的启动/停止语义，用一对生命周期注解（装饰器）接管状态管理与异常/回滚：

- **契约统一**：`startup` 只允许 `{Idle, Stopped}` 启动，其余态抛 `SERVICE_ALREADY_STARTED`；`shutdown` 幂等，仅 `Idle`/`Stopped` no-op + warning
- **失败必回滚**：启动中途失败先回滚已申请资源、置 `Error`、原样向上抛（fail loud），无半启动残留
- **清理失败留痕**：`shutdown` body 抛错不 rethrow、仍回 `Stopped`，但记录 `fine/error`
- **接入范围**：12 个进程级服务统一接入注解；`ormService` 删除静默早退检查并补 `unbind_database()` 消除悬空绑定；`schedulerService` 幂等订阅
- **可观测**：每服务挂 `s_status` 状态对象，并新增架构回归测试（AST 结构 + 6 态契约矩阵）

### V27: Agent 任务系统 v2（P0 已交付；P1 收尾中）

把任务系统收敛为「**状态机 + 评论流**」的纯工单模型，修复 V22 遗留的三类结构性问题：

- **权限统一**：任务权限的判定只保留一处（在 `taskService` 中定义），去掉原来「没填验收人就把创建者当验收人」的隐式兜底；没填验收人的任务不再卡死；堵死「跳过验收直接完成（`TODO → DONE`）」的旁路
- **工单模型（状态机 + 评论流）**：新增一张只追加、不修改的统一事件表 `agent_task_events`（迁移 0014），评论和状态流转写进同一张表，时间线自然合在一起；任务表删掉 `result`、`block_reason` 两列，只保留状态和元数据
- **统一 `update_task` 与工具更名**：传了 `new_status` 就是流转，省略 `new_status` 或传当前状态就是评论（评论权限对所有团队成员开放，终态也可评论）；去掉 `result`、`block_reason` 入参；不新增 `append_task_note`；`get_task` 更名为 `get_task_detail`
- **依赖满足自动推进 + 认领置位**：前置任务完成后，`PENDING` 自动变为 `TODO`（新增一条流转边）；执行人认领 / 开启执行回合时，系统在同一事务内把 `TODO → IN_PROGRESS`；两者都只改状态并记系统事件，不 publish `TASK_CHANGED`、不唤醒任何人
- **查询与可开工任务排序**：`list_tasks` 的参数为 `assignee`、`reviewer`、`status`、`open_only`（默认 `True`）。其中 `assignee` 和 `reviewer` 至少要传一个，两个都不传会报错；传 `open_only=False` 才会返回已完成 / 已取消的任务；`limit` 不对外暴露（走内部默认）。这条限制只加在工具层（`tools.py`）里，服务层 `taskService.list_tasks` 仍保持参数可选。可开工任务按 `priority` 排序。
- **定向唤醒 / 唤醒通知（本次非目标）**：`TASK_ASSIGNED` 定向唤醒本轮不做，也不改动任何唤醒 / 通知逻辑；现有唤醒链路（调度表 + consumer 轮询）保持原样，留到后续里程碑再议
- **任务域命名统一**：任务相关字段 `manager_id` 改名为 `reviewer_id`（迁移 0015，`RENAME COLUMN`），变量 `is_manager` 改名为 `is_reviewer`；注意部门域的 `manager_id`（`GtDept`、部门与团队树、`deptService`）不在本次范围内，保持不动

> 状态（最后更新 2026-10-26）：**P0 主链路已实现并合入 dev**，P1 收尾中。所有待定项 D1~D5 均已定稿：D1=(a)、D2=(b)、D3=(a)、D5=(a)（保留 `IN_PROGRESS`，由系统在「认领时刻」自动置位）、D4 暂缓（唤醒 / 通知为非目标）。`result` 已确认删列；终态规则已确认；工具面已合并（评论并入 `update_task`，参数名为 `new_status`；`get_task` 更名为 `get_task_detail`）；任务域命名统一为 `reviewer`（部门域不动）；`list_tasks` 参数已收敛（`assignee` / `reviewer` 至少传一个，`open_only` 默认 `True`）。
>
> 落地进度见 [开发任务表 §0 实现进度](../design/2026-10-25-agent-task-system-v2/step3_tasks.md)：
> - ✅ 已实现：任务 1（权限 / 状态机）、任务 2（迁移 0014/0015 + 事件模型）、任务 3（同事务写事件 + 时间线读取）、任务 4（`update_task` 改版 + 更名）——`2b16a58b`；任务 5（自动推进 + 认领置位）——`e07711c2`；提示词侧同步（任务通知模板对齐 `new_status`/`note` 并按有无验收人分支）——`80de7a47`
> - 🟡 进行中：任务 7（`list_tasks` 工具层 `open_only` / 责任人校验 / `priority` 排序）
> - ⏳ 未开工：任务 8（前端任务域 `manager_id`→`reviewer_id`、详情弹窗事件时间线、v1 文档口径）、任务 9（Agent 上下文注入事件流可见性）
> - ⏸ 非目标：任务 6（`TASK_ASSIGNED` 定向唤醒通知）

### V28: Tauri 桌面外壳（已完成）

> 状态（最后更新 2026-10-29）：**已实现**。构建入口 `tauri/scripts/build_desktop.py`，
> 开发/构建说明见 `tauri/README.md`；macOS 为发布门槛，Windows / Linux 预留。

把桌面发布形态从「PyInstaller + 系统托盘 + 外部浏览器」换成「Rust Tauri 主程序 + Python sidecar」：

- **进程隔离**：Tauri（Rust）负责窗口、托盘、启动画面、子进程管理与日志汇聚；Python 后端只提供 HTTP + WebSocket，无 GUI
- **打包形态**：PyInstaller **onedir** 产物作为 bundle resources（`Resources/backend/`），不用 Tauri `externalBin`（避免 onefile 启动解压与签名问题）
- **启动状态机**：后端 stdout 行协议（`READY` / `MIGRATION_START` / `MIGRATION_END` / `ERROR`）驱动 splash → main 的窗口门控，15s 超时兜底
- **生命周期**：父进程持有子进程 stdin，父进程退出或被强杀时后端读 EOF 自行优雅停机，无孤儿进程
- **前端加载**：前端打进 Tauri，窗口走 `tauri://localhost`；运行时经 `invoke` 注入后端 URL 与 token
- **数据目录**：沿用 `~/.chp-pi-ai`，老用户零迁移；`desktop.json`（Rust 拥有）与 `setting.json`（Python 拥有）职责分离
- **安全边界**：桌面模式强制 `bind_host=127.0.0.1` + 强制 token 鉴权；后端新增 CORS 与 WebSocket origin 白名单（`tauri://localhost`）

---

### V29: Pi Runtime 接入与平台化（规划中）

> 状态（按当前基线校正）：**Pi 执行与运行账本已实现**；Project/Repository（3-A）、任务 Worktree（3-B，含临时容器）、仓库锁与审查 Diff、本地集成与回滚（3-C）、项目文档知识已建；版本化计划、结构化决策与成本预算仍未实现。V29 是研发里程碑，不等于本路线图开头定义的产品 V1。
> 设计文档 [2026-11-16-pi-runtime-integration](../design/2026-11-16-pi-runtime-integration/step1_product.md)、
> [执行契约](../design/2026-11-16-pi-runtime-integration/step4_contract.md)、
> [SPIKE 结论](../note/decisions/pi-runtime-adoption.md)。
>
> 已具备：`DriverType.PI`、运行时进程生命周期（源码/Docker/桌面三形态的路径与启停）、
> 工具回调（回环 + 内部 token + 租约 + 幂等）、结算要求 `finish_action` 业务信号、
> `supports_steer` 独立能力位（当前 Pi 为 `False`，加急降级为普通消息）、Pi 默认关闭的开关。
> 真实模型（`ae-commandcode/deepseek-v4.1-flash`）已完成本地端到端验收：
> Pi 驱动 → Node 运行时 → 真实模型 → 工具回调 → 业务执行 → Agent 在聊天室实际发言。
>
> 已完成两项架构决策：**持久化 Session**（Pi `AgentSession` + JSONL，跨轮记忆与重启恢复
> 均实测通过）与 **Pi-only 驱动收敛**（删除 native / claude_sdk / tsp，迁移 0022 归一存量）。
> 容器执行已恢复为受控 Docker 工具（默认关闭，无网络 + 资源配额）。
> 运行账本（迁移 0023/0024，0025 补任务效果查询索引，0026 补效果业务身份）已接线：`pi_sessions` 会话映射（Node 主导、DB 跟随）、
> `agent_run_leases` Agent 级租约、`task_runs` 运行记录、`tool_invocations` 工具回执、
> `run_events` 事件落库（Node 侧另有本地缓冲，崩溃后可回放）。
> 待核查闸门已实施：外部副作用不可确认时阻止自动重试，并提供人工解除通道。
> Pi-only 调度已按方案 B 实施：全部成员为 `pi` 且运行时就绪时不再要求项目 LLM。
>
> 运行诊断链路已落地：安全分页查询（默认 50、上限 200）、`/runs/*` 只读接口、WS 显式订阅与断线补读、Vue 诊断页与待核查核查表单；完整性仍保守报告 `unknown`。
> 可靠性已收口：租约支持续期与工具执行前实时校验，结算按代次条件写入，认领/闸门在账本不可读时失败闭合；仍缺目标环境的故障注入演练。
> 任务效果已接线：`update_task` 真实流转按状态版本认领效果，UNKNOWN 阻断该任务自动变更，并提供 Web 核查入口。
>
> 平台化进展：Project/Repository、任务级 Worktree（宿主与临时容器）、仓库锁、审查与
> 本地集成（含回滚）、项目文档知识均已落地（见 3-A/3-B/3-C 与迁移 0027–0031）。
>
> 仍不具备：`task_attempts` 业务接线、会话映射的数据库权威化、加急（steer）注入、
> LLM 对话写回项目 history、房间投递与 DONE 通知的跨 Run 身份、AI 冲突解决，
> 以及版本化计划 / 结构化决策 / 成本预算。
>
> 三项后续设计见
> [2026-11-20-ledger-followups](../design/2026-11-20-ledger-followups/)：
> 运行事件诊断（已实现）、任务副作用身份（一期已实现）、会话账本权威化（未实施）。
> 各专项内的具体契约以其自身状态为准。

把「多 Agent 聊天室 + 协作任务」升级为以项目为中心的多 Agent 开发平台：

- **Agent Runtime 外移**：模型对话、工具循环、上下文压缩、Session 持久化交给独立的 Node + Pi SDK 服务，Python 只管业务，避免两套系统同时管同一份历史
- **Project 为一级单位**：Project → Repository → 任务/团队；普通目录即可建项目，可关联多个 Git 仓库
- **Task 与 TaskRun 分离**：租约、执行代次、幂等键、待核查状态，副作用工具重放不重复执行
- **Worktree 隔离**：每个有写权限的 Run 在独立 Worktree 与分支工作，验收后按策略本地合并
- **结构化决策**：DecisionRequest 持久化，主管/顾问/用户三级裁决，批准后只恢复受影响任务
- **文档与知识入库**：版本化存数据库，默认不落盘不进 Git，需要时显式导出
- **模型池**：Provider → Model Pool → Agent，按能力筛选并记录实际使用

先行验证（SPIKE-1~3）结论见 `.docs/note/decisions/pi-runtime-adoption.md`。

---


## 技术栈

| 类别 | 技术 | 版本 |
|------|------|------|
| 编程语言 | Python / Go | 3.11+ / 1.20+ |
| Web 框架 | Tornado | 6.3+ |
| HTTP 客户端 | aiohttp | 3.13+ |
| 异步框架 | asyncio | 内置 |
| 配置管理 | JSON | - |
| 持久化 | JSON/SQLite | - |
| TUI 框架 | Textual | 0.80+ |

## 辅助组件

### Go Simu Terminal
一个轻量级的终端模拟器，用于为 TUI 提供底层渲染和输入模拟能力，支持 CJK 宽字符渲染并能输出 SVG 快照。详见 [Go Simu Terminal 文档](../thirdparty/go_simu_terminal.md)。

---

## 相关文档

### 当前产品 V1 批次（3-A）
- [项目与仓库元数据：产品范围](../design/2026-12-01-project-repository/step1_product.md)
- [项目与仓库元数据：技术设计](../design/2026-12-01-project-repository/step2_technical.md)
- [任务级 Worktree：技术设计](../design/2026-12-01-project-repository/worktree_design.md)
- [审查与本地集成：设计与配置](../design/2026-12-01-project-repository/review_integration_design.md)

### V1
- [产品文档](../design/2026-03-05-dual-agent-single-room/step1_product.md)
- [技术文档](../design/2026-03-05-dual-agent-single-room/step2_technical.md)
- [开发任务表](../design/2026-03-05-dual-agent-single-room/step3_tasks.md)

### V2
- [产品文档](../design/2026-03-05-multi-agent-single-room/step1_product.md)
- [技术文档](../design/2026-03-05-multi-agent-single-room/step2_technical.md)
- [开发任务表](../design/2026-03-05-multi-agent-single-room/step3_tasks.md)

### V3
- [产品文档](../design/2026-03-06-multi-agent-multi-room/step1_product.md)
- [技术文档](../design/2026-03-06-multi-agent-multi-room/step2_technical.md)
- [开发任务表](../design/2026-03-06-multi-agent-multi-room/step3_tasks.md)

### V3.1
- [产品文档](../design/2026-03-08-cross-room-context/step1_product.md)
- [技术文档](../design/2026-03-08-cross-room-context/step2_technical.md)

### V3.2
- [产品文档](../design/2026-03-09-agent-centered-scheduler/step1_product.md)
- [技术文档](../design/2026-03-09-agent-centered-scheduler/step2_technical.md)

### V3.3
- 自动化测试

### V4
- [产品文档](../design/2026-03-10-web-api-realtime/step1_product.md)
- [技术文档](../design/2026-03-10-web-api-realtime/step2_technical.md)

### V5
- [产品文档](../design/2026-03-10-terminal-visual-frontend/step1_product.md)
- [技术文档](../design/2026-03-10-terminal-visual-frontend/step2_technical.md)

### V6
- [产品文档](../design/2026-03-11-interactive-collaboration/step1_product.md)
- [技术文档](../design/2026-03-11-interactive-collaboration/step2_technical.md)

### V7
- [产品文档](../design/2026-03-13-team-organization-tenant-isolation/step1_product.md)
- [技术文档](../design/2026-03-13-team-organization-tenant-isolation/step2_technical.md)

### V8
- [产品文档](../design/2026-03-13-agent-execution-capability/step1_product.md)
- [技术文档](../design/2026-03-13-agent-execution-capability/step2_technical.md)

### V9
- [产品文档](../design/2026-03-19-persistence-restart-recovery/step1_product.md)
- [技术文档](../design/2026-03-19-persistence-restart-recovery/step2_technical.md)
- [开发任务表](../design/2026-03-19-persistence-restart-recovery/step3_tasks.md)

### V10
- [产品文档](../design/2026-03-27-org-tree-departments/step1_product.md)
- [技术文档](../design/2026-03-27-org-tree-departments/step2_technical.md)

### V11
- [产品文档](../design/2026-04-08-agent-activity-observability/step1_product.md)
- [技术文档](../design/2026-04-08-agent-activity-observability/step2_technical.md)
- [开发任务表](../design/2026-04-08-agent-activity-observability/step3_tasks.md)

### V12
- [产品文档](../design/2026-04-11-llm-service-config/step1_product.md)
- [技术文档](../design/2026-04-11-llm-service-config/step2_technical.md)

### V13
- [产品文档](../design/2026-04-12-quick-init-modal/step1_product.md)
- [技术文档](../design/2026-04-12-quick-init-modal/step2_technical.md)

### V14
- [产品文档](../design/2026-04-12-team-awareness-collaboration/step1_product.md)
- [技术文档](../design/2026-04-12-team-awareness-collaboration/step2_technical.md)

### V15
- [产品文档](../design/2026-04-13-room-working-status/step1_product.md)
- [技术文档](../design/2026-04-13-room-working-status/step2_technical.md)

### V16
- [产品文档](../design/2026-04-13-private-chat-message-queue/step1_product.md)
- [技术文档](../design/2026-04-13-private-chat-message-queue/step2_technical.md)

### V17
- [产品文档](../design/2026-04-13-human-intervention-agent-stop/step1_product.md)
- [技术文档](../design/2026-04-13-human-intervention-agent-stop/step2_technical.md)

### V18
- [产品文档](../design/2026-04-13-i18n-support/step1_product.md)
- [技术文档](../design/2026-04-13-i18n-support/step2_technical.md)

### V19
- [产品文档](../design/2026-04-28-http-api-auth/step1_product.md)
- [技术文档](../design/2026-04-28-http-api-auth/step2_technical.md)

### V20
- [产品文档](../design/2026-05-04-runtime-context-injection/step1_product.md)
- [技术文档](../design/2026-05-04-runtime-context-injection/step2_technical.md)

### V21
- [产品文档](../design/2026-05-04-agent-supervisor-control-room/step1_product.md)
- [技术文档](../design/2026-05-04-agent-supervisor-control-room/step2_technical.md)

### V22
- [产品文档](../design/2026-05-23-agent-task-system/step1_product.md)
- [技术文档](../design/2026-05-23-agent-task-system/step2_technical.md)

### V23
- [产品文档](../design/2026-06-06-agent-skill-system/step1_product.md)
- [技术文档](../design/2026-06-06-agent-skill-system/step2_technical.md)

### V24
- [产品文档](../design/2026-06-29-model-config-refactor/step1_product.md)
- [技术文档](../design/2026-06-29-model-config-refactor/step2_technical.md)

### V25
- [产品文档](../design/2026-08-16-agent-multimodal-support/step1_product.md)
- [技术文档](../design/2026-08-16-agent-multimodal-support/step2_technical.md)
- [开发任务表](../design/2026-08-16-agent-multimodal-support/step3_tasks.md)
- [模型能力设计](../design/2026-08-16-agent-multimodal-support/model_capabilities_design.md)

### V26
- [产品文档](../design/2026-10-25-service-lifecycle-annotation/step1_product.md)
- [技术文档](../design/2026-10-25-service-lifecycle-annotation/step2_technical.md)
- [开发任务表](../design/2026-10-25-service-lifecycle-annotation/step3_tasks.md)

### V27
- [产品文档](../design/2026-10-25-agent-task-system-v2/step1_product.md)
- [技术文档](../design/2026-10-25-agent-task-system-v2/step2_technical.md)
- [开发任务表](../design/2026-10-25-agent-task-system-v2/step3_tasks.md)
- [前端事件时间线专项设计](../design/2026-10-25-agent-task-system-v2/frontend_task_timeline_design.md)

### V28
- [产品文档](../design/2026-10-29-tauri-desktop-shell/step1_product.md)
- [技术文档](../design/2026-10-29-tauri-desktop-shell/step2_technical.md)
- [开发任务表](../design/2026-10-29-tauri-desktop-shell/step3_tasks.md)
- [登录 shell 环境专项设计](../design/2026-10-29-tauri-desktop-shell/login-shell-environment_design.md)
- 后续增强（进行中）：[桌面端登录 shell PATH 读取 - 产品文档](../design/2026-11-08-desktop-login-shell-path/step1_product.md) · [技术文档](../design/2026-11-08-desktop-login-shell-path/step2_technical.md)

---

### 专项设计与功能方案

- [2026-04-21 团队历史记录导入/导出](../design/2026-04-21-team-history-export-import/team_history_export_import_design.md)
- [2026-04-25 改名方案（TogoAgent → TogoSpace，历史记录）](../design/2026-04-25-togospace-rename/togospace_rename_plan.md)
- [2026-04-26 Agent Name 职责拆分设计](../design/2026-04-26-agent-name-split/agent_name_split_design.md)
- [2026-04-26 roomService 重构记录](../design/2026-04-26-roomservice-split/roomservice_split_design.md)
- [2026-05-11 Role 管理工具开发计划](../design/2026-05-11-role-management-tools/role_management_tools_plan.md)
- [2026-07-13 DeepSeek 搜索服务集成计划](../design/2026-07-13-deepseek-search-service/deepseek_search_service_plan.md)
- [2026-08-01 Xiaomi MiMo 搜索服务集成开发计划](../design/2026-08-01-xiaomi-mimo-search-service/plan.md)
- [2026-10-29 调度任务重命名方案（schedule task → job）](../design/2026-10-29-schedule-job-rename/schedule_job_rename_plan.md)
- [2026-11-07 桌面端登录 shell 环境读取（DSH 对照与移植方案）](../design/2026-10-29-tauri-desktop-shell/login-shell-environment_design.md)
- [2026-11-06 Agent 文本记忆系统](../design/2026-11-06-agent-memory-system/step1_product.md) · [技术设计](../design/2026-11-06-agent-memory-system/step2_technical.md)
- [2026-11-07 Agent 上下文容量实时进度条](../design/2026-11-07-agent-context-capacity-meter/step1_product.md) · [技术设计](../design/2026-11-07-agent-context-capacity-meter/step2_technical.md)

### V29
- [产品设计](../design/2026-11-16-pi-runtime-integration/step1_product.md)
- [技术设计](../design/2026-11-16-pi-runtime-integration/step2_technical.md)
- [开发任务表](../design/2026-11-16-pi-runtime-integration/step3_tasks.md)
- [执行契约](../design/2026-11-16-pi-runtime-integration/step4_contract.md)
