# 开发入口与运行形态（当前实现）

> 状态：current。本文只描述**已经可用**的启动、测试、日志与运行时目录。产品能力与使用方式见根 `README.md`。

## 1. 技术栈

| 类别 | 技术 | 说明 |
|------|------|------|
| 语言 | Python 3.10+（CI 覆盖 3.10 / 3.11；桌面打包固定 3.11）、Go（Go Simu Terminal） | 项目使用仓库内 `.venv` |
| Web 框架 | Tornado | 异步 HTTP + WebSocket |
| 数据校验 | pydantic | 模型校验 |
| 持久化 | peewee + SQLite | 迁移脚本在 `assets/migrate/` |
| LLM 接入 | litellm + 自研 `llmApiUtil` | 兼容 OpenAI / Anthropic 两类协议 |
| TUI | Textual | `tui/` |
| Web 前端 | Vue 3 + Vite + TypeScript | `frontend/`，手写 UI 组件，无第三方组件库 |
| 桌面外壳 | Tauri v2（Rust）+ PyInstaller | `tauri/` |
| Agent 运行时（可选） | Node.js ≥ 22.19 + TypeScript + Pi SDK 1.5.2 | `pi-runtime/`，默认关闭；由 Python 以子进程管理 |

## 2. 仓库结构

```text
chp-pi-ai/
├── .docs/                   # 项目知识（见 .docs/README.md）
├── src/                     # 后端
│   ├── controller/          # HTTP / WebSocket 接口层
│   ├── service/             # 业务逻辑层（agentService/、funcToolService/、roomService.py、schedulerService.py、llmService.py…）
│   ├── dal/                 # 数据访问层
│   ├── model/               # 数据定义（coreModel/、dbModel/…）
│   ├── util/                # 通用工具
│   ├── backend_main.py      # 后端入口
│   ├── desktopEntry.py      # Tauri 桌面 sidecar 入口
│   ├── appPaths.py          # 运行时路径（STORAGE_ROOT / ASSETS_DIR）
│   ├── constants.py         # 常量
│   └── route.py             # 路由配置
├── frontend/                # Web 前端（Vue 3）
├── tui/                     # 终端前端（Textual）
├── tauri/                   # 桌面外壳（Rust）+ 打包脚本，说明见 tauri/README.md
├── pi-runtime/              # Pi Agent Runtime（Node + TypeScript，默认不启用）
├── assets/                  # 静态资源（preset、i18n、migrate、skills、icons、execute）
├── scripts/                 # 启停、测试、构建、校验脚本
├── tests/                   # unit / integration / lifecycle / api / e2e / real
├── dev_storage_root/        # 开发模式运行数据（自动生成，已忽略）
└── 根目录配置                # Dockerfile、pytest.ini、mypy.ini、requirements.txt 等
```

## 3. 启动与停止

### 后端

```bash
# 前台运行（开发）
.venv/bin/python3 src/backend_main.py [--config-dir config] [--port 8180]

# 后台运行 / 停止 / 看状态
./scripts/start_backend.sh [--config-dir ...] [--port ...]
./scripts/stop_backend.sh
```

默认端口 8180（Docker 镜像内为 7180，由 `CHP_PI_AI_PORT` 指定）。

### TUI 前端

```bash
.venv/bin/python3 tui/tui_main.py [--base-url http://127.0.0.1:8180] [--config ~/.chp-pi-ai/setting.json]
./scripts/start_tui.sh [--base-url ...] [--config ...]
./scripts/stop_tui.sh
```

### Web 前端

```bash
cd frontend
npm install
npm run dev            # 默认经 Vite 代理连 127.0.0.1:8180
VITE_API_BASE_URL=http://127.0.0.1:8180 npm run dev   # 指定后端地址
```

### 桌面应用（Tauri）

```bash
cd tauri && npm install && npm run dev     # debug 构建直接跑 src/desktopEntry.py
python3 tauri/scripts/build_desktop.py [--arch arm64|x86_64] [--action ...]
```

- 桌面后端由 `CHP_PI_AI_DESKTOP=1` 标识：强制监听 `127.0.0.1`、强制开启 token 鉴权。
- Rust 管理 `~/.chp-pi-ai/desktop.json`（端口 + token），Python 管理 `setting.json`。
- 桌面日志汇聚在 `~/.chp-pi-ai/logs/desktop/desktop.log`；细节见 `tauri/README.md`。

### Pi Runtime（可选）

`pi-runtime/` 是 Node + TypeScript 的 sidecar，承载 Pi SDK 的模型对话与工具循环。
由 Python 以子进程方式拉起，**默认不启动**。

启用条件：

1. 构建产物存在：`cd pi-runtime && npm install && npm run build`
2. Node >= 22.19（或设置 `CHP_PI_AI_NODE_BIN` 指向具体二进制）
3. `setting.json` 中 `pi_runtime.enabled=true`；`model_mode=real` 时给 `pi_runtime.model_ref`
   （形如 `provider/model`，从 `~/.pi/agent/models.json` 解析，密钥不用抄进 setting.json）
   或直接用 `pi_runtime.model` + `base_url` + `api_key`

启停行为：

- 端口由内核分配（不使用 8181，那是 Tauri devUrl），token 每次随机生成且不落盘
- 就绪判据是子进程 stdout 的 `[PI-RUNTIME] READY` 行；超时或提前退出会报错
- 停机由 `backend_main` 在 `agentService.shutdown()` 之后触发，先关 stdin 再兜底强杀
- 未启用时 `get_endpoint()` 返回 `None`；此时使用 `pi` 驱动的 Agent 启动即报错，不会静默降级

会话与驱动：

- 会话由 Pi `SessionManager` 持久化（JSONL，`STORAGE_ROOT/data/pi-sessions/sessions/<agent_id>/`），
  `agent_id → 会话文件` 的映射在同目录的 `sessions.index.json`。删掉映射等于让所有 Agent 失忆；
  数据库 `pi_sessions` 另存一份映射（当前是跟随记录，权威化设计见 2026-11-20-ledger-followups）。
- 运行事件在 Node 侧还有一份本地缓冲：`STORAGE_ROOT/data/pi-sessions/run-events/<run_id>.jsonl`，
  用于运行时崩溃后回放尚未被 Python 拉走的事件；Python 确认落库后才清理，超过 7 天的残留由启动时清理。
- 运行账本表（迁移 0023/0024，0025 补效果状态索引，0026 补效果业务身份列）：`pi_sessions`、
  `agent_run_leases`、`task_runs`、`task_attempts`、`tool_invocations`、`task_effects`、`run_events`。
  其中 `task_effects` 由 `update_task` 的真实状态流转写入；`task_attempts` 仍无业务写入方。
- 项目与交付相关表（迁移 0027–0031）：`projects`、`repositories`、`task_worktrees`、
  `repository_locks`、`integration_batches`/`integration_items`、`documents`/`document_versions`。
  本地集成由 `setting.integration` 控制（默认关闭，冲突不自动解决）。
- 本版本只有 `pi` 一个驱动；存量 Agent 由迁移 `0022` 归一。传历史驱动名（native / tsp / claude_sdk）
  会在创建驱动时直接报错。
- 运行诊断：`/runs/list.json`、`/runs/<run_id>.json`、`/runs/<run_id>/events.json` 是只读白名单接口
  （页大小默认 50、上限 200，完整性恒为 `unknown`）；Web 端在「运行诊断」（`#/diagnostics/runs`）页面。
- 租约与结算：认领时由 `agent_run_leases` 分配 `lease_epoch`，运行期间每 `LEASE_TTL_SECONDS/3` 续期；
  工具执行前读库确认所有权，终态写入带代次条件。账本不可读时认领与待核查闸门都拒绝执行。
- 容器执行：Pi 的命令/文件工具由 `containerExecService` 代理到受控 Docker 容器。
  需在 `setting.json` 开 `agent_container.enabled`，默认 `network=none`、1 核 / 2G / 256 进程、
  uid 1000；镜像缺该 uid 时改 `agent_container.user` 或留空。

自检：

```bash
cd pi-runtime && npm run build && node scripts/smoke.mjs
.venv/bin/python -m pytest tests/unit/test_pi_runtime_service.py -q
```

## 4. 测试

```bash
./scripts/run_tests.sh                    # 默认：unit + integration + lifecycle，并行、无覆盖率
./scripts/run_tests.sh --cov              # 覆盖率（src + tui）
./scripts/run_tests.sh --serial           # 串行排查
./scripts/run_tests.sh tests/unit         # 指定目录
./scripts/run_tests.sh -k "test_name"     # pytest 透传
./scripts/run_tests.sh tests/api          # API 测试需显式指定（启动真实后端 + Mock LLM）
```

- 默认范围不含 `tests/api`。实测全量默认套件串行约 13 分钟（2471 passed / 1 xfailed，`fd66af4b` 基线）；装了 `pytest-xdist` 后并行明显更快。
- `pytest-xdist` / `pytest-timeout` **不在** `requirements.txt` 里，CI 装完依赖后额外安装。本地缺失时 `run_tests.sh` 会自动退化为串行并给出提示，不会直接报错退出。
- API 测试会绑定 `127.0.0.1` 端口启动 mock 服务，沙盒环境通常需要先提权。
- 类型检查：`./scripts/run_mypy.sh`；版本号一致性：`python3 scripts/verify_versions.py`。

### 本地 Python 版本

- 目标版本以 CI 为准：3.10 / 3.11；`mypy.ini` 固定 `python_version = 3.11`，桌面打包固定 3.11。
- 建议用 3.11 建 `.venv`（验证本节时的环境为 CPython 3.11.16，`requirements.txt` 全量安装后 `.venv` 约 492MB）。
- 系统 Python 比目标版本新很多（如 3.14）时，部分依赖（mypy 等）会退化为纯 Python 实现，行为与 CI 不一致；不要用系统解释器直接跑测试。

## 5. 日志

后端日志位于 `STORAGE_ROOT/logs/backend/`：

- 全局：`backend.log`，告警：`backend_warning.log`
- 分模块：`entry/*.log`、`controller/*.log`、`service/*.log`、`util/*.log`（含 `util/llm_api.log`）
- 轮转：`RotatingFileHandler`，100MB × 3 份
- 是否同时进入全局日志由 `src/util/logUtil.py` 的 `BACKEND_LOG_CONFIG.global` 决定

## 6. 运行时目录（STORAGE_ROOT）

| 运行模式 | STORAGE_ROOT |
|----------|--------------|
| 打包模式（PyInstaller frozen / Tauri 桌面） | `~/.chp-pi-ai/` |
| 开发模式（直接运行源码） | `repo/dev_storage_root/`（已忽略） |
| Docker | 容器内 `/storage`，由环境变量 `STORAGE_ROOT` 指定（优先级最高） |

```text
STORAGE_ROOT/
├── setting.json        # 运行配置（Python 拥有）
├── desktop.json        # 桌面端口 + token（Rust 拥有，仅桌面形态）
├── data/               # SQLite 数据库
├── logs/
│   ├── backend/        # 后端日志
│   └── desktop/        # 桌面外壳日志（仅桌面形态）
└── workspace/          # Agent 工作目录
```

`src/backend_main.py` 启动后会 `chdir` 到 `src/`，仓库内相对路径读取逻辑以此为基准。

## 7. 命名与环境变量（改名后）

| 项 | 当前值 | 旧名（仍兼容读取） |
|----|--------|------------------|
| 产品名 | `chp-pi-ai` | `TogoSpace` |
| 用户数据目录 | `~/.chp-pi-ai` | `~/.togospace`（新目录不存在时回退） |
| 后端可执行文件 | `chp-pi-ai-backend` | `TogoSpace-backend` |
| bundle identifier | `com.chp-pi-ai.desktop` | `com.togospace.desktop` |
| 环境变量前缀 | `CHP_PI_AI_*` | `TOGOSPACE_*` |
| Docker 端口变量 | `CHP_PI_AI_PORT` | `TOGO_PORT` |
| 容器归属 label | `com.chp-pi-ai.container_record_id` | `com.togospace.container_record_id`（校验时一并认） |
| stdout marker 前缀 | `[CHP-PI-AI] ` | `[TOGO] ` |
| PyInstaller spec | `scripts/chp_pi_ai_desktop.spec` | `scripts/togo_desktop.spec` |

兼容策略只在**读取侧**做（环境变量、数据目录、容器 label），写入侧一律用新名。
旧数据目录不做自动搬迁：新目录不存在且旧目录存在时直接用旧目录，避免搬错难以恢复。

## 8. 配置读取

- preset（预置 RoleTemplate / Team）固定从 `assets/preset/` 读取，不可通过参数指定，随源码提交。
- 运行配置默认读 `STORAGE_ROOT/setting.json`；`--config-dir <dir>` 可指定其他目录（目录下需有 `setting.json`）。
- 配置项含义见 `.docs/current/05_llm/configuration.md`；用户视角的配置说明由后端自动同步到 `setting.README.md`。

## 9. 双前端

- `tui/`：仓库内原生终端前端，适合本地排障、终端观察与自动化操作。
- `frontend/`：仓库内 Web 前端，面向浏览器场景，前后端同仓库维护。
- 两个前端消费同一套后端 API（HTTP + WebSocket），功能目标一致、交互形态不同；新增后端能力时两边都要考虑是否跟进。
