# 文档治理重构：docs/ → .docs/，Agent 规则 → 公开项目偏好

> 状态：current（已落地）。本记录说明当前 `.docs/` 目录结构的由来，避免未来 Agent 把它「整理回」旧的平铺结构。

## 背景

重构前，仓库的知识分散且类型混杂：

- `rule.md` 同时承担 Agent 规则、仓库结构、启动命令、日志约定、配置约定和文档索引六件事。
- `AGENTS.md` 是指向 `CLAUDE.md` 的符号链接，两者内容与 `rule.md` 完全一致，形成三份同源规则。
- `docs/tech/` 名为「技术文档」，但混入决策记录（`driver_vs_subclass.md`）、踩坑复盘（`tool_tool_result_pairing_issue.md`）、历史方案快照（`turn_runner_as_driver_host.md`，文内自述「勿据此查代码」）。
- `docs/design/` 的 45 个里程碑里，已完成的与进行中的只有零星「（已完成）」标记，无法判断哪篇能当事实用。
- 前端文档有三个入口：`frontend/README.md`、`frontend/docs/development.md`、`frontend/doc/{tech,changes,code_rule}/`。
- 根目录 `task_design.md` 自述「早期草稿，口径已全部过时，请勿据此实现」，却仍在仓库根目录。
- `docs/` 内至少 3 条索引链接失效（`docs/ROADMAP.md`、`docs/RELEASE_HANDBOOK.md`、`docs/go_simu_terminal.md` 均指向不存在的路径）。
- 技术栈口径冲突：`rule.md` 写 Python 3.11+，README 徽章 3.10+，CI 矩阵 3.10/3.11，桌面打包固定 3.11。

## 决策

1. **不再维护 `AGENTS.md` / `CLAUDE.md`**。人机共享的约定集中到 `.docs/project-preferences.md`，其余按信息类型分流到 `.docs/`。
2. **`docs/` 整体迁入 `.docs/`**，并按信息类型分目录：`current/`（事实）、`design/`（里程碑沿革）、`plans/`（计划）、`note/`（经验）、`code-rule/`、`manual/`、`thirdparty/`。
3. **每篇文档首段声明状态**（`current` / `plan` / `snapshot` / `superseded` / `archived`），取代零散的「（已完成）」行内标记。
4. **`docs/design/` 的 45 个里程碑目录不做文件级搬迁**：整树平移保持相对链接有效，只把 `ROADMAP.md` 提到 `plans/roadmap.md`、`设计文档规范.md` 变成 `design/README.md`。
5. **本机信息隔离**：新增 `.docs/project-preferences.local.md`（Git 忽略，`.docs/**/*.local.md`）+ 可提交的 `.example.md` 占位。

## 主要原因

- 目录名对齐 `docs` → `.docs` 的收益只是命名；真正要解决的是**事实/计划/历史混放**，因此按类型分层，而不是只改名字。
- 保留里程碑目录原位，避免 98 篇文件的路径变动与链接断裂；历史价值高的文档不必移动。
- 公开的项目偏好可以进入版本控制并被 fork 继承，而本地环境信息不该进 Git。

## 已知影响

- 所有 `docs/...` 引用已改为 `.docs/...`，涉及 `README.md`、`src/`、`tests/`、`tauri/`、`assets/migrate/` 注释等 39 个文件（`README_EN.md` 已在去品牌化时删除）。
- `.dockerignore` 增加 `.docs/`，避免文档进入镜像构建上下文。
- 文档内部相对链接经脚本校验：189 条相对链接全部可解析。
- `CLAUDE.md` 作为示例文件出现在 `current/07_test/local_env_selfcheck.md` 的 git 演示段中，属历史示例，未改动。

## 替代关系

本记录取代此前分散在 `rule.md` 的「文档索引」章节（现已删除）。目录职责的权威描述见 `.docs/README.md`，约定内容见 `.docs/project-preferences.md`。
