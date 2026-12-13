# chp-pi-ai

面向**单人程序员**的本地 / 自托管多 Agent 开发平台。一个人拥有整个实例，组织多个 Agent 分工、派任务、审查与协作；产品目标是完成“需求 → 计划 → 并行编码 → 审查 → 本地集成”的开发闭环。

Team、Dept、团队和成员均指 Agent 的组织结构，不是人类账号或租户。本项目不建设多账号、RBAC 或人类团队管理；实例认证、Agent 工具权限和危险操作审批继续保留，用户同时是操作者、审批者与诊断使用者。

后端 Python（Tornado + SQLite），Web 控制台 Vue 3，终端界面 Textual，桌面外壳 Tauri。全部运行在自己的机器或自己的服务器上，数据落本地 `STORAGE_ROOT`，不依赖任何托管服务。

> 名称 `chp-pi-ai` 为暂定名。产品名、bundle identifier、环境变量前缀、用户数据目录与构建产物名已统一改为该名；旧名（`TOGOSPACE_*` 环境变量、`~/.togospace` 数据目录、旧容器 label）在读取侧仍然兼容，详见 `.docs/current/development.md` §7。

---

## 能力概览

以下均为当前已实现的能力，实现细节见 `.docs/current/`。

| 能力 | 说明 |
|------|------|
| 群聊 + 私聊 | Agent 按事件自主发言，不需要预先编排流程图 |
| 组织结构 | 多 Agent 团队、部门和层级；Agent 可查询组织与其他 Agent 状态，不涉及多人账号 |
| 结构化任务 | 创建/指派/验收，父子拆解、前置依赖、依赖满足自动推进 |
| 项目与仓库 | 项目可关联零到多个 Git 仓库；任务可绑定项目/仓库；有绑定时删除被拒 |
| 任务 Worktree | 绑定仓库的任务在独立 Git Worktree 中执行（分支 `chp/task-<id>`）；容器开启时为该 run 起临时容器挂载 worktree，跑完删除；终态后可显式清理 |
| 审查与集成 | 任务详情可查看 `git diff` 并审批（通过/打回）；可选本地集成到 `integration/*`（单任务或批次，含回滚；默认关闭）；项目页可查看批次并回滚；仓库级租约锁跨进程、到期可接管 |
| 项目文档知识 | 项目内文档按版本保存：编辑新增版本、历史可回看、默认存库不落盘 |
| 任务事件时间线 | 状态流转与评论统一留痕，可按任务树查看进度 |
| 长期记忆 | 核心铁律常驻 + 普通笔记按需检索 |
| 上下文治理 | 接近上限自动摘要压缩，也可手动压缩，容量条实时可见 |
| 人机协作 | 支持停止与监督消息；Pi 运行中加急尚未接线，不支持时明确拒绝或降级为普通消息 |
| 活动与运行诊断 | 活动/状态推送；Pi Run 事件已落库并接入「运行诊断」页面：运行列表、详情、脱敏事件时间线、显式 WS 订阅与断线补读，以及待核查 job 的人工核查表单 |
| 容器执行 | Pi 通过受控 Docker 容器跑命令、读写文件（`container_bash` 等，默认关闭，需配 `agent_container`） |
| Skill 技能包 | 以 `SKILL.md` 目录按需加载领域知识 |
| 联网搜索 | `web_search` 内置工具 |
| 多模态 | 工具返回的图片可回传模型；主模型不支持视觉时自动兜底 |
| 单一 AI 引擎 | Pi Agent Runtime（Node sidecar，默认关闭）：模型对话、工具循环、会话持久化与上下文压缩都在运行时内完成 |
| 模型配置 | 支持 Pi 模型配置与兼容协议入口；按 Agent 选择模型池、按项目归因成本是 V1 目标，尚未完整实现 |
| 双前端 | Web 控制台与终端界面消费同一套 API |

---

## 首个可用产品版本（V1）

**chp-pi-ai 首个可用产品版本**尚未发布。这里的 V1 是面向单人程序员的产品验收范围，与历史路线图 V1 双 Agent 试验、V29 研发里程碑及 `src/version.py` 软件版本号分别管理，不修改或暗示发布版本。

范围与验收以[产品蓝图](.docs/design/2026-11-16-pi-runtime-integration/step1_product.md)为准，状态与下一步以[路线图](.docs/plans/roadmap.md)为准。V1 要打通真实两仓库的需求、版本化计划、双 Worker 独立 Worktree、测试与审查、本地集成、单人审批、文档知识版本、预算成本与故障恢复；现有聊天和执行账本只是基础。

当前已建 Project/Repository 元数据、任务绑定、任务级 Worktree（宿主与临时容器均可）、仓库级跨进程锁、审查 Diff 与人工审批、本地集成引擎（单任务或批次，含回滚）、项目文档知识（版本只增不改），以及项目页、任务绑定、审查与集成批次界面。

仍缺：版本化需求与计划、结构化决策收件箱、模型/成本归因与预算暂停、Session 数据库权威化、`task_attempts` 业务接线、AI 冲突解决，以及目标环境的端到端与故障演练。运行诊断已含后端分页、HTTP 接口、WS 显式订阅与 Vue 页面；任务效果账本已接入 `update_task` 状态流转，租约支持续期并在工具执行前实时校验所有权，账本不可读时认领与待核查闸门失败闭合。

集成默认关闭（`setting.integration.enabled=false`），开启后默认写入 `integration/*` 分支；修改用户主分支和远程 push 分别须显式授权，任务改动在独立 worktree 中进行，不覆盖用户未提交文件。

V1 优先验收本地 Web 开发闭环；以下源码、Docker、TUI、桌面是已有运行或构建形态，不表示所有平台均已完成 V1 验收。在线策略学习与自动 Skill 发布不进入本版门槛。

---

## 技术栈

| 层 | 技术 |
|----|------|
| 后端 | Python 3.10+（CI 覆盖 3.10/3.11，桌面打包固定 3.11）、Tornado、pydantic、peewee + SQLite |
| LLM | litellm + 自研 `llmApiUtil` |
| Web 前端 | Vue 3 + Vite + TypeScript（手写 UI 组件，无第三方组件库） |
| 终端前端 | Textual |
| Agent 运行时（可选） | Node.js ≥ 22.19 + TypeScript + Pi SDK（`pi-runtime/`，默认关闭） |
| 桌面外壳 | Tauri v2（Rust）+ PyInstaller（Python sidecar） |
| 辅助 | Go 版终端模拟器（Go Simu Terminal） |

---

## 目录结构

```text
.
├── src/          # 后端：controller / service / dal / model / util
├── frontend/     # Web 控制台（Vue 3）
├── tui/          # 终端界面（Textual）
├── tauri/        # 桌面外壳与打包脚本，见 tauri/README.md
├── assets/       # preset、i18n、migrate、skills、icons、execute
├── scripts/      # 启停、测试、构建、校验脚本
├── tests/        # unit / integration / lifecycle / api / e2e / real
├── pi-runtime/   # Pi Agent Runtime（Node sidecar，默认关闭；见 .docs/current/development.md）
├── .docs/        # 项目知识，见 .docs/README.md
└── dev_storage_root/   # 开发模式运行数据（自动生成，已忽略）
```

分层依赖只允许 `controller → service → dal → model → util`，约定见 `.docs/project-preferences.md`。

---

## 快速开始

### 源码运行

```bash
git clone git@github.com:xcdmrCHP/chp-pi-ai.git
cd chp-pi-ai

python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# 后端（默认 8180）
./scripts/start_backend.sh

# Web 控制台
cd frontend && npm install && npm run dev
```

首次启动后打开设置页配置模型服务，再初始化团队。

### Docker（自建镜像）

本仓不提供预构建镜像，镜像自己构建：

```bash
docker build -t chp-pi-ai:local .

docker run -d \
  --name chp-pi-ai \
  -p 7180:7180 \
  -v ~/chp-pi-ai-data:/storage \
  chp-pi-ai:local
```

容器内 `/storage` 是运行数据目录，必须挂载出来。更多参数见 [Docker 部署指南](.docs/manual/DOCKER.md)。

### 桌面应用

桌面包需要自己构建（macOS 签名与公证需本地证书）：

```bash
cd tauri && npm install && npm run dev          # 开发
python3 tauri/scripts/build_desktop.py          # 构建安装包
```

细节见 `tauri/README.md`。

### 终端界面

```bash
./scripts/start_tui.sh [--base-url http://127.0.0.1:8180]
```

### 测试

```bash
./scripts/run_tests.sh              # unit + integration + lifecycle，默认并行
./scripts/run_tests.sh --cov        # 覆盖率
./scripts/run_tests.sh tests/api    # API 测试需显式指定
```

`tests/api` 会启动真实后端子进程与 Mock LLM 服务，需要绑定 `127.0.0.1` 端口；沙盒环境通常要先提权。

---

## 配置与数据

| 类别 | 路径 | 是否提交 |
|------|------|----------|
| 预置角色/团队 | `assets/preset/` | 是 |
| 运行配置 | `STORAGE_ROOT/setting.json` | 否 |
| 数据库、日志、Agent 工作区 | `STORAGE_ROOT/{data,logs,workspace}/` | 否 |
| Pi Session（启用 Pi Runtime 时） | `STORAGE_ROOT/data/pi-sessions/` | 否 |

`STORAGE_ROOT` 在开发模式默认是仓库内 `dev_storage_root/`，打包与桌面模式是用户数据目录，可用环境变量覆盖（Docker 用 `/storage`）。

---

## 当前限制（Pi Runtime 相关）

Pi Runtime 默认关闭；启用后有以下已知限制，细节见
[接入契约 §10-§12](.docs/design/2026-11-16-pi-runtime-integration/step4_contract.md)：

| 限制 | 影响 |
|------|------|
| 调度需推理路径就绪 | Pi-only 团队需启用 Runtime、配置真实模型并使运行时就绪；兼容调度判断仍保留项目 LLM 通路，不表示旧驱动重新可用 |
| 加急（运行中插话）未接线 | 不支持的直接加急请求会明确拒绝；工具发消息路径会说明降级为普通消息 |
| 对话不写入项目 history | 只有 `send_chat_msg` 的发言落房间消息，模型对话过程不在历史面板 |
| 工具运行上下文在内存 | 会话映射、租约、运行记录、工具回执、事件与任务效果已落库；Session 仍由 Node 选择，`task_attempts` 尚无业务写入方，未知副作用需先核查 |
| 所有权与效果阻断已收口 | 租约支持续期与工具执行前实时校验，结算按代次条件写入；账本不可读时认领/待核查闸门失败闭合。目标环境故障演练仍待做 |
| 运行诊断的完整性仍未知 | 分页默认 50/最大 200 条，完整性固定报告 `unknown`；时间线只证明“已提交事件”，不能证明没有副作用，人工核查需外部依据 |
| 集成默认关闭且无 AI 冲突解决 | `integration.enabled` 与 `integration.conflict.enabled` 默认 false；冲突只记录并保留现场，不会自动改写 |
| 容器执行需显式开启 | `agent_container.enabled=false` 时工具不暴露；开启后默认不出网、限 1 核/2G/256 进程 |
| 只有 Pi 一个驱动 | 存量 Agent 由迁移 0022 归一；传旧驱动名会直接报错 |
| 桌面双架构包体未实测 | Docker 形态已实测；macOS 包只做了脚本与资源布局验证 |

---

## 文档

- [文档地图](.docs/README.md)：目录职责、状态图例、按任务查阅的顺序
- [开发入口与运行形态](.docs/current/development.md)：启动、测试、日志、运行时目录
- [项目偏好](.docs/project-preferences.md)：分层依赖、接口风格、Git 流程、测试约定
- [当前系统架构](.docs/current/01_architecture/architecture.md)
- [Agent 调度与任务生命周期](.docs/current/04_agent/)
- [LLM 配置](.docs/current/05_llm/)
- [Pi Runtime 接入契约](.docs/design/2026-11-16-pi-runtime-integration/step4_contract.md)（含当前限制）
- [运行账本后续设计](.docs/design/2026-11-20-ledger-followups/)（事件推送 / 任务副作用身份 / 会话账本权威化，查询基础已落地，其余按各设计状态推进）
- [首个可用产品版本范围与验收](.docs/design/2026-11-16-pi-runtime-integration/step1_product.md)
- [路线图与实施状态](.docs/plans/roadmap.md)（区分产品 V1 与历史里程碑）
- [版本发布手册](.docs/manual/RELEASE_HANDBOOK.md)

---

## 分支与上游同步

| 分支 | 用途 | 是否接受直接改动 |
|------|------|------------------|
| `master` | 与上游原项目保持一致的镜像分支 | 否，只从上游同步 |
| `chp/dev` | 本仓全部自有改动（文档重构、去品牌化、后续开发） | 是 |

同步上游：

```bash
git fetch upstream
git checkout master && git merge --ff-only upstream/master && git push origin master
git checkout chp/dev && git merge master    # 把上游更新带进开发线
```

`upstream` remote 指向原项目。自有改动不要提交到 `master`，否则下次同步必然冲突。

---

## 许可证

[MIT](LICENSE)。版权声明见 `LICENSE` 原文，本项目保留上游原始署名。
