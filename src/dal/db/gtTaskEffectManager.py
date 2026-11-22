"""任务级副作用账本（`task_effects`）的数据库访问。

与 `tool_invocations` 的分工必须说清：

- `tool_invocations` 回答"**这一次工具调用**有没有执行过"，键是 `(run_id, tool_call_id)`，
  只在同一个 Run 内有效；
- `task_effects` 回答"**这一次业务状态流转**有没有生效"，键是服务端按
  `(task_id, status_version, from→to)` 复算的业务身份，跨 Run、跨 job 有效。

两条账本都不能用"参数哈希相同"冒充业务身份：同一条消息发两次可能是合法需求，
而同一个状态版本上的同一次流转重复提交一定不是。

状态语义沿用 `EffectStatus`：`PENDING` 表示在途，`SUCCEEDED` 表示已生效，
`UNKNOWN` 表示结果不可确认且**必须阻断该任务的自动变更**，直到人工核查。
"""

from __future__ import annotations

import datetime

from peewee import IntegrityError

from constants import EffectStatus
from model.dbModel.gtTaskEffect import GtTaskEffect

#: 认领结论。调用方据此决定"继续执行 / 返回旧回执 / 拒绝"。
CLAIM_STARTED = "started"
CLAIM_DUPLICATE = "duplicate"
CLAIM_CONFLICT = "conflict"
CLAIM_UNRESOLVED = "unresolved"
CLAIM_LEDGER_ERROR = "ledger_error"


def _verdict_for(existing: GtTaskEffect, *, status_version: int, from_status: str, to_status: str) -> str:
    """按既有记录判定本次认领的结论。

    同键但转换事实不同一律算冲突：这说明服务端算出的键没有唯一对应一次流转，
    继续执行会覆盖或吞掉合法操作，必须暴露出来而不是"尽力执行一次"。
    """
    same_transition = (
        existing.status_version == status_version
        and (existing.from_status or "") == from_status
        and (existing.to_status or "") == to_status
    )
    if not same_transition:
        return CLAIM_CONFLICT
    if existing.effect_status == EffectStatus.SUCCEEDED:
        return CLAIM_DUPLICATE
    # PENDING / UNKNOWN / FAILED 都不能再执行一次：无法区分"在途"与"已生效但没回执"。
    return CLAIM_UNRESOLVED


async def claim(
    *,
    task_id: int,
    effect_key: str,
    status_version: int,
    from_status: str,
    to_status: str,
    run_id: str | None = None,
) -> tuple[GtTaskEffect | None, str]:
    """登记一次状态流转的意图，返回 (记录, 结论)。

    用"先插入、撞唯一键再读"而不是"先查再插"：后者在并发下两个请求都可能读到
    "不存在"，然后都去改状态；唯一索引只能挡住第二次插入，挡不住第二次写入。
    """
    record = GtTaskEffect(
        task_id=task_id,
        effect_key=effect_key,
        effect_status=EffectStatus.PENDING,
        status_version=status_version,
        from_status=from_status,
        to_status=to_status,
        run_id=run_id,
    )
    try:
        await record.aio_save(force_insert=True)
        return record, CLAIM_STARTED
    except IntegrityError:
        # 唯一键冲突：读取既有记录，按转换事实与状态判定，绝不直接再执行一次。
        try:
            existing = await GtTaskEffect.aio_get_or_none(
                (GtTaskEffect.task_id == task_id) & (GtTaskEffect.effect_key == effect_key)
            )
        except Exception:
            return None, CLAIM_LEDGER_ERROR
        if existing is None:
            return None, CLAIM_UNRESOLVED
        return existing, _verdict_for(
            existing, status_version=status_version, from_status=from_status, to_status=to_status,
        )
    except Exception:
        return None, CLAIM_LEDGER_ERROR


async def settle_success(effect_id: int) -> bool:
    """把效果标记为已生效。

    只允许从 `PENDING` 迁移：`UNKNOWN` 是"结果不可确认"的事实，不能被随后到达的
    一次成功写入覆盖成 SUCCEEDED，否则账本会声称"确认成功"，而实际可能执行了两次。
    """
    updated = await (
        GtTaskEffect
        .update(
            effect_status=EffectStatus.SUCCEEDED,
            verified_at=datetime.datetime.now(),
            updated_at=datetime.datetime.now(),
        )
        .where((GtTaskEffect.id == effect_id) & (GtTaskEffect.effect_status == EffectStatus.PENDING))
        .aio_execute()
    )
    return bool(updated)


async def mark_unknown(effect_id: int) -> bool:
    """把仍为 PENDING 的效果标成 UNKNOWN（结果不可确认，必须人工核查）。"""
    updated = await (
        GtTaskEffect
        .update(effect_status=EffectStatus.UNKNOWN, updated_at=datetime.datetime.now())
        .where((GtTaskEffect.id == effect_id) & (GtTaskEffect.effect_status == EffectStatus.PENDING))
        .aio_execute()
    )
    return bool(updated)


async def has_unknown(task_id: int) -> bool:
    """该任务是否存在未核查的 UNKNOWN 效果。

    读失败由调用方（服务层）负责转成"阻断"：这里只如实抛错，不在 DAL 里做业务取舍。
    """
    row = await (
        GtTaskEffect
        .select(GtTaskEffect.id)
        .where((GtTaskEffect.task_id == task_id) & (GtTaskEffect.effect_status == EffectStatus.UNKNOWN))
        .aio_first()
    )
    return row is not None


async def list_for_task(task_id: int, *, limit: int = 50) -> list[GtTaskEffect]:
    """列出该任务的效果记录（最近的在前），供诊断与人工核查使用。"""
    return list(
        await (
            GtTaskEffect
            .select()
            .where(GtTaskEffect.task_id == task_id)
            .order_by(GtTaskEffect.id.desc())  # type: ignore[attr-defined]
            .limit(limit)
            .aio_execute()
        )
    )


async def get_by_key(task_id: int, effect_key: str) -> GtTaskEffect | None:
    """按业务键读取单条效果，供重放判定复用既有回执。"""
    return await GtTaskEffect.aio_get_or_none(
        (GtTaskEffect.task_id == task_id) & (GtTaskEffect.effect_key == effect_key)
    )


async def get_effect(effect_id: int) -> GtTaskEffect | None:
    """按主键读取单条效果记录。"""
    return await GtTaskEffect.aio_get_or_none(GtTaskEffect.id == effect_id)


async def resolve(
    effect_id: int,
    *,
    resolution: str,
    note: str,
    reconciled_by: str,
    reconciled_at: datetime.datetime,
) -> bool:
    """写入人工核查结论，返回是否命中"仍为 UNKNOWN 且未核查"的记录。

    `resolution` 的两种语义由服务层解释：
    - `EFFECT_CONFIRMED`：确认已生效 → 记 SUCCEEDED，不重发；
    - `NO_EFFECT_RETRY`：确认未生效 → 记 FAILED，允许后续按新键重试。
    两种都保留原行与证据，不删除历史、不换键绕过。
    """
    from constants import EffectStatus as _EffectStatus

    target = _EffectStatus.SUCCEEDED if resolution == "EFFECT_CONFIRMED" else _EffectStatus.FAILED
    updated = await (
        GtTaskEffect
        .update(
            effect_status=target,
            reconciliation_note=note,
            reconciled_by=reconciled_by,
            reconciled_at=reconciled_at,
            verified_at=reconciled_at,
            updated_at=reconciled_at,
        )
        .where(
            (GtTaskEffect.id == effect_id)
            & (GtTaskEffect.effect_status == _EffectStatus.UNKNOWN)
            & (GtTaskEffect.reconciled_at.is_null(True))  # type: ignore[attr-defined]
        )
        .aio_execute()
    )
    return bool(updated)
