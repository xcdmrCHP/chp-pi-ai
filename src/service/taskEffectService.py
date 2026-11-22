"""任务状态流转的效果身份与阻断判定。

这一层只回答三个问题，业务校验仍留在 `taskService`：

1. 这次流转的稳定身份是什么（`build_effect_key`）；
2. 能不能认领（`claim_transition`，含冲突/重复/不可判定）；
3. 该任务的自动变更现在能不能做（`is_task_blocked`，失败闭合）。
"""

from __future__ import annotations

import datetime
import logging

from constants import EffectStatus
from dal.db import gtTaskEffectManager
from model.dbModel.gtTaskEffect import GtTaskEffect

logger = logging.getLogger(__name__)

#: 效果键协议版本。规则一旦变化必须升版本：让新旧实现的键不可能静默碰撞，
#: 旧键留在账本里仍可按 v1 语义复核。
EFFECT_KEY_VERSION = "v1"

#: 人工核查结论的两种合法取值（与 HTTP 层字符串保持一致）。
RESOLUTION_EFFECT_CONFIRMED = "EFFECT_CONFIRMED"
RESOLUTION_NO_EFFECT_RETRY = "NO_EFFECT_RETRY"

#: 阻断原因：确实存在未核查的 UNKNOWN，或账本不可读（无法判断）。
BLOCKED_UNKNOWN = "unknown_effect"
BLOCKED_UNAVAILABLE = "ledger_unavailable"


def build_effect_key(task_id: int, status_version: int, from_status: str, to_status: str) -> str:
    """构造任务状态流转的稳定身份。

    只用服务端事实：目标任务、源状态事件版本、原/目标状态。
    备注文本、模型参数与时间都不参与——否则同一动作换个措辞就成了新键，
    跨 Run 去重立刻失效。
    """
    return f"{EFFECT_KEY_VERSION}:{task_id}:{status_version}:{from_status}->{to_status}"


async def claim_transition(
    *,
    task_id: int,
    status_version: int,
    from_status: str,
    to_status: str,
    run_id: str | None = None,
) -> tuple[GtTaskEffect | None, str]:
    """按业务身份认领一次流转，返回 (记录, 结论)。"""
    key = build_effect_key(task_id, status_version, from_status, to_status)
    return await gtTaskEffectManager.claim(
        task_id=task_id,
        effect_key=key,
        status_version=status_version,
        from_status=from_status,
        to_status=to_status,
        run_id=run_id,
    )


async def settle_success(effect_id: int) -> bool:
    """在当前事务内把刚认领的效果标记为已生效。"""
    return await gtTaskEffectManager.settle_success(effect_id)


async def find_succeeded(
    task_id: int, status_version: int, from_status: str, to_status: str,
) -> GtTaskEffect | None:
    """按业务身份读取既有成功效果，用于把"重放"与"过期新请求"区分开。

    只有同一 (任务, 版本, 原→目标) 已经成功，才算同一次业务动作的重放；
    版本过期但转换不同则是新的过期请求，必须返回冲突。
    """
    key = build_effect_key(task_id, status_version, from_status, to_status)
    record = await gtTaskEffectManager.get_by_key(task_id, key)
    if record is None or record.effect_status != EffectStatus.SUCCEEDED:
        return None
    return record


async def is_task_blocked(task_id: int) -> str | None:
    """判断该任务能否做自动状态变更；返回 None 表示放行。

    失败闭合：读不出效果账本时返回 `BLOCKED_UNAVAILABLE`，而不是"没读到就算没有"。
    没有证据就改状态，等于在数据库抖动期间重放可能已生效的流转；
    宁可让本次变更失败并等人处理，也不制造第二个副作用。
    """
    try:
        blocked = await gtTaskEffectManager.has_unknown(task_id)
    except Exception:
        logger.exception("[TASK-EFFECT] 读取任务效果账本失败，按阻断处理: task_id=%s", task_id)
        return BLOCKED_UNAVAILABLE
    return BLOCKED_UNKNOWN if blocked else None


async def resolve_effect(
    effect_id: int,
    *,
    resolution: str,
    note: str,
    resolved_by: str = "",
) -> bool:
    """人工核查单条 UNKNOWN 效果。

    调用方必须已经核对过外部事实：
    - `EFFECT_CONFIRMED`：确认已生效，只登记结论、不重发；
    - `NO_EFFECT_RETRY`：确认未生效，登记失败以允许后续按**新键**重试；
      旧执行者是否已失去写入资格由调用方保证（所有权校验在工具桥与结算处）。
    """
    if resolution not in (RESOLUTION_EFFECT_CONFIRMED, RESOLUTION_NO_EFFECT_RETRY):
        raise ValueError(f"无效的核查结论: {resolution}")
    return await gtTaskEffectManager.resolve(
        effect_id,
        resolution=resolution,
        note=note,
        reconciled_by=resolved_by,
        reconciled_at=datetime.datetime.now(),
    )
