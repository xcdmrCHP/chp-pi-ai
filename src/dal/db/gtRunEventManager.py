"""运行事件（`run_events`）的数据库访问。

写入方只有 Python：Node 生成事件并分配 `seq`，Python 按游标拉取后落库。
不让 Node 直接写 SQLite，是为了保住"数据库只有一个写入方"这条边界 —— 一旦 Node
也写库，迁移、事务与一致性判断就会分裂成两套。

三条约束：

1. **`(run_id, seq)` 幂等**。重复拉取同一段事件必须无副作用，否则轮询重试会把
   事件写成多条。
2. **序号必须连续**。发现缺口不能跳过去写后面的：跳写会让"历史完整"这个判断失效，
   而后续的经验与评测都依赖完整轨迹。
3. **同号不同内容算冲突**，不是覆盖。事件一旦落库就是事实，内容变化说明两侧判定不一致，
   必须暴露出来而不是悄悄取最新。
"""

from __future__ import annotations

import datetime
from typing import Any

import peewee

from model.dbModel.base import atomic
from model.dbModel.gtRunEvent import GtRunEvent

#: 一次写入的结论。
APPEND_OK = "ok"
APPEND_GAP = "gap"
APPEND_CONFLICT = "conflict"


def _parse_occurred_at(raw: object) -> datetime.datetime | None:
    """运行时的 ISO 时间转本地时间对象；无法解析时留空，不让格式问题丢掉整条事件。"""
    if not isinstance(raw, str) or not raw:
        return None
    try:
        return datetime.datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone().replace(tzinfo=None)
    except ValueError:
        return None


async def last_seq(run_id: str) -> int:
    """该运行已落库的最大连续序号；没有记录时为 0。"""
    row = await (
        GtRunEvent
        .select(GtRunEvent.seq)
        .where(GtRunEvent.run_id == run_id)
        .order_by(GtRunEvent.seq.desc())  # type: ignore[attr-defined]
        .aio_first()
    )
    return int(row.seq) if row is not None else 0


async def append_batch(run_id: str, events: list[dict[str, Any]]) -> tuple[str, int]:
    """把一批事件写库，返回 (结论, 实际写入条数)。

    提交前先校验连续性：`seq` 必须从 `last_seq + 1` 开始逐个递增。缺一条就整体拒绝
    这批数据，让调用方重新从更早的游标拉取 —— 带着缺口入库会让"轨迹完整"变成假的。

    批量写入放在一个事务里：SQLite 同一时刻只有一个写事务，逐条提交会把写锁争用
    放大成 N 次，而事件往往是几十条一批到达的。
    """
    if not events:
        return APPEND_OK, 0

    ordered = sorted(events, key=lambda item: int(item.get("seq") or 0))
    current = await last_seq(run_id)

    written = 0
    async with atomic():
        for event in ordered:
            seq = int(event.get("seq") or 0)
            if seq <= current:
                # 已经写过：可能是重试拉取。相同内容直接跳过；内容不同则是对事实的
                # 两种说法，必须暴露，不能悄悄覆盖。
                existing = await GtRunEvent.aio_get_or_none(
                    (GtRunEvent.run_id == run_id) & (GtRunEvent.seq == seq)
                )
                if existing is not None and existing.event_type != str(event.get("eventType") or ""):
                    return APPEND_CONFLICT, written
                continue
            if seq != current + 1:
                return APPEND_GAP, written

            record = GtRunEvent(
                run_id=run_id,
                seq=seq,
                event_type=str(event.get("eventType") or "unknown"),
                payload_json=event.get("payload") or {},
                occurred_at=_parse_occurred_at(event.get("occurredAt")),
                created_at=datetime.datetime.now(),
            )
            await record.aio_save(force_insert=True)
            current = seq
            written += 1

    # 这里只落库、不发总线：DAL 不得依赖 service 层，提交后的唤醒交给采集服务发出。
    return APPEND_OK, written


async def list_after(run_id: str, after_seq: int = 0) -> list[GtRunEvent]:
    """按游标读事件，供 Web 重连补齐与诊断使用。"""
    return list(
        await (
            GtRunEvent
            .select()
            .where((GtRunEvent.run_id == run_id) & (GtRunEvent.seq > after_seq))
            .order_by(GtRunEvent.seq.asc())  # type: ignore[attr-defined]
            .aio_execute()
        )
    )


#: 诊断查询的默认页大小，控制单次读取的内存与响应体边界。
DEFAULT_PAGE_SIZE = 50
#: 诊断查询的硬上限，防止调用方绕过分页一次性拖出整条轨迹。
MAX_PAGE_SIZE = 200


def _validate_page_argument(value: object, *, name: str, minimum: int) -> int:
    """严格校验分页参数，拒绝 bool 以免其隐式继承 int 造成游标误判。"""
    if type(value) is not int or value < minimum:  # noqa: E721
        raise ValueError(f"{name} must be an int >= {minimum}")
    return value


async def list_page(
    run_id: str,
    *,
    after_seq: int = 0,
    limit: int = DEFAULT_PAGE_SIZE,
) -> dict[str, Any]:
    """读取一个有界游标页，并返回序列边界与保守完整性判断。"""
    after = _validate_page_argument(after_seq, name="after_seq", minimum=0)
    page_size = _validate_page_argument(limit, name="limit", minimum=1)
    if page_size > MAX_PAGE_SIZE:
        # 统一拒绝超限输入，避免截断后调用方误以为拿到了请求的完整页。
        raise ValueError(f"limit must be <= {MAX_PAGE_SIZE}")

    rows = list(
        await (
            GtRunEvent
            .select()
            .where((GtRunEvent.run_id == run_id) & (GtRunEvent.seq > after))
            .order_by(GtRunEvent.seq.asc())  # type: ignore[attr-defined]
            .limit(page_size + 1)
            .aio_execute()
        )
    )
    has_more = len(rows) > page_size
    if has_more:
        # 多读的一行只用于判断是否还有下一页，绝不泄漏到当前页。
        rows = rows[:page_size]

    aggregate_rows = list(
        await (
            GtRunEvent
            .select(
                peewee.fn.MIN(GtRunEvent.seq).alias("minimum_seq"),
                peewee.fn.MAX(GtRunEvent.seq).alias("maximum_seq"),
                peewee.fn.COUNT(GtRunEvent.seq).alias("sequence_count"),
            )
            .where(GtRunEvent.run_id == run_id)
            .aio_execute()
        )
    )
    aggregate = aggregate_rows[0] if aggregate_rows else None
    minimum = getattr(aggregate, "minimum_seq", None)
    maximum = getattr(aggregate, "maximum_seq", None)
    sequence_count = int(getattr(aggregate, "sequence_count", 0) or 0)
    persisted_through = int(maximum or 0)
    # 空序列连续；非空只在 min=1 且 count=max 时宣称连续，缺口则保守标记。
    continuous = (
        sequence_count == 0
        or (int(minimum or 0) == 1 and sequence_count == persisted_through)
    )
    return {
        "events": rows,
        "has_more": has_more,
        "persisted_through_seq": persisted_through,
        "ledger_sequence_status": "continuous" if continuous else "gap_detected",
    }


async def count(run_id: str) -> int:
    """该运行落库的事件条数，用于与运行时的 `event_count` 对账。"""
    return int(
        await GtRunEvent.select().where(GtRunEvent.run_id == run_id).aio_count()
    )
