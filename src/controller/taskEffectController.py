"""任务效果（`task_effects`）的查询与人工核查 HTTP 入口。

面向单人实例的所有者：能看到某任务上每条状态流转的效果记录，并对停在 `UNKNOWN`
的记录写出核查结论。两个安全边界必须保持：

1. **只读白名单**：只输出效果本身的标识、状态与审计字段，不输出运行内部标识；
2. **只处置 UNKNOWN**：已生效/已失败/在途的记录不在这里改，避免把正常流转当成待核查。
"""

from __future__ import annotations

from pydantic import BaseModel

from constants import ERROR_RECONCILIATION_NOT_RESOLVABLE, EffectStatus
from controller.baseController import BaseHandler
from dal.db import gtAgentTaskManager, gtTaskEffectManager
from exception import TogoException
from service import taskEffectService

#: 效果记录出网的字段白名单；`run_id` 是运行业务标识，运维排查需要且不含会话信息。
_EFFECT_FIELDS = (
    "id",
    "task_id",
    "effect_key",
    "effect_status",
    "status_version",
    "from_status",
    "to_status",
    "run_id",
    "verified_at",
    "reconciliation_note",
    "reconciled_by",
    "reconciled_at",
    "created_at",
    "updated_at",
)


def _serialize_effect(record: object) -> dict:
    """按白名单取值；状态输出枚举 name，与前端约定一致。"""
    payload: dict = {}
    for name in _EFFECT_FIELDS:
        value = getattr(record, name, None)
        if name == "effect_status" and isinstance(value, EffectStatus):
            value = value.name
        payload[name] = value
    return payload


class TaskEffectsHandler(BaseHandler):
    """GET /tasks/<task_id>/effects.json - 该任务的效果记录（最新在前，有界）。"""

    async def get(self, task_id_str: str) -> None:
        task_id = int(task_id_str)
        task = await gtAgentTaskManager.get_task(task_id)
        if task is None:
            raise TogoException(f"任务不存在：task_id={task_id}", "task_not_found")

        # 上限固定 200：效果记录只用于人工核查，不需要无界读取。
        limit = min(max(int(self.get_query_argument("limit", "50")), 1), 200)
        records = await gtTaskEffectManager.list_for_task(task_id, limit=limit)
        self.set_header("Cache-Control", "no-store")
        self.return_success(effects=[_serialize_effect(record) for record in records])


class EffectResolutionRequest(BaseModel):
    """人工核查请求：结论、依据与操作者标识。

    `note` 必填且不能为空白：这条记录的目的是让下一个人知道"依据什么判定已生效"，
    没有依据的"已确认"与没核查等价。
    """

    resolution: str
    note: str
    resolved_by: str = ""


class EffectResolutionHandler(BaseHandler):
    """POST /task_effects/<effect_id>/resolution.json - 处置一条 UNKNOWN 效果。"""

    async def post(self, effect_id_str: str) -> None:
        effect_id = int(effect_id_str)
        request = self.parse_request(EffectResolutionRequest)
        note = (request.note or "").strip()
        if not note:
            raise TogoException("核查依据不能为空", "effect_resolution_note_required")

        record = await gtTaskEffectManager.get_effect(effect_id)
        if record is None:
            raise TogoException(f"任务效果不存在：effect_id={effect_id}", "task_effect_not_found")
        if record.effect_status != EffectStatus.UNKNOWN:
            # 只处置 UNKNOWN：其它状态要么已确认，要么正在途，不应被人工改写。
            raise TogoException(
                f"该效果当前状态为 {record.effect_status.name}，只有 UNKNOWN 需要人工核查",
                ERROR_RECONCILIATION_NOT_RESOLVABLE,
            )

        resolved = await taskEffectService.resolve_effect(
            effect_id,
            resolution=request.resolution,
            note=note,
            resolved_by=request.resolved_by,
        )
        if not resolved:
            # 并发核查：另一请求已经处置过，拒绝重复覆盖审计。
            raise TogoException(
                f"该效果已被核查或状态已变化：effect_id={effect_id}",
                ERROR_RECONCILIATION_NOT_RESOLVABLE,
            )
        self.return_success(effect_id=effect_id, resolution=request.resolution)
