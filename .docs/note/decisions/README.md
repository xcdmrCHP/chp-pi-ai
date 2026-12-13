# 重要设计决定

> 状态：current（本索引）；各条目状态见其自身首段。

这里记录**会影响未来维护的设计取舍**：为什么这样分层、为什么选 A 不选 B、当时排除了什么。

不记录普通 bug 修复、纯格式调整、只在单次任务里有价值的排查过程。

## 记录格式

```markdown
> 状态：current | superseded（被 X 取代）

## 背景
## 决策
## 主要原因
## 已知影响
## 替代关系（若有）
```

## 索引

| 文档 | 主题 | 状态 |
|------|------|------|
| [driver_vs_subclass.md](./driver_vs_subclass.md) | 用 `Agent + Driver` 组合而不是每种实现一个 `Agent` 子类 | current |
| [scheduler_init_gate.md](./scheduler_init_gate.md) | 未配置 LLM 时对调度链路加闸门，避免首启即报错并遗留失败态 | current |
| [docs-governance-restructure.md](./docs-governance-restructure.md) | `docs/` → `.docs/` 的知识分层，以及 Agent 规则并入公开偏好 | current |
| [pi-runtime-adoption.md](./pi-runtime-adoption.md) | Pi Runtime 接入决策：SPIKE 结论、真实验收暴露的三个缺陷、当前限制 | current |
| [ledger-wiring.md](./ledger-wiring.md) | 运行账本接线取舍：闸门位置、事件确认顺序、失败闭合、解除语义、任务效果身份 | current |
| [single-developer-product-scope.md](./single-developer-product-scope.md) | 单人程序员产品边界与诊断访问纠偏 | current |
| [review-integration-boundaries.md](./review-integration-boundaries.md) | 审查与集成边界：独立 worktree 合并、回滚只动集成分支、操作者审批仅限 REVIEWING | current |

相关：当前 Driver 实现的说明见 `../../current/04_agent/driver_architecture.md`。
