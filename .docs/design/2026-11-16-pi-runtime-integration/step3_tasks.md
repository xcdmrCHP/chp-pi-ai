# Pi Runtime 接入：开发任务表

> 状态：plan（**PR-001~PR-004 的主体已完成**，其余未开工）。任务编号与 `step2_technical.md`
> 章节对应；完成一项就把结论回写到 `.docs/current/`，不要只改本文。
>
> 完成状态以 `.docs/note/decisions/pi-runtime-adoption.md` 与
> [`step4_contract.md`](./step4_contract.md) 为准（那两份记录已实现的事实）。
>
> 产品与验收：[step1_product.md](./step1_product.md)｜技术设计：[step2_technical.md](./step2_technical.md)

## 0. 先行验证项（不属于正式工单）

蓝图一次性铺开 14 个工单，但其中三个前提未经验证，先做一个**一次性原型**（不建议计入正式 PR 编号，验证完可保留或丢弃）：

| 编号 | 目的 | 验收信号 |
|---|---|---|
| SPIKE-1 | 确认 Pi Driver 能否落在现有 `AgentDriver` 抽象内 | Python 侧 `DriverType.PI` 能跑一个 turn，Pi 调 `send_chat_msg` + `finish_action` 由 Python 校验执行 |
| SPIKE-2 | 确认 Node sidecar 的启动/退出可被现有生命周期管理 | 父进程退出后 Node 与后端都正常收尾，无孤儿进程 |
| SPIKE-3 | 确认 `task_runs` 与 `schedule_jobs` 的关系可行 | 一个 job 对应一个 run，租约字段落在 run 上，消费链仍只有 `JobConsumer` |

SPIKE 结论已写入 [`.docs/note/decisions/pi-runtime-adoption.md`](../../note/decisions/pi-runtime-adoption.md)：三项均可行，其中 `host_managed_turn_loop` 的取值与本文件早期判断相反（必须为 `False`），Node 运行时打包需提前到 PR-002。

## 1. 阶段计划

| 阶段 | 周期 | 工作 | 验收 |
|---|---|---|---|
| A 基础准备 | 第 1 周 | Fork 基线、测试基准、CI、依赖锁定、兼容开关 | 现有 Web 能启动，现有测试可执行 |
| B Pi 接入 | 第 2～4 周 | Node Runtime、Pi Driver、事件流、工具桥接、Session | 单 Agent 能从 Web 执行、停止、恢复 |
| C 项目模型 | 第 5～7 周 | Project、Repository、Model Pool、策略与迁移 | 非 Git 根项目能配置多仓库与模型池 |
| D 编排与并行 | 第 8～11 周 | TaskRun、租约、看板、调度、Worktree | 两名 Worker 独立工作且信息互通 |
| E 决策与知识 | 第 12～15 周 | Frontdesk、Lead、Advisor、Decision、Document、Knowledge | 用户审批后可恢复受阻任务；文档在数据库 |
| F 验收与集成 | 第 16～18 周 | Reviewer、自动测试、IntegrationBatch、自动合并 | 正常变更自动进入目标分支，失败保留记录 |
| G 验证发布 | 第 19～20 周 | 故障演练、备份恢复、并发压测、打包 | 完成真实端到端场景并通过恢复测试 |

> 人力提示：以上是按 4 人全职估算。单人推进时应只保留 A + B + PR-009（看板），C 之后按 SPIKE 结论重排。

## 2. 工单

| 工单 | 依赖 | 目标代码/页面 | 可验收交付 |
|---|---|---|---|
| PR-001 基线 | 无 | 本仓 Fork、测试与 CI | **已完成**：既有测试全绿，Pi 有开关且默认关闭 |
| PR-002 Runtime 骨架 | PR-001 | `pi-runtime/` | **已完成**：健康检查、Session、run、事件游标、abort/steer、sidecar 退出；Docker 与桌面打包脚本已接 |
| PR-003 Pi Driver | PR-002 | `src/constants.py`、`agentService/driver/{factory,piDriver}.py` | **已完成**：`DriverType.PI` + 真实模型验收通过 |
| PR-004 工具与事件 | PR-003 | `togoBridge.ts`、Python 内部工具接口、WebSocket | **部分完成**：工具 schema 下发、幂等执行、结算校验已通；**WebSocket 事件推送未做**，加急需 §11 接线 |
| PR-005 Project/Repository | PR-001 | 模型、迁移、`projectService.py`、`repositoryService.py` | 创建普通目录项目，注册两个 Git 仓库 |
| PR-006 Model Pool | PR-003、PR-005 | `modelPoolService.py`、Pi 模型解析、模型配置页 | 能力筛选、优先级/轮询、记录实际使用模型 |
| PR-007 TaskRun | PR-004、PR-005 | `taskRunService.py`、`jobConsumer.py`、`schedulerService.py` | 原子认领、租约、恢复、去重与事件重放 |
| PR-008 Worktree | PR-005、PR-007 | `workspaceManager.py`、工作区 UI | 两个任务独立 Worktree；任务可绑定多仓库 |
| PR-009 看板与协作 | PR-007 | `taskService.py`、任务控制器、Vue 路由/任务页 | 创建、拆解、指派、依赖、讨论、运行详情 |
| PR-010 决策 | PR-007、PR-009 | `decisionService.py`、`projectPolicyService.py`、收件箱 | 结构化提报、顾问咨询、批准后恢复 |
| PR-011 知识 | PR-005、PR-010 | `knowledgeService.py`、文档页、Pi 工具 | 创建/更新/检索/版本化，默认不写 Git |
| PR-012 集成 | PR-008、PR-010、PR-011 | `integrationService.py`、Reviewer、Git/测试执行器 | 测试、审查、目标分支锁、本地自动合并 |
| PR-013 扩展管理 | PR-004、PR-006 | Skills、MCP、Extensions Web 配置 | 允许安装可信资源、探测连接与启用状态 |
| PR-014 可靠性与发布 | 前述关键 PR | 端到端测试、备份、安装打包 | 故障注入与真实项目演示全部通过 |

## 3. 每个工单的共同要求

- 数据库改动必须有迁移文件，且**不改已发布版本的迁移内容**。
- 新增后端能力同步考虑 TUI 是否需要跟进（两个前端消费同一套 API）。
- 涉及 Pi 事件的代码要有契约测试，防止 SDK 小版本变化静默破坏事件格式。
- 涉及并发认领、租约、幂等的地方必须写并发测试，不能只测顺序路径。
- 功能开关默认关闭，确认稳定后再翻转默认值。

## 4. 完成判定

第一版可发布的最低条件（对应 step1 §7）：真实两仓库功能从需求走到本地合并成功；2 Worker 并发稳定；重启与断线可恢复；副作用工具重放不重复执行；用户未提交修改不被覆盖；成本可见。
