# 项目知识目录（.docs）

本目录存放 chp-pi-ai 的项目知识。它对人类与 AI Agent 一视同仁：人类读它了解现状与约定，Agent 读它决定怎么改代码。

产品面向单人程序员：一人拥有本地或自托管实例，组织多个 Agent 开发软件。Team、Dept、成员指 Agent；不建设多账号、RBAC、人类团队或独立运维账号。实例认证、Agent 资源权限及危险操作审批仍保留。

**chp-pi-ai 首个可用产品版本**的范围与门槛唯一入口是[产品蓝图](./design/2026-11-16-pi-runtime-integration/step1_product.md)，进度与顺序以[路线图](./plans/roadmap.md)为准。该产品 V1 不等于历史 V1 双 Agent 试验、V29 研发编号或软件版本号；未完成目标不得当作当前能力。用户同时是操作者、审批者与诊断使用者，运行诊断无需另建多用户授权体系。

内容按**信息类型**分目录，不同类型不得混放。把「计划」当「已实现」、把「历史方案」当「当前事实」，是这份文档体系唯一要防的错误。

## 目录职责

| 路径 | 信息类型 | 说明 |
|------|----------|------|
| `current/` | 事实 | 当前实现状态：架构、MVC 约定、DAL、Agent 调度、LLM、测试体系、发布形态等。以可验证的代码与运行行为为准 |
| `design/` | 事实（历史沿革）+ 计划（进行中的里程碑） | 按 `{date}-{feature}` 组织的里程碑设计文档，保留立项时的产品/技术/任务拆分 |
| `plans/` | 计划 | `roadmap.md` 是版本路线图；`backlog/` 收集未实施的技术债与改造方案 |
| `note/` | 经验 | `decisions/` 重要设计取舍、`rejected-solutions/` 放弃方案、`pitfalls/` 踩坑记录、`archive/` 已失去日常检索价值的历史 |
| `code-rule/` | 偏好 | 代码级细则：通用编码规范、枚举、import、logger、前端开发约定与配色令牌 |
| `manual/` | 事实（面向用户） | 部署与发布手册：`DOCKER.md`、`RELEASE_HANDBOOK.md` |
| `thirdparty/` | 事实（外部资料） | 三方或辅助组件说明，如 Go Simu Terminal |
| `project-preferences.md` | 偏好 | **本仓最稳定的约定**：分层依赖、接口风格、Git 流程、测试范围、文档维护规则 |
| `project-preferences.local.md` | 偏好（本机） | 只属于单台机器的路径/环境/调试信息，已被 Git 忽略 |
| `project-preferences.local.example.md` | 偏好（示例） | 本地偏好文件的占位示例，可提交 |

## 文档状态标记

每篇文档第一段声明状态，读者据此判断能不能当事实用：

```markdown
> 状态：current | plan | snapshot | superseded | archived
```

| 状态 | 含义 | 与代码的关系 |
|------|------|--------------|
| `current` | 当前实现事实 | 与代码一致；代码变了要同步改本文 |
| `plan` | 尚未实现或未完成 | **不得**据此认为功能已存在 |
| `snapshot` | 某次实施过程的快照 | 符号名可能已过期，查代码前先看 `current/` |
| `superseded` | 已被新文档取代 | 保留供追溯，正文不更新 |
| `archived` | 已无日常检索价值 | 仅作历史证据保留 |

适用范围：

- `current/`、`code-rule/`、`manual/`、`thirdparty/`、`note/` 下每篇文档都在首段声明状态。
- `design/` 的里程碑文档不逐个改状态头：其状态以 [plans/roadmap.md](./plans/roadmap.md) 的版本状态为准，进行中的里程碑在 roadmap 里已标注「进行中」，不要把它当已交付能力对外描述。

历史记录不得删除，也不得改写成「当时就如此」。旧决策被替代时保留原文，标 `superseded` 并指向新记录。

## 阅读顺序

| 你要做什么 | 先读 |
|------------|------|
| 确定产品定位、V1 范围或下一步 | `design/2026-11-16-pi-runtime-integration/step1_product.md` → `plans/roadmap.md` → `design/2026-11-16-pi-runtime-integration/step3_tasks.md` |
| 刚接手项目 | 根 `README.md` → 本文件 → `current/development.md` → `current/01_architecture/architecture.md` |
| 改后端分层代码 | `project-preferences.md` → `current/02_mvc/` → `code-rule/` |
| 改 Agent 调度 / 任务 / 记忆 | `current/04_agent/`（`scheduling_logic` → `task_lifecycle` → `token_compaction`） |
| 改 LLM 接入 | `current/05_llm/`（`configuration` → `request_rules` → `retry_and_error`） |
| 改 / 排查 Pi Runtime | `design/2026-11-16-pi-runtime-integration/step4_contract.md` → `current/04_agent/driver_architecture.md` → `current/development.md`（Pi Runtime 一节）→ `note/decisions/pi-runtime-adoption.md` |
| 排查运行失败 / 待核查 | `current/04_agent/task_lifecycle.md`（§4.4 闸门、§4.5 任务效果）→ `note/decisions/ledger-wiring.md` → `design/2026-11-20-ledger-followups/` |
| 改前端 | `code-rule/frontend.md` → `current/frontend/` → `plans/backlog/frontend_ui_duplication.md` |
| 跑测试 / 排查环境 | `current/07_test/`（`execution_architecture` → `unit_integration_boundary` → `local_env_selfcheck`） |
| 打包发布 | `manual/RELEASE_HANDBOOK.md` → `current/10_release/` → `tauri/README.md` |
| 查历史为什么这么设计 | `note/decisions/` → `note/pitfalls/` → `design/{date}-{feature}/` |

## 索引

### current/ 当前实现事实

- `01_architecture/`：工程架构、服务依赖、前端 Markdown 渲染
- `02_mvc/`：Controller / Service / DAL 开发规范
- `03_dal/`：自动时间字段、SQLite 事务与并发
- `04_agent/`：Driver 架构、调度逻辑、任务生命周期、状态持久化、Token 压缩、job/task 命名
- `05_llm/`：配置指南、Prompt Cache、请求规则、重试与错误分类、Session Header
- `06_i18n/`：国际化设计、Web 实体 i18n 契约
- `07_test/`：测试执行架构、用例设计指南、单元/集成边界、本地环境自查
- `08_debugging/`：轮次与消息排查、Web 布局排查
- `09_tui/`：TUI 布局方案
- `10_release/`：打包方案、演示模式只读
- `12_common/`：实体命名规则
- `frontend/`：前端专项实现说明（团队树编辑器、设置页滚动条等）
- `development.md`：技术栈、仓库结构、启动/停止、测试、日志、运行时目录

### design/ 里程碑设计

- `design/README.md`：设计文档规范（目录与命名规则、新增里程碑流程、版本状态表）
- `design/{date}-{feature}/`：`step1_product.md`、`step2_technical.md`、`step3_tasks.md` 与专项设计

### plans/ 计划

- `plans/roadmap.md`：开头维护当前产品 V1 进度与差距；其后保留历史研发里程碑及设计文档索引
- `plans/backlog/`：未实施的技术债与改造方案（前端去重清单、前端历史改动方案、Agent 体验改进建议）

### note/ 经验

- `note/decisions/`：Driver 方案取舍、调度未初始化闸门
- `note/pitfalls/`：Tool/Tool Result 配对断裂等问题复盘
- `note/archive/`：已完成实施的方案快照、过期草稿

### manual/ 与 thirdparty/

- `manual/DOCKER.md`：Docker 部署
- `manual/RELEASE_HANDBOOK.md`：版本发布操作手册
- `thirdparty/go_simu_terminal.md`：Go 版终端模拟器

## 维护规则

1. 新增内容先判断类型，再选目录；不要为了「看起来完整」建空文档。
2. 当前实现与文档冲突时，以代码、配置、迁移、可复现行为为准；改完代码同步改对应 `current/` 文档。
3. 影响安装、启动、核心功能、技术栈、顶层结构的改动，同步改根 `README.md`。
4. 计划类内容只写进 `plans/` 与未完成里程碑的 `design/` 文档，不写进 `current/`。
5. 影响未来设计的决定、放弃过的方案、重复踩过的坑，写进 `note/`；普通 bug 修复不必记录。
6. 本机路径、测试环境、调试方式写进 `project-preferences.local.md`，**不要**写进可提交文档。
7. 文档内的相对链接必须可用；移动文档时同一提交内修正所有引用（含 `src/`、`tests/`、`tauri/` 里的注释引用）。

## 关于本仓库的定位

本仓是 chp-pi-ai 的个人 fork（`git@github.com:xcdmrCHP/chp-pi-ai.git`），上游为 `alexazhou/TogoSpace`。因此：

- `README.md` 已改为本仓自己的定位，不再引用上游的下载地址、演示站与徽章；上游仍可能有自己的 README，同步代码时不要把它合进来覆盖本仓版本。
- 本目录（`.docs/`）是自己维护的项目知识，允许与上游文档结构不同；拉取上游改动时若发生文档冲突，按本目录的目录职责重新归位，不要退回旧的 `docs/` 平铺结构。
