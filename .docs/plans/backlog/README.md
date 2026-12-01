# 待办与改造方案（backlog）

> 状态：plan。本目录内容**不代表当前实现**，只是待做或部分完成的事项。

这里收集尚未实施、或只完成一部分的改造方案与技术债清单。条目完成后：把结论落到 `.docs/current/`，再把此文标记为已完成或归档到 `.docs/note/archive/`。

## 索引

| 文档 | 主题 | 状态（2026-11-16 核对） |
|------|------|------------------------|
| [rebrand-plan.md](./rebrand-plan.md) | 去品牌化与代码层重命名（待定名称） | plan（未开始） |
| [frontend_ui_duplication.md](./frontend_ui_duplication.md) | 前端基础组件重复清单与去重进度 | plan（进行中，`UiTag` 等已收敛） |
| [agent_experience_improvements.md](./agent_experience_improvements.md) | Agent 运行体验反馈汇总与平台侧改造建议 | plan（建议稿，未逐条立项） |
| [20260409_frontend_ws_state_refactor_plan.md](./20260409_frontend_ws_state_refactor_plan.md) | 前端 WebSocket 状态集中化改造 | plan（第三阶段部分完成） |
| [20260416_theme-schema-refactor-plan.md](./20260416_theme-schema-refactor-plan.md) | 前端主题 schema 重构 | plan |
| [20260424_team_tree_editor_offboard_members_plan.md](./20260424_team_tree_editor_offboard_members_plan.md) | 团队组织树离职成员处理 | plan |
| [20260426_frontend_quality_fix_plan.md](./20260426_frontend_quality_fix_plan.md) | 前端质量问题修复 | plan |
| [20260505_frontend_test_gap_and_tech_debt_plan.md](./20260505_frontend_test_gap_and_tech_debt_plan.md) | 前端测试缺口与技术债治理 | plan |
| [20261201_local_test_env_gaps_plan.md](./20261201_local_test_env_gaps_plan.md) | 本地测试基建与环境缺失项治理（`tests/api` 无法就绪、Windows 单测基线、mypy、跨平台脚本） | plan（P0 已落地，方案 3~8 待决策） |

## 与 design/ 的分工

- 已立项、有产品与技术文档的里程碑 → `.docs/design/{date}-{feature}/`
- 还没立项的零散待办、技术债、体验改进 → 本目录
