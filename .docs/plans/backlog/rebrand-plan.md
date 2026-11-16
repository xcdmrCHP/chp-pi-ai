# 去品牌化与重命名方案

> 状态：plan（未实施）。本文件描述**要做但还没做**的改名工作，不代表当前代码已经改名。

## 背景

本仓从上游原项目 fork 而来（`upstream` remote 指向原项目）。当前状态：

- 对外入口（README、Docker 手册、发布手册、更新检查、前端更新提示）已不再指向上游渠道，改指本 fork 自己的仓库。
- 但代码内部的品牌标识仍然是上游命名：桌面产品名、bundle identifier、Rust crate 名、环境变量前缀、用户数据目录、i18n 文案、容器标签。

要做到「不再有旧品牌」，需要一次跨语言、跨配置的重命名，且必须考虑已有部署与已有用户数据的迁移。

## 待定前提

**新名称尚未确定。** 名称定下来之前，下列改动不应开始，否则要改两遍。名称同时决定：

- 可执行文件名、桌面产品名、DMG 名
- bundle identifier（`com.<name>.desktop`）
- 环境变量前缀（现为 `TOGOSPACE_`）
- 用户数据目录（现为 `~/.togospace`）
- Docker 镜像名与容器标签前缀（现为 `com.togospace.*`）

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
| `tauri/scripts/build_backend.py` | `TogoSpace-backend` 目录与可执行名 |
| `tauri/scripts/build_desktop.py` | `.app` 名、DMG 名、卷名、staging 前缀 |
| `tauri/scripts/togo_desktop.spec`、`scripts/togo_desktop.spec` | spec 文件名与内部引用 |
| `.github/workflows/build-desktop.yml` | 后端产物路径校验 |
| `tauri/package.json`、`tauri/package-lock.json` | `name: togospace-tauri` |
| `tauri/src-tauri/Cargo.toml` | crate `name`、`[lib] name`、`[[bin]] name` |

影响：CI 与签名脚本需同步改；已发布的旧 DMG 不受影响。

### 第 3 层：标识符与运行时契约（高风险）

| 位置 | 现状 | 迁移考虑 |
|------|------|----------|
| `tauri/src-tauri/tauri.conf.json` | `identifier: com.togospace.desktop` | 改了会被系统视为另一个 App：旧 App 的偏好设置、钥匙串、更新关系都断 |
| 环境变量 | `TOGOSPACE_DESKTOP`、`TOGOSPACE_RUN_ENV`、`TOGOSPACE_SKIP_BACKEND_BUILD`、`TOGOSPACE_FRONTEND_DEBUG`、`TOGOSPACE_LOGIN_SHELL_*`、`TOGOSPACE_TEST_DOCKER` | 改名需同时改代码、Dockerfile、workflows、测试；旧环境变量建议保留一段兼容读取 |
| 用户数据目录 | `~/.togospace` | 改名后老用户数据「消失」，需要一次性迁移或回退兼容 |
| `src/appPaths.py` | 打包模式 `~/.togospace` | 同上，迁移逻辑放这里 |
| 容器标签 | `com.togospace.container_record_id` | 已存在宿主机上的容器会找不到，需要兼容旧标签读取 |
| `frontend/src/utils/desktopLog.ts` | `localStorage['togospace.debug']` | 用户级调试开关，影响很小，但要一起改 |

## 建议实施顺序

1. 定名称。
2. 第 1 层一次改完并提交（可独立回滚）。
3. 第 2 层改完，跑一次 CI 桌面构建验证产物名与签名路径。
4. 第 3 层单独一个提交，并同时实现：旧环境变量兼容读取、`~/.togospace` → 新目录的一次性迁移、旧容器标签兼容。
5. 全部完成后再更新 `.docs/current/development.md`、`tauri/README.md`、`.docs/current/10_release/packaging_design.md` 中的路径与命名。

## 不打算做的事

- 不改仓库 URL（`xcdmrCHP/chp-pi-ai`），改名只针对产品标识。
- 不重写上游的 `LICENSE` 署名：MIT 要求保留原始版权声明。
- 不改 `assets/migrate/*.sql` 历史迁移文件内容（已执行的迁移不能改）。
