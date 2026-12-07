# 单实例 PID 检查把 `OSError` 当「可启动」会放过第二个实例

> 状态：current（已修复，保留作教训；记录于 2026-12-01，修复于同一日期）

## 症状

`src/backend_main.py` 的 `_check_single_instance()` 在 Windows 上会误报「后端已在运行」，导致第二个实例无法启动。为修这个误报，异常捕获从

```python
except (FileNotFoundError, ValueError, ProcessLookupError):
```

放宽成

```python
except (FileNotFoundError, ValueError, OSError):
```

Windows 上的误报确实消失了，但这次放宽**在 POSIX 上引入了新的放行路径**。

## 为什么容易误判

改动看起来只是「多抓一个异常类型」，而且本机（Windows）验证通过。误判点在于：`OSError` 是 `PermissionError` 和 `ProcessLookupError` 的共同父类，**它同时覆盖了「进程不存在」和「进程存在但无权发信号」两种语义完全相反的情况**。

`os.kill(pid, 0)` 的返回值约定是：

| 情况 | POSIX 抛出 | 说明 |
|------|-----------|------|
| 进程不存在 | `ProcessLookupError` | 可启动 |
| 进程存在但当前用户无权限 | `PermissionError` | **进程存在**，应拒绝启动 |
| pid 文件内容非法 | `ValueError` | 可启动 |

把三种合并成 `OSError` 后，第二行「进程存在但无权限」也被当成可启动，于是**第二个实例会被放行**。单实例保护在「以不同用户运行」的场景下失效。

## 根因

Windows 上 `os.kill(pid, 0)` 对不存在的进程抛的是 `OSError`（`WinError 87`，参数错误），而 POSIX 抛 `ProcessLookupError`。原作者为了兼容 Windows，直接把异常范围扩到父类，而没有按平台区分语义。

同一段代码在两个平台上「进程不存在」的异常类型不同，这是 `os.kill` 的平台差异，不是业务逻辑差异。

## 正确做法

按平台区分，让「进程存在但无权限」保持为拒绝：

```python
try:
    os.kill(pid, 0)
except (FileNotFoundError, ValueError):
    pass                      # pid 文件不存在 / 内容非法，可启动
except PermissionError:
    # 进程存在但无权发信号：绝不能当成可启动，否则单实例保护被绕过
    print(f"后端已在运行（PID {pid}，无权限探测），拒绝启动第二个实例。", file=sys.stderr)
    sys.exit(1)
except OSError:
    # 其余平台差异（如 win32 的 WinError 87 表示进程不存在）才视为可启动
    pass
```

若担心 Windows 上其它 `OSError` 也代表「进程存在」，应显式判断 `getattr(exc, "winerror", None)` 或改用 `ctypes` / `psutil` 探测，而不是笼统吞掉 `OSError`。

## 自查方法

- 在 POSIX 上以 A 用户启动后端，再以 B 用户（无权限向 A 的进程发信号）启动第二个实例，观察是否被拒绝。
- 代码审查：任何「把 `ProcessLookupError` 放宽为 `OSError`」的 diff 都要追问「`PermissionError` 会被怎么处理」。
- 回归测试：单测里分别构造 `ProcessLookupError`、`PermissionError`、`WinError 87` 三种异常，断言只有「进程不存在」放行。

## 适用条件与状态

- 该缺陷随 `0ad372b0` 的异常放宽引入；现已按上面「正确做法」修正 `src/backend_main.py` 的
  `_check_single_instance`：`PermissionError` 单独拒绝，其余 `OSError` 仍视为可启动。
- 回归用例见 `tests/lifecycle/backend/test_backend_main_single_instance.py`，覆盖
  「进程不存在 / 存在 / 无权限 / win32 OSError / 缺 PID 文件 / PID 非法」六种分支。
- 记录保留的原因：这不是一次性 bug，而是「合并异常类型时把语义相反的情况混在一起」这一类
  错误，后续改任何按异常判定的平台兼容代码都可能重犯。
