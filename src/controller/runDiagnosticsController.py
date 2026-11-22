"""运行诊断只读接口（面向 Web 前端的运行排查页）。

**只读边界**：本控制器只暴露 `task_runs` 的白名单字段与投影后的事件页。
`session_ref` / `session_id` / `lease_epoch` 等内部字段不得出网；事件正文由
`piRunEventQueryService` 的白名单投影把关，这里绝不透传原始 payload。

**分页契约**：按 `task_runs.id` 倒序的稳定游标翻页（`before_id`），服务端多取
一条判断 `has_more`，不提供总数接口，避免大表 count。
"""
from __future__ import annotations

import tornado.web

from controller.baseController import BaseHandler
from constants import TaskRunStatus
from dal.db import gtTaskRunManager
from service.piRunEventQueryService import query_run_events

#: 列表/详情共用的白名单：只放诊断页真要用到的字段。键名与模型字段同名，
#: 序列化时直接按模型取值；凡不在表里的内部字段（session_id、lease_epoch 等）都出不去。
_RUN_FIELDS = (
    "run_id",
    "id",
    "job_id",
    "job_attempt_no",
    "agent_id",
    "team_id",
    "status",
    "error_category",
    "started_at",
    "finished_at",
    "reconciled_at",
    "reconciliation_resolution",
    "reconciliation_note",
    "room_uuid",
    "room_key_snapshot",
)

#: 诊断查询各接口共用的页大小默认值与硬上限；与 DAL 的硬上限保持一致。
_DEFAULT_PAGE_SIZE = 50
_MAX_PAGE_SIZE = 200


def _serialize_run(record: gtTaskRunManager.GtTaskRun) -> dict:
    """把运行记录压成白名单字典；状态输出枚举 name，时间原样交给 JSON 层。"""
    result: dict = {}
    for name in _RUN_FIELDS:
        value = getattr(record, name, None)
        if name == "status" and isinstance(value, TaskRunStatus):
            # 数据库存的是 EnhanceEnum 的 name，这里同样输出 name，与前端约定一致。
            value = value.name
        result[name] = value
    return result


def _parse_int_arg(
    handler: BaseHandler,
    name: str,
    *,
    default: int | None,
    minimum: int,
    maximum: int | None,
) -> int | None:
    """解析严格整数查询参数；缺失用默认值，非法（非数字/越界）直接 400。

    这里不做"宽松修正"：静默丢弃非法过滤条件会让调用方以为看到的是过滤结果，
    诊断页据此排查运行状态，误判代价高于一次 400。
    """
    raw = handler.get_query_argument(name, None)
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise tornado.web.HTTPError(400, f"invalid {name}") from None
    if value < minimum or (maximum is not None and value > maximum):
        raise tornado.web.HTTPError(400, f"invalid {name}")
    return value


class RunListHandler(BaseHandler):
    """GET /runs/list.json - 运行记录分页列表（按 id 倒序，支持过滤）。"""

    async def get(self) -> None:
        limit = _parse_int_arg(self, "limit", default=_DEFAULT_PAGE_SIZE, minimum=1, maximum=_MAX_PAGE_SIZE)
        # 游标向前翻页；过滤条件可选，用于从任务/Agent/job 上下文收敛到相关运行。
        before_id = _parse_int_arg(self, "before_id", default=None, minimum=0, maximum=None)
        team_id = _parse_int_arg(self, "team_id", default=None, minimum=0, maximum=None)
        agent_id = _parse_int_arg(self, "agent_id", default=None, minimum=0, maximum=None)
        job_id = _parse_int_arg(self, "job_id", default=None, minimum=0, maximum=None)

        rows, has_more = await gtTaskRunManager.list_page(
            limit=limit,
            before_id=before_id,
            team_id=team_id,
            agent_id=agent_id,
            job_id=job_id,
        )
        # 下一页游标取本页最后一条；没有更多时给 null，前端不必自己推断。
        next_before_id = rows[-1].id if rows and has_more else None
        self.set_header("Cache-Control", "no-store")
        self.return_success(
            runs=[_serialize_run(row) for row in rows],
            has_more=has_more,
            next_before_id=next_before_id,
        )


class RunDetailHandler(BaseHandler):
    """GET /runs/<run_id>.json - 单条运行记录详情（白名单字段）。"""

    async def get(self, run_id: str) -> None:
        record = await gtTaskRunManager.get_by_run_id(run_id)
        if record is None:
            raise tornado.web.HTTPError(404)
        self.set_header("Cache-Control", "no-store")
        self.return_success(run=_serialize_run(record))


class RunEventsHandler(BaseHandler):
    """GET /runs/<run_id>/events.json - 运行事件分页（白名单投影）。

    先查运行是否存在，使"运行不存在"（404）与"存在但暂无事件"（200 空页）可辨别；
    前端据此决定提示"记录不存在"还是"暂无事件"，不会把空页误当轨迹完整。
    """

    async def get(self, run_id: str) -> None:
        run_record = await gtTaskRunManager.get_by_run_id(run_id)
        if run_record is None:
            raise tornado.web.HTTPError(404)

        # 事件查询复用统一的投影服务，不让原始 payload 直接出网。
        page = await query_run_events(
            run_id,
            after_seq=_parse_int_arg(self, "after_seq", default=0, minimum=0, maximum=None),
            limit=_parse_int_arg(self, "limit", default=_DEFAULT_PAGE_SIZE, minimum=1, maximum=_MAX_PAGE_SIZE),
        )
        self.set_header("Cache-Control", "no-store")
        self.return_success(
            run_exists=True,
            events=page["events"],
            has_more=page["has_more"],
            next_after_seq=page["next_after_seq"],
            persisted_through_seq=page["persisted_through_seq"],
            ledger_sequence_status=page["ledger_sequence_status"],
            completeness_status=page["completeness_status"],
        )
