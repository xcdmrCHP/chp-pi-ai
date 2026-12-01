"""`tests/unit/service/containerService` 的平台豁免。

这一组用例靠**假 docker 可执行脚本**驱动：脚本以 `#!/bin/sh` 或 `#!<python>`
开头，由 `subprocess` 直接执行。Windows 不支持这种 shebang 执行方式，会报
`OSError: [WinError 193] %1 不是有效的 Win32 应用程序`。

判断依据（不是「Windows 上红了就跳过」）：
- 被测的是 docker CLI 的**协议与失败路径**，不是容器隔离本身；
- 真实容器行为由 CI ubuntu 的 `container-e2e.yml` 覆盖，那里才是它的验收环境；
- 78 条失败全部是同一个 `WinError 193`，逐条看过，没有混入真实逻辑缺陷
  （`_safe_rel_path` 那类会「在 Linux 上也不通过」的问题已单独修在 §5.8）。

**明确不做**：不把这组用例改写成「Windows 上用 .bat 替身」。
两个平台各维护一套替身，脚本行为会悄悄漂移，反而掩盖真实差异。

实现说明：不能用模块级 `pytestmark` —— 那个只作用于 conftest 所在模块自身，
对同目录的其它测试文件无效。要影响整包必须用 `pytest_collection_modifyitems`。
"""

from __future__ import annotations

import os

import pytest


def pytest_collection_modifyitems(config, items):
    """非 POSIX 平台跳过本目录下全部用例。"""
    if os.name == "posix":
        return
    skip_marker = pytest.mark.skip(
        reason="假 docker 替身是 POSIX shell 脚本，Windows 无法按 shebang 执行（WinError 193）；"
        "真实容器行为由 CI ubuntu 的 container-e2e.yml 覆盖",
    )
    for item in items:
        # 只标本目录的用例：父级 conftest 的钩子也会被同级目录调用，别越界。
        if "containerService" in str(item.fspath):
            item.add_marker(skip_marker)
