"""运行事件的内部分页查询与严格脱敏投影。"""

from __future__ import annotations

import datetime
from typing import Any

from dal.db import gtRunEventManager
from model.dbModel.gtRunEvent import GtRunEvent
from service import funcToolService

#: 消息角色采用固定集合，未知角色不会泄漏原始字符串。
_ALLOWED_ROLES = {"user", "assistant", "tool", "system"}
#: 计数字段的上界避免损坏数据生成异常的大数字响应。
_MAX_COUNT = 1_000_000
#: 可识别的事件类型白名单，未登记类型统一降级而不透传名称或数据。
_KNOWN_EVENT_TYPES = {
    "run.queued",
    "run.agent_start",
    "run.agent_end",
    "run.agent_settled",
    "run.turn_start",
    "run.turn_end",
    "run.message_start",
    "run.message_end",
    "run.tool_start",
    "run.tool_end",
    "run.tool_business_error",
    "run.compaction_start",
    "run.compaction_done",
    "run.queue_update",
    "run.abort_requested",
    "run.steer",
    "run.cancelled",
    "run.failed",
}


def _tool_name_allowlist() -> set[str]:
    """从静态注册定义读取可见名称，不受工具服务生命周期或事件数据影响。"""
    return {
        *funcToolService.get_registered_func_tool_names(),
        *funcToolService.CONTAINER_TOOL_NAMES,
        *funcToolService.EXEC_TOOL_NAMES,
    }


def _safe_count(payload: dict[str, Any], key: str) -> int | None:
    """计数仅接受严格 int，排除 bool、负数和超出诊断范围的值。"""
    value = payload.get(key)
    if type(value) is int and 0 <= value <= _MAX_COUNT:  # noqa: E721
        # 原生整数检查避免把布尔标志当成计数。
        return value
    return None


def _project_payload(event_type: str, raw_payload: object, tool_names: set[str]) -> dict[str, Any]:
    """按事件类型重建安全 payload，绝不复制存储的原始 JSON 对象。"""
    if event_type not in _KNOWN_EVENT_TYPES:
        # 未知事件保留序号由 envelope 负责，事件名与 payload 都不信任。
        return {}
    payload = raw_payload if isinstance(raw_payload, dict) else {}

    if event_type in {"run.message_start", "run.message_end"}:
        role = payload.get("role")
        # 只比较字符串，避免列表或对象在集合查找时中断整页投影。
        return {"role": role if isinstance(role, str) and role in _ALLOWED_ROLES else "unknown"}
    if event_type in {"run.tool_start", "run.tool_end", "run.tool_business_error"}:
        # 工具名必须来自静态定义，禁止借工具事件回显任意字符串。
        name = payload.get("toolName")
        projected: dict[str, Any] = {"toolName": name} if isinstance(name, str) and name in tool_names else {}
        if event_type == "run.tool_end" and type(payload.get("isError")) is bool:  # noqa: E721
            # 仅 tool_end 的原生布尔错误标记对诊断有用，其余错误内容全部丢弃。
            projected["isError"] = payload["isError"]
        return projected
    if event_type == "run.turn_end":
        # 工具结果数量是安全汇总信息，不保留任何结果内容。
        count = _safe_count(payload, "toolResultCount")
        return {"toolResultCount": count} if count is not None else {}
    if event_type == "run.agent_end":
        # 消息数只作为计数摘要，不输出消息内容。
        count = _safe_count(payload, "messageCount")
        return {"messageCount": count} if count is not None else {}
    if event_type == "run.queue_update":
        # 队列内容本身属于模型输入，仅保留有效的队列长度。
        projected = {}
        for key in ("steering", "followUp"):
            count = _safe_count(payload, key)
            if count is not None:
                # 独立校验两个队列，忽略一侧异常不影响另一侧诊断。
                projected[key] = count
        return projected
    if event_type == "run.agent_settled":
        # 仅保留会话是否因取消而结束的布尔状态。
        return {"aborted": payload["aborted"]} if type(payload.get("aborted")) is bool else {}  # noqa: E721
    if event_type == "run.compaction_done":
        # 只采纳 Node 压缩端点定义的前后计数，不透传摘要、状态标志或其他字段。
        projected = {}
        for key in ("tokensBefore", "tokensAfter"):
            count = _safe_count(payload, key)
            if count is not None:
                # 每个值独立验证，允许运行时只报告一个可用计数。
                projected[key] = count
        return projected
    # 其他已知事件没有定义安全 payload 字段，因此统一返回空对象。
    return {}


def _format_occurred_at(value: datetime.datetime | None) -> str | None:
    """naive 时间无法证明时区而返回 null；aware 时间规范化为 UTC 的 Z 格式。"""
    if value is None or value.utcoffset() is None:
        # 缺少时区信息时不猜测来源，避免影响事件对账。
        return None
    return value.astimezone(datetime.timezone.utc).isoformat().replace("+00:00", "Z")


def _project_event(event: GtRunEvent, tool_names: set[str]) -> dict[str, Any]:
    """构造字段封闭的事件 envelope，避免 ORM 字段或原始负载意外外泄。"""
    known = event.event_type in _KNOWN_EVENT_TYPES
    event_type = event.event_type if known else "run.unknown"
    return {
        "run_id": event.run_id,
        "seq": event.seq,
        "event_type": event_type,
        "occurred_at": _format_occurred_at(event.occurred_at),
        "payload": _project_payload(event.event_type, event.payload_json, tool_names),
    }


async def query_run_events(
    run_id: str,
    *,
    after_seq: int = 0,
    limit: int = gtRunEventManager.DEFAULT_PAGE_SIZE,
) -> dict[str, Any]:
    """查询单页已持久化事件，并保守报告账本序列与轨迹完整性。"""
    page = await gtRunEventManager.list_page(run_id, after_seq=after_seq, limit=limit)
    tool_names = _tool_name_allowlist()
    rows = page["events"]
    events = [_project_event(row, tool_names) for row in rows]
    next_after_seq = events[-1]["seq"] if events else after_seq
    return {
        "run_id": run_id,
        "events": events,
        "has_more": page["has_more"],
        "next_after_seq": next_after_seq,
        "persisted_through_seq": page["persisted_through_seq"],
        "ledger_sequence_status": page["ledger_sequence_status"],
        # 序号连续只能说明落库账本内部无洞，不能证明运行时轨迹没有丢失。
        "completeness_status": "unknown",
    }


# 兼容更自然的调用名，两个入口保持相同的分页与安全语义。
list_run_events = query_run_events

# 限定模块公开入口，避免调用方绕过分页投影直接使用内部辅助函数。
__all__ = ["query_run_events", "list_run_events"]
