# 踩坑记录

> 状态：current（本索引）；各条目状态见其自身首段。

这里记录**容易重复踩到**的问题：症状、为什么容易误判、正确做法。目标读者是下一次遇到同样现象的维护者。

普通 bug 修复不必记录；只有在「不知道这段历史就会再次踩坑」时才写。

## 记录格式

```markdown
## 症状
## 为什么容易误判
## 根因
## 正确做法
## 自查方法
```

## 索引

| 文档 | 主题 | 相关代码 |
|------|------|----------|
| [tool_tool_result_pairing_issue.md](./tool_tool_result_pairing_issue.md) | 手动取消导致 `tool_call` 与 tool result 配对断裂 | `src/service/agentService/` |
| [git-add-removes-missing-lfs-files.md](./git-add-removes-missing-lfs-files.md) | LFS 内容缺失时 `git add -A` 会把文件提交成删除 | `assets/execute/gtsp/`、`.gitattributes` |
| [chat-flow-timing-flaky.md](./chat-flow-timing-flaky.md) | 测试文件顶层导入重模块 → forked 子进程变慢 → `test_chat_flow` 时序断言偶发失败 | `tests/base.py`、`tests/unit/` |
| [backend-main-single-instance-oserror.md](./backend-main-single-instance-oserror.md) | PID 检查把 `ProcessLookupError` 放宽成 `OSError`，连 `PermissionError` 一起放过，单实例保护失效 | `src/backend_main.py` |

环境类「假红」陷阱不在这里，见 `../../current/07_test/local_env_selfcheck.md`。
