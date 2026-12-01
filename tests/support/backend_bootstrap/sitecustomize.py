"""后端子进程的测试驱动注入入口。

Python 会在解释器启动时自动 import 当前目录上的 `sitecustomize`。`tests/base.py`
把这个目录前置进后端子进程的 `PYTHONPATH`，于是后端一启动就被换成 host-loop 驱动。

背景：驱动替身原本只在 `tests/conftest.py` 里 patch，那是 pytest 进程内的对象。
`tests/api` 的后端是 `subprocess.Popen` 起的**另一个解释器**，进程内 patch 对它
不可见，`PiAgentDriver.startup()` 于是因缺少运行时端点抛 `TogoException`，
整个 `tests/api` 无法就绪。

约束：本文件会被每个以后端启动的解释器执行（包括手动起的后端），因此必须
只在测试环境生效，不能影响生产运行。
"""

from __future__ import annotations

import os
import sys


def _is_backend_test_process() -> bool:
    """判断当前解释器是否是被测试拉起的后端子进程。

    两道闸门，缺一不可：
    - `TEAMAGENT_ENV=test`：`tests/base.py` 启动后端时显式设置，生产环境不会有；
    - `TEAMAGENT_TEST_DRIVER_INJECTION=1`：额外的显式开关，避免开发者本机
      临时导出 `TEAMAGENT_ENV=test` 时把开发实例也换成替身。
    """
    return (
        os.environ.get("TEAMAGENT_ENV") == "test"
        and os.environ.get("TEAMAGENT_TEST_DRIVER_INJECTION") == "1"
    )


if _is_backend_test_process():
    # 只有测试后端子进程才走到这里；失败必须冒泡，不能静默退回真实 Pi 驱动。
    # 用绝对导入而非相对导入：sitecustomize 不是包内模块，没有父包。
    from tests.support.driver_injection import install_host_loop_driver

    install_host_loop_driver()

    # 便于排查「注入到底生没生效」：后端日志里能看到这一行。
    print(f"[sitecustomize] 已注入测试驱动 host-loop (pid={os.getpid()})", file=sys.stderr, flush=True)
