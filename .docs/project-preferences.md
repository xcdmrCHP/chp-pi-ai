# 项目偏好（公开约定）

> 状态：current（项目偏好，已确认的约定）

本文件是本仓**唯一稳定的人机共享约定入口**：人类开发者与 AI Agent 都按这里的规矩改代码。

> 本仓不维护 `AGENTS.md` / `CLAUDE.md`。历史上的 Agent 规则已并入本文件与 `.docs/` 其余文档：
> 事实看 `.docs/current/`，计划看 `.docs/plans/`，经验看 `.docs/note/`，细则看 `.docs/code-rule/`。

这里只写**已经确认的约定**，不写「也许应该这样」。没有确认过的偏好不要凭少量代码样本臆测补进来。

---

## 产品边界（用户已明确）

- 使用者是单人程序员，一人拥有本地或自托管实例，并组织多个 Agent；Team、Dept、成员表示 Agent 组织，不是人类账号或租户。
- 不建设多账号、RBAC、人类团队管理或独立运维账号。同一用户负责操作、审批和运行诊断；不以多用户授权体系作为诊断功能前置条件。
- 单人使用不取消实例 Token 认证、回环地址/Origin 检查、Agent 工具与资源权限或危险操作审批；远程 push 仍需单独明确授权。
- 产品 V1 指“chp-pi-ai 首个可用产品版本”，以本地 Web 的需求、计划、并行编码、审查和本地集成闭环验收；不等于历史 V1/V29 或软件版本号，不新增面向用户的 CLI。
- 产品范围与验收看[产品蓝图](./design/2026-11-16-pi-runtime-integration/step1_product.md)，实施状态看[路线图](./plans/roadmap.md)；本节不把目标声明为当前实现。

## 1. 分层依赖

设计原则：高内聚、低耦合。依赖方向只允许 `controller → service → dal → model → util`，禁止下层反向依赖上层。

| 层 | 可 import | 职责 |
|----|-----------|------|
| `controller` | `service` + `dal` + `model` + `util` + 标准库 + 第三方 | 接口层（HTTP / WebSocket），负责请求编排与响应 |
| `service` | `dal` + `model` + `util` + 标准库 + 第三方 | 有状态业务逻辑 |
| `dal` | `model` + `util` + 标准库 + 第三方 | 数据访问层，封装数据库操作 |
| `model` | `util` + 标准库 + 第三方 | 数据定义，不写业务流程 |
| `util` | 标准库 + 第三方 | 通用工具，不依赖 `model` / `service` |

- 同层之间可以互相引用。
- 新增跨层便利函数时，先确认它应该落在哪一层，不要把业务逻辑塞进 `util` 换取「哪里都能调」。
- 分层细节与各层写法见 `.docs/current/01_architecture/architecture.md`、`.docs/current/02_mvc/`。

## 2. 接口实现约定

- 后端返回数据尽量复用已有数据对象与其自动序列化能力，**不要**手动把字段一个个拆出来再拼 JSON。
- 不要为了前端方便在后端拼兼容字段或不必要的冗余字段；接口只返回符合业务逻辑的数据，展示问题由前端解决。

## 3. Git 约定

**提交**

- 开发完成后不要自动提交，等用户明确说「提交」或「commit」再执行。
- commit message 用英文，不添加 `Co-Authored-By` 行，不署 AI Agent 名。
- 提交前跑 `python3 scripts/verify_versions.py`（版本号唯一来源是 `src/version.py`）；可选安装钩子：`ln -sf ../../scripts/githooks/pre-commit .git/hooks/pre-commit`。

**仓库结构**

- 前端与后端同仓库维护，`frontend/` 是仓库内普通目录，前后端改动可以一起提交。

**分支策略**

- `master` 只做上游镜像：不接受任何本仓自有改动，同步方式见下。
- `chp/dev` 是本仓自有改动的唯一开发分支（文档重构、去品牌化、功能改动都在这里）。
- 不往 `origin` 推送任何未经确认的内容；推送与发布都等用户明确要求。

同步上游：

```bash
# upstream 指向原项目
git fetch upstream
git checkout master && git merge --ff-only upstream/master && git push origin master
git checkout chp/dev && git merge master
```

`master` 上出现自有改动是错误状态：同步时会出现无意义的冲突，必须先把这些改动挪回 `chp/dev`。

**发布渠道**

- 更新检查、前端更新提示、发布手册的链接一律指向本仓自有仓库（`xcdmrCHP/chp-pi-ai`），不得指向上游发布页。
- 不发布预构建镜像，Docker 镜像由使用者自行构建；CI 的镜像名从 `github.event.repository.name` 推导，不写死。
- 代码层改名已落地（产品名、bundle id、环境变量前缀、用户数据目录、构建产物名），当前命名与兼容矩阵见 `.docs/current/development.md` §7。新增代码一律用 `chp-pi-ai` / `CHP_PI_AI_*`，不要再用旧名。

**冲突处理**

- 禁止擅自用 `git checkout --theirs .` / `git checkout --ours .` 整体放弃一侧改动。
- 冲突必须问用户处理方式（手动合并 / 保留本地 / 使用远程）。
- `git stash` 后若无法自动合并，不要 `git stash drop`，保留 stash 直到用户确认。

## 4. 日志约定

- 统一使用 `src/util/logUtil.py` 的 logger，不直接 `print` 或自建 handler。
- 全部采用 `RotatingFileHandler`（100MB，保留 3 份）。
- 模块日志分文件落到 `STORAGE_ROOT/logs/backend/<模块组>/`，是否同时进入全局 `backend.log` 由 `BACKEND_LOG_CONFIG` 的 `global` 决定。
- `service.agentService` / `service.roomService` / `service.schedulerService` 必须保持 `global`，它们是排障主线。
- 新增模块追加配置项，不要另建日志初始化逻辑。

## 5. 配置与运行时目录约定

- **preset（预置内容）**：`assets/preset/role_templates/*.json`、`assets/preset/teams/*.json`，随源码提交，路径固定不可通过参数指定。
- **config（运行配置）**：`STORAGE_ROOT/setting.json`，用户私有，**不提交**。可用 `--config-dir <dir>` 指定其他目录（目录下需有 `setting.json`）。
- 所有可写目录由 `src/appPaths.py` 的 `STORAGE_ROOT` 统一管理：打包模式 `~/.chp-pi-ai/`，开发模式 `repo/dev_storage_root/`，环境变量 `STORAGE_ROOT` 优先级最高（Docker 场景依赖它）。
- 静态资源 `assets/` 不进 `STORAGE_ROOT`：打包在 `_MEIPASS`，开发在仓库 `assets/`。
- 新增可写目录一律挂在 `STORAGE_ROOT` 下，不要往仓库根目录或用户家目录直接写。

## 6. 测试约定

- 默认范围：`tests/unit` + `tests/integration` + `tests/lifecycle`，通过 `./scripts/run_tests.sh` 运行（默认并行、无覆盖率）。
- `tests/api` 会启动真实后端子进程与 Mock LLM 服务，**不在默认范围**，需显式指定；沙盒环境下通常需要提权才能绑定端口。
- 判定一个用例该放哪一层，按 `.docs/current/07_test/unit_integration_boundary.md`；生命周期测试的判据见 `.docs/current/07_test/execution_architecture.md` §1.2。
- 新增功能同时补测试；只改文档/注释时不必强凑测试。
- 环境相关的「假红」先查 `.docs/current/07_test/local_env_selfcheck.md`，不要直接断定代码坏了。

## 7. 代码细则

| 主题 | 文档 |
|------|------|
| 通用编码规范 | `.docs/code-rule/common_coding_rule.md` |
| 枚举使用 | `.docs/code-rule/enum_conventions.md` |
| Import 规范 | `.docs/code-rule/import_convention.md` |
| Logger 规范 | `.docs/code-rule/logger_convention.md` |
| 前端开发约定（组件复用、`gu-*` 全局样式） | `.docs/code-rule/frontend.md` |
| 前端配色令牌 | `.docs/code-rule/frontend_color_token.md` |

每个函数、组件、Props、枚举、常量、正则和业务分支至少写一行简体中文注释，解释设计意图或特殊考虑，而不是复述代码做了什么。

## 8. 文档约定

- 信息按类型分目录，见 `.docs/README.md`；`current/` 只写事实，计划只写 `plans/` 与未完成里程碑，经验只写 `note/`。
- 每篇文档声明状态（`current` / `plan` / `snapshot` / `superseded` / `archived`）。
- 代码改动让文档失真时，同一提交内修正；移动文档时同步修所有引用。
- 本机路径、测试环境、调试信息写 `.docs/project-preferences.local.md`（已被 Git 忽略），不写进可提交文件。
- 设计文档命名与新增里程碑流程见 `.docs/design/README.md`。

## 9. 禁止事项

- 禁止把 roadmap 或历史 `note` 当作当前实现事实对外描述。
- 禁止在可提交文件中写入密码、Token、私钥、真实用户数据。
- 禁止未经确认修改本文件或 `.docs/` 的目录职责；需要调整时先说明原因与影响范围。
- 禁止用「顺手清理」扩大任务范围：无关文档重构不与功能改动混在同一提交。
