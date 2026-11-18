# test_chat_flow 的时序断言在全量长跑后偶发失败

> 状态：current（**已定位并修复**）。修复点是几处硬编码等待上限，不是业务逻辑。

## 现象

全量跑 `./scripts/run_tests.sh`（unit + integration + lifecycle，串行）时偶发：

```
FAILED tests/integration/test_chat_flow/test.py::TestIntegrationMultiAgentChat::test_scheduler_terminates_after_max_rounds
ERROR  tests/integration/test_chat_flow/test.py::TestIntegrationMultiAgentChat::test_cancelled_tool_result_is_skipped
ERROR  ... 其余 3 条同类
```

两类报错：

- `AssertionError: 房间未在限时内进入 IDLE 状态`（等待超时，先发生）
- `AssertionError: 用例结束遗留未完成 turn: bob`（teardown 的事后断言，由前一条连带产生）

## 为什么容易误判

1. 报错指向「并发/调度逻辑有问题」，但那段代码没动过；
2. 单独跑 `tests/integration/test_chat_flow` 永远通过（约 9s），容易归因为「偶发机器慢」；
3. 重跑一次绿了就以为修好了 —— 掩盖真实原因；
4. 上一轮把原因归到「测试文件顶层导入重模块」并改了导入方式后，批次耗时确实从 399s 降到 187s，
   但全量仍然偶发失败 —— 归因只对了一半，阈值本身才是直接原因。

## 根因

`test.py` 里有**三处独立的等待上限**，默认值对全量长跑偏紧：

| 位置 | 原值 | 现在 | 说明 |
|------|------|------|------|
| `wait_agents_settled` | 3s | 10s | agent turn 收尾 |
| `max_rounds=2` 用例等房间回 IDLE | 3s | 10s | 先失败点 |
| `max_rounds=1` 用例等两条消息出现 | 2s | 10s | 同类 |

本文件是 forked 用例：子进程要重新导入全部已加载模块，全量跑到这里时进程已连续运行数分钟
（大量 DB 文件、事件循环、日志写入）。单轮收敛时间超过 2～3s 就会撞线。

关键证据：失败与通过的全量耗时几乎相同（631s 失败 / 624s 通过），说明**不是"某次特别慢"**，
而是阈值恰好落在正常收敛时间的波动区间内。

## 正确做法

- 等待上限放到 10s。**这是上限而不是期望耗时**：正常路径仍在百毫秒级返回，
  真正的卡死依旧会失败，不会因为放宽而变绿。
- 不要只改一处：三处阈值独立，漏掉任意一处仍会在别的用例上复现。
- 不要在 teardown 里做「补救式等待」：事后断言失败通常只是先前等待超时的连带结果，
  先修等待点。
- 新增测试不要在被 forked 的用例文件里顶层导入 `service`/`model`/`peewee` 等重模块，
  那会拉长导入窗口、间接加剧这个问题。

## 自查方法

```bash
# 看 collect 开销（变大说明有顶层重导入）
.venv/bin/python -m pytest tests/unit --collect-only -q | tail -2

# 单个文件（通常通过）
.venv/bin/python -m pytest tests/integration/test_chat_flow -q

# 全量
./scripts/run_tests.sh
```

判断依据：失败时**只有 chat_flow 的 1 failed + 5 errors**，且都落在上面三处等待点上。
