# 去品牌化与重命名方案

> 状态：done（已于 2026-11-16 实施）。本文件保留为改名决策与实施清单，**当前命名以
> `.docs/current/development.md` §7 为准**。名称 `chp-pi-ai` 仍属暂定，再次改名按本文分层顺序重做。

## 背景

本仓从上游原项目 fork 而来（`upstream` remote 指向原项目）。当前状态：

- 对外入口（README、Docker 手册、发布手册、更新检查、前端更新提示）已不再指向上游渠道，改指本 fork 自己的仓库。
- 代码内部原有上游命名（桌面产品名、bundle identifier、Rust crate 名、环境变量前缀、用户数据目录、i18n 文案、容器标签）已于本次改名为 `chp-pi-ai`。

旧名只保留**读取侧**兼容（环境变量、数据目录、容器 label），写入侧一律新名。完整命名与兼容矩阵见 `.docs/current/development.md` §7。

## 已定的名称

**新名称：`chp-pi-ai`（暂定）。** 名称同时决定：

- 可执行文件名、桌面产品名、DMG 名
- bundle identifier（`com.<name>.desktop`）
- 环境变量前缀（现为 `CHP_PI_AI_`）
- 用户数据目录（现为 `~/.chp-pi-ai`）
- Docker 镜像名与容器标签前缀（现为 `com.chp-pi-ai.*`）

## 改动清单（按风险从低到高）

### 第 1 层：纯展示文案（低风险）

| 位置 | 现状 |
|------|------|
| `assets/i18n/zh-CN.json`、`assets/i18n/en.json` | `port_in_use` 等文案里出现旧名 |
| `frontend/src/locales/*.json` | 工作目录占位示例里出现旧数据目录路径 |
| `tauri/src-tauri/tauri.conf.json` | `productName`、窗口 `title` |
| `.github/workflows/release.yml` | Release 标题用旧名 |
| `Dockerfile` | 已改为中性描述 |

影响：只影响显示，不影响数据与部署。

### 第 2 层：构建产物名（中风险）

| 位置 | 现状 |
|------|------|
| `tauri/src-tauri/tauri.conf.json` | `mainBinaryName` / 产物名 |
| `tauri/scripts/build_backend.py` | `chp-pi-ai-backend` 目录与可执行名 |
| `tauri/scripts/build_desktop.py` | `.app` 名、DMG 名、卷名、staging 前缀 |
| `tauri/scripts/chp_pi_ai_desktop.spec`、`scripts/chp_pi_ai_desktop.spec` | spec 文件名与内部引用 |
| `.github/workflows/build-desktop.yml` | 后端产物路径校验 |
| `tauri/package.json`、`tauri/package-lock.json` | `name: chp-pi-ai-tauri` |
| `tauri/src-tauri/Cargo.toml` | crate `name`、`[lib] name`、`[[bin]] name` |

影响：CI 与签名脚本需同步改；已发布的旧 DMG 不受影响。

### 第 3 层：标识符与运行时契约（高风险）

| 位置 | 现状 | 迁移考虑 |
|------|------|----------|
| `tauri/src-tauri/tauri.conf.json` | `identifier: com.chp-pi-ai.desktop` | 改了会被系统视为另一个 App：旧 App 的偏好设置、钥匙串、更新关系都断 |
| 环境变量 | `CHP_PI_AI_DESKTOP`、`CHP_PI_AI_RUN_ENV`、`CHP_PI_AI_SKIP_BACKEND_BUILD`、`CHP_PI_AI_FRONTEND_DEBUG`、`CHP_PI_AI_LOGIN_SHELL_*`、`CHP_PI_AI_TEST_DOCKER` | 改名需同时改代码、Dockerfile、workflows、测试；旧环境变量建议保留一段兼容读取 |
| 用户数据目录 | `~/.chp-pi-ai` | 改名后老用户数据「消失」，需要一次性迁移或回退兼容 |
| `src/appPaths.py` | 打包模式 `~/.chp-pi-ai` | 同上，迁移逻辑放这里 |
| 容器标签 | `com.chp-pi-ai.container_record_id` | 已存在宿主机上的容器会找不到，需要兼容旧标签读取 |
| `frontend/src/utils/desktopLog.ts` | `localStorage['chp-pi-ai.debug']` | 用户级调试开关，影响很小，但要一起改 |

## 建议实施顺序

1. 定名称。
2. 第 1 层一次改完并提交（可独立回滚）。
3. 第 2 层改完，跑一次 CI 桌面构建验证产物名与签名路径。
4. 第 3 层单独一个提交，并同时实现：旧环境变量兼容读取、`~/.chp-pi-ai` → 新目录的一次性迁移、旧容器标签兼容。
5. 全部完成后再更新 `.docs/current/development.md`、`tauri/README.md`、`.docs/current/10_release/packaging_design.md` 中的路径与命名。

## 不打算做的事

- 不改仓库 URL（`xcdmrCHP/chp-pi-ai`），改名只针对产品标识。
- 不重写上游的 `LICENSE` 署名：MIT 要求保留原始版权声明。
- 不改 `assets/migrate/*.sql` 历史迁移文件内容（已执行的迁移不能改）。

## 实施结果（2026-11-16）

三层一次性完成，共改动 65 个文件：

| 层 | 实际改动 |
|----|----------|
| 文案 | `assets/i18n/*.json`、`frontend/src/locales/*.json`、`frontend/index.html`、`frontend/splash.html`、`tauri.conf.json`（`productName`、窗口 title）、`tray.rs`、`release.yml` |
| 构建产物 | `chp-pi-ai-backend`、`chp-pi-ai.app`/`chp-pi-ai_<ver>_<arch>.dmg`、`scripts/chp_pi_ai_desktop.spec`、`chp-pi-ai-tauri` 包名、Cargo `name`/`[lib] name`/`[[bin]] name` |
| 标识符 | `com.chp-pi-ai.desktop`、`CHP_PI_AI_*` 环境变量、`~/.chp-pi-ai` 数据目录、`com.chp-pi-ai.container_record_id` 容器 label、`localStorage['chp-pi-ai.debug']`、`[CHP-PI-AI] ` stdout marker、uuid5 命名空间串 |

额外改动：`frontend/public/togospace-icon.png` → `chp-pi-ai-icon.png`。

读取侧兼容（旧名仍可用）：

- `appPaths.IS_DESKTOP_MODE`：`CHP_PI_AI_DESKTOP` 或 `TOGOSPACE_DESKTOP`
- `desktopEntry`：四个桌面参数变量均支持旧名
- `_detect_run_env`：`CHP_PI_AI_RUN_ENV` 或 `TOGOSPACE_RUN_ENV`
- 数据目录：`~/.chp-pi-ai` 不存在且 `~/.togospace` 存在时用旧目录
- `_label_matches`：新旧 label 一并认

验证（全部在本机实跑）：

| 项 | 结果 |
|----|------|
| Python 默认套件 | 2301 passed / 1 xfailed |
| mypy | 150 files, no issues |
| 前端 `npm run build`（含 vue-tsc） | 通过 |
| 前端 vitest | 459 passed |
| `cargo check` / `cargo build` / `cargo test --lib` | 通过 / 37 tests passed |
| PyInstaller 后端打包 | 产 `chp-pi-ai-backend`，168MB onedir |
| 桌面 sidecar 直跑 | `[CHP-PI-AI] READY`，无 token 401、带 token 200 |
| Tauri 外壳 | 拉起后端、建主窗、父进程退出后后端 code=0 优雅退出 |
| Docker 镜像 | 构建成功，容器 `healthy`，`/system/status.json` 正常 |

未完成：macOS 的 `.app`/DMG 打包与签名公证只能在 macOS 上验证，本次未跑。
