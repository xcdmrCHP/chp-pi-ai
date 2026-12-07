"""`_check_single_instance` 的异常分支回归。

这段逻辑回答「能不能再启动一个后端」。三种探测结果的语义相反，混在一起就会
在某一类环境下悄悄放过第二个实例：

- 进程不存在 → 可以启动；
- 进程存在且属于当前用户 → 拒绝；
- 进程存在但无权探测（`PermissionError`）→ 仍然存在，必须拒绝。

早期把第三种和第一种一起当作 `OSError` 放行，导致 PID 文件属于另一个用户时，
第二个后端会被放出来，两个进程同时写同一个库。
"""

from __future__ import annotations

import pytest

import backend_main


def _prepare(monkeypatch, tmp_path, pid_content: str | None) -> None:
    """把 PID 目录指到临时路径，并让检查逻辑认为「不是桌面/测试环境」。"""
    run_dir = tmp_path / "run"
    pid_file = run_dir / "backend.pid"
    if pid_content is not None:
        run_dir.mkdir(parents=True, exist_ok=True)
        pid_file.write_text(pid_content, encoding="utf-8")

    # 这两个开关会让函数直接 return，必须确保它们不生效，才测得到真实分支。
    monkeypatch.setattr(backend_main.appPaths, "IS_DESKTOP_MODE", False, raising=False)
    monkeypatch.delenv("TEAMAGENT_ENV", raising=False)
    monkeypatch.setattr(backend_main, "_RUN_DIR", str(run_dir))
    monkeypatch.setattr(backend_main, "_PID_FILE", str(pid_file))


def test_alive_process_is_rejected(monkeypatch, tmp_path):
    """探测成功说明进程还在，必须拒绝启动并退出。"""
    _prepare(monkeypatch, tmp_path, "1234")
    monkeypatch.setattr(backend_main.os, "kill", lambda pid, sig: None)

    with pytest.raises(SystemExit) as exit_info:
        backend_main._check_single_instance()
    assert exit_info.value.code == 1


def test_missing_process_allows_start(monkeypatch, tmp_path):
    """POSIX 上进程不存在抛 ProcessLookupError，应视为可启动。"""

    def _kill(pid, sig):
        raise ProcessLookupError()

    _prepare(monkeypatch, tmp_path, "1234")
    monkeypatch.setattr(backend_main.os, "kill", _kill)

    # 不抛 SystemExit 即为放行。
    assert backend_main._check_single_instance() is None


def test_permission_error_is_rejected(monkeypatch, tmp_path):
    """进程存在但无权限探测时必须拒绝：这正是原缺陷放行第二个实例的路径。"""

    def _kill(pid, sig):
        raise PermissionError(1, "Operation not permitted")

    _prepare(monkeypatch, tmp_path, "1234")
    monkeypatch.setattr(backend_main.os, "kill", _kill)

    with pytest.raises(SystemExit) as exit_info:
        backend_main._check_single_instance()
    assert exit_info.value.code == 1


def test_windows_style_oserror_allows_start(monkeypatch, tmp_path):
    """win32 上进程不存在报 WinError 87 的 OSError，仍应视为可启动。"""

    def _kill(pid, sig):
        # 模拟 Windows 的「参数错误」：非 PermissionError 的 OSError。
        raise OSError(87, "The parameter is incorrect")

    _prepare(monkeypatch, tmp_path, "1234")
    monkeypatch.setattr(backend_main.os, "kill", _kill)

    assert backend_main._check_single_instance() is None


def test_missing_pid_file_allows_start(monkeypatch, tmp_path):
    """没有 PID 文件说明从未启动过，直接可启动。"""
    _prepare(monkeypatch, tmp_path, None)
    # 未写文件时不应触达 os.kill；若触达则说明分支顺序错了。
    monkeypatch.setattr(
        backend_main.os, "kill", lambda pid, sig: pytest.fail("没有 PID 文件时不应探测进程")
    )

    assert backend_main._check_single_instance() is None


def test_invalid_pid_content_allows_start(monkeypatch, tmp_path):
    """PID 文件内容不是整数时按「没有可信记录」处理，可启动。"""
    _prepare(monkeypatch, tmp_path, "not-a-pid")
    monkeypatch.setattr(
        backend_main.os, "kill", lambda pid, sig: pytest.fail("PID 非法时不应探测进程")
    )

    assert backend_main._check_single_instance() is None
