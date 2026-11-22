"""运行诊断只读接口的白名单与参数校验回归。

诊断接口把内部账本暴露给 Web，最容易出错的不是查询本身，而是**多带了字段**或
**放宽了参数**：`session_id`、`lease_epoch` 这类内部标识一旦出网就难以收回；
`limit=100000` 或 `before_id=-1` 则可能让一次排查变成全表扫描。

本用例不启动 HTTP 服务，只验证控制器内可独立测试的两块纯逻辑：
白名单序列化与严格整数参数解析。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
import tornado.web

from constants import TaskRunStatus
from controller import runDiagnosticsController as diagnostics


def _record(**overrides: object) -> SimpleNamespace:
    """构造带全部模型字段与若干内部字段的记录替身，验证内部字段不会被带出。"""
    fields = {
        "run_id": "job-7-a2",
        "id": 11,
        "job_id": 7,
        "job_attempt_no": 2,
        "agent_id": 3,
        "team_id": 1,
        "status": TaskRunStatus.NEEDS_RECONCILIATION,
        "error_category": "unknown_effect",
        "started_at": None,
        "finished_at": None,
        "reconciled_at": None,
        "reconciliation_resolution": None,
        "reconciliation_note": None,
        "room_uuid": None,
        "room_key_snapshot": "room@team",
        # 以下字段必须被白名单过滤掉
        "session_id": 42,
        "session_ref": "pi-session-secret",
        "lease_epoch": 9,
        "config_version": "cfg-v1",
    }
    fields.update(overrides)
    return SimpleNamespace(**fields)


def _handler_with_query(**query: str) -> SimpleNamespace:
    """构造只实现 `get_query_argument` 的 handler 替身，模拟 URL 查询参数。"""
    def _get_query_argument(name: str, default: str | None = None) -> str | None:
        return query.get(name, default)

    return SimpleNamespace(get_query_argument=_get_query_argument)


def test_whitelist_excludes_internal_ledger_identifiers() -> None:
    """白名单里不得出现会话引用、租约代次等内部标识。"""
    assert "session_id" not in diagnostics._RUN_FIELDS
    assert "session_ref" not in diagnostics._RUN_FIELDS
    assert "lease_epoch" not in diagnostics._RUN_FIELDS
    assert "config_version" not in diagnostics._RUN_FIELDS


def test_serialize_run_emits_only_whitelisted_fields() -> None:
    """序列化结果只能包含白名单键，内部字段即使对象上有也不能出网。"""
    payload = diagnostics._serialize_run(_record())

    assert set(payload) == set(diagnostics._RUN_FIELDS)
    assert "pi-session-secret" not in str(payload)
    assert "lease_epoch" not in payload
    assert payload["run_id"] == "job-7-a2"


def test_serialize_run_maps_status_to_enum_name() -> None:
    """状态输出枚举 name，与前端约定的字符串一致。"""
    payload = diagnostics._serialize_run(_record(status=TaskRunStatus.SUCCEEDED))

    assert payload["status"] == "SUCCEEDED"


def test_parse_int_arg_returns_default_for_missing_value() -> None:
    """缺参时使用调用方给的默认值，避免把「没传」当成 0 处理。"""
    handler = _handler_with_query()

    assert diagnostics._parse_int_arg(handler, "limit", default=50, minimum=1, maximum=200) == 50


@pytest.mark.parametrize("raw", ["abc", "1.5", ""])
def test_parse_int_arg_rejects_non_integer_text(raw: str) -> None:
    """非整数文本一律 400；空串按缺参处理，不做静默纠正。"""
    handler = _handler_with_query(limit=raw)

    if raw == "":
        assert diagnostics._parse_int_arg(handler, "limit", default=50, minimum=1, maximum=200) == 50
        return
    with pytest.raises(tornado.web.HTTPError) as error:
        diagnostics._parse_int_arg(handler, "limit", default=50, minimum=1, maximum=200)
    assert error.value.status_code == 400


@pytest.mark.parametrize("raw", ["0", "-1", "201"])
def test_parse_int_arg_rejects_out_of_range(raw: str) -> None:
    """越界值直接 400，不做截断——截断会让调用方以为拿到了请求的页大小。"""
    handler = _handler_with_query(limit=raw)

    with pytest.raises(tornado.web.HTTPError) as error:
        diagnostics._parse_int_arg(handler, "limit", default=50, minimum=1, maximum=200)
    assert error.value.status_code == 400


def test_parse_int_arg_accepts_valid_boundary_values() -> None:
    """边界值可用：limit=1 与 limit=200 都合法。"""
    assert diagnostics._parse_int_arg(_handler_with_query(limit="1"), "limit", default=50, minimum=1, maximum=200) == 1
    assert diagnostics._parse_int_arg(_handler_with_query(limit="200"), "limit", default=50, minimum=1, maximum=200) == 200
