"""`get_time` 的时区解析回归。

背景：Windows 没有系统 tz 数据库，`ZoneInfo("UTC")` 会抛 `ZoneInfoNotFoundError`，
而原实现用 `except Exception` 把它转成「未知时区: UTC」——**服务器缺时区数据被报成
用户传错参数**，Agent 会因此放弃调用。`requirements.txt` 已补 `tzdata`，
这里固定两个回归点：正常时区必须能解析，错误信息必须能区分两种失败。
"""

from __future__ import annotations

import importlib

import pytest


def test_common_timezones_resolve() -> None:
    """UTC 与 Asia/Shanghai 必须能解析。

    这条在 Linux CI 上也通过；它的价值是**在 Windows 本机把依赖缺失变成红灯**，
    而不是等到集成测试里表现成「get_time 返回未知时区」这种误导性结果。
    """
    from service.funcToolService.tools import get_time

    for tz in ("UTC", "Asia/Shanghai"):
        result = get_time(tz)
        assert result["success"] is True, f"{tz} 应可解析，实际: {result}"
        assert tz in result["message"]


def test_invalid_timezone_reports_unknown_zone() -> None:
    """时区名确实不存在时，不能报成「缺 tzdata」。

    两种失败抛的是同一个异常类型，靠 `_tzdata_available()` 区分。若这里退化成
    「缺 tzdata」文案，说明探测逻辑写反了，会误导用户去查服务端环境。
    """
    from service.funcToolService.tools import get_time

    result = get_time("Not/AZone")
    assert result["success"] is False
    assert "未知时区" in result["message"]
    assert "tzdata" not in result["message"]


def test_missing_tzdata_message_is_diagnosable(monkeypatch: pytest.MonkeyPatch) -> None:
    """缺 tzdata 时必须明确说是环境问题。

    模拟方式是让 `_tzdata_available` 返回 False —— 直接卸载 tzdata 不现实，
    但这已覆盖真正要保证的分支：**错误信息要把"环境缺数据"和"参数写错"分开**。
    必须用一个解析不了的时区名才能进入该分支（UTC 能解析就不会走到这里）。
    """
    tools = importlib.import_module("service.funcToolService.tools")
    monkeypatch.setattr(tools, "_tzdata_available", lambda: False)

    result = tools.get_time("Not/AZone")
    assert result["success"] is False
    assert "tzdata" in result["message"], "缺依赖时必须点明 tzdata，否则无法排查"
