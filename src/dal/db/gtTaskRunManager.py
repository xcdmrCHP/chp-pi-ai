"""运行记录（`task_runs`）的数据库访问。

这张表为两件事服务：

1. **重启后能判断"上次那一轮跑到哪了"**。原先运行状态只在运行时内存，进程退出后
   连同"是否已经产生副作用"一起丢失。
2. **给待核查一个可查询的落点**。当前 `schedule_jobs.status` 只有
   PENDING/RUNNING/COMPLETED/FAILED/CANCELLED，没有"待人工核查"这一档；
   `NEEDS_RECONCILIATION` 被记成 FAILED，而 FAILED 又属于可认领集合 —— 于是同一个
   job 会被反复认领。用本表反查"最近一次 run 是否需要核查"即可挡住它，
   不必改动既有状态机（改枚举会牵动前端、迁移与历史数据）。
"""

from __future__ import annotations

import datetime

from constants import TaskRunStatus
from model.dbModel.gtTaskRun import GtTaskRun


async def get_by_run_id(run_id: str) -> GtTaskRun | None:
    return await GtTaskRun.aio_get_or_none(GtTaskRun.run_id == run_id)


async def get_latest_for_job(job_id: int) -> GtTaskRun | None:
    """该 job 最近一次运行记录；用于待核查闸门与诊断。"""
    return await (
        GtTaskRun
        .select()
        .where(GtTaskRun.job_id == job_id)
        .order_by(GtTaskRun.id.desc())  # type: ignore[attr-defined]
        .aio_first()
    )


async def create_pending(
    *,
    run_id: str,
    job_id: int,
    job_attempt_no: int,
    agent_id: int,
    team_id: int,
    lease_epoch: int,
    room_id: int | None = None,
    room_uuid: str | None = None,
    room_key_snapshot: str | None = None,
    config_version: str | None = None,
) -> tuple[GtTaskRun, bool]:
    """插入一条运行记录；已存在同 `run_id` 时返回既有行并标记为 False。

    幂等由 `run_id` 唯一索引保证：同一 (job, attempt) 重放不该产生第二条记录，
    否则"这一轮到底跑了几个 run"会被算错，待核查判定也会失准。
    """
    existing = await get_by_run_id(run_id)
    if existing is not None:
        return existing, False

    record = GtTaskRun(
        run_id=run_id,
        job_id=job_id,
        agent_id=agent_id,
        team_id=team_id,
        job_attempt_no=job_attempt_no,
        lease_epoch=lease_epoch,
        status=TaskRunStatus.CLAIMED,
        room_id=room_id,
        room_uuid=room_uuid,
        room_key_snapshot=room_key_snapshot,
        config_version=config_version,
        started_at=datetime.datetime.now(),
    )
    await record.aio_save(force_insert=True)
    return record, True


async def mark_running(run_id: str, *, session_id: int | None, config_version: str | None = None) -> None:
    """运行真正开始：补上会话关联，状态转 RUNNING。

    会话是在运行记录之后才确定的（要先有 run 才能把 `session_ref` 记在它上面），
    所以这里做二次写入，而不是在创建时留一个猜出来的值。
    """
    # 用"字段名 → 值"的字典而不是 **kwargs：字段集合是动态的，
    # 而 Peewee 的 kwargs 形式要求键是字符串。
    fields: dict[str, object] = {"status": TaskRunStatus.RUNNING}
    if session_id is not None:
        fields["session_id"] = session_id
    if config_version is not None:
        fields["config_version"] = config_version
    await GtTaskRun.update(fields).where(GtTaskRun.run_id == run_id).aio_execute()


async def finish(
    run_id: str,
    *,
    status: TaskRunStatus,
    error_category: str | None = None,
    lease_epoch: int | None = None,
) -> bool:
    """写入运行终态，返回是否真的写入了。

    终态只写一次：重复写会让"第一次失败、随后重放成功"这类历史被覆盖，
    而待核查判定恰恰依赖"最近一次到底是谁"。

    传 `lease_epoch` 时额外要求账本代次一致：被接管后的旧执行者迟到结算，
    不得把新一轮的 `RUNNING` 改成旧一轮的 `FAILED`。不传则保持旧行为，
    供历史调用与测试兼容。
    """
    conditions = (GtTaskRun.run_id == run_id) & (GtTaskRun.finished_at.is_null(True))  # type: ignore[attr-defined]
    if lease_epoch is not None:
        # 代次即写入凭证：只有仍持有该代次的执行者才能定终态。
        conditions = conditions & (GtTaskRun.lease_epoch == lease_epoch)
    updated = await (
        GtTaskRun
        .update(
            status=status,
            error_category=error_category,
            finished_at=datetime.datetime.now(),
        )
        # Peewee 的字段描述符在类型层被当作 Python 值，`.is_null()` 只能在实际对象上调用；
        # gtRoomManager 里有同样写法的先例。
        .where(conditions)
        .aio_execute()
    )
    return bool(updated)


# 诊断列表硬上限：与控制器层的参数校验上限保持一致，防御未经过控制器的直接调用。
_PAGE_HARD_LIMIT = 200


def _validate_page_params(
    *,
    limit: int,
    before_id: int | None,
    team_id: int | None,
    agent_id: int | None,
    job_id: int | None,
) -> None:
    """严格校验分页与过滤参数。

    诊断接口是只读面，但参数来自 URL，必须拒绝 bool（Python 里 bool 是 int 子类，
    `True` 会被当 1 用而绕过校验）、负数与超上限值，避免生成无限或失控查询。
    """
    for name, value in (("limit", limit), ("before_id", before_id), ("team_id", team_id), ("agent_id", agent_id), ("job_id", job_id)):
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"{name} 必须是非负整数且不接受 bool")
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 or limit > _PAGE_HARD_LIMIT:
        raise ValueError(f"limit 必须在 1..{_PAGE_HARD_LIMIT} 之间且不接受 bool")


async def list_page(
    *,
    limit: int,
    before_id: int | None = None,
    team_id: int | None = None,
    agent_id: int | None = None,
    job_id: int | None = None,
) -> tuple[list[GtTaskRun], bool]:
    """按 `task_runs.id` 倒序的只读分页，返回 (页内记录, 是否还有更多)。

    诊断列表面向运维排查，必须严格有界：limit 硬上限、游标向前翻页、过滤条件只收窄
    不放大结果集。多取一条判断 `has_more`，避免前端再发一次总数查询。
    """
    _validate_page_params(
        limit=limit, before_id=before_id, team_id=team_id, agent_id=agent_id, job_id=job_id,
    )

    query = GtTaskRun.select()
    if before_id is not None:
        # 游标语义：只看 id 更小的行，与“按 id 倒序”配合实现稳定的向前翻页。
        query = query.where(GtTaskRun.id < before_id)  # type: ignore[attr-defined]
    if team_id is not None:
        query = query.where(GtTaskRun.team_id == team_id)
    if agent_id is not None:
        query = query.where(GtTaskRun.agent_id == agent_id)
    if job_id is not None:
        query = query.where(GtTaskRun.job_id == job_id)

    # 数据库层就限流：先 limit(limit+1) 再取回，避免整表拉进内存后仅仅切片丢弃。
    # 多取的一条只用于判断 has_more，不进入返回页。
    rows = list(
        await query
        .order_by(GtTaskRun.id.desc())  # type: ignore[attr-defined]
        .limit(limit + 1)
        .aio_execute()
    )
    has_more = len(rows) > limit
    return rows[:limit], has_more


async def needs_reconciliation(job_id: int) -> bool:
    """该 job 上一次运行是否停在"需要人工核查"。

    用它挡住重复认领，而不是给 `schedule_jobs` 加新状态：新增枚举会牵动前端展示、
    迁移与历史数据，而这里要表达的只是"先别自动再跑一遍"。

    已人工解除（`reconciled_at` 非空）的运行不再阻断：解除通道记录的是
    "人已经核对过副作用"这个事实，闸门必须认它，否则解除就没有意义。
    """
    latest = await get_latest_for_job(job_id)
    return (
        latest is not None
        and latest.status == TaskRunStatus.NEEDS_RECONCILIATION
        and latest.reconciled_at is None
    )


async def resolve_reconciliation(
    run_id: str,
    *,
    resolution: str,
    note: str,
    reconciled_by: str,
    reconciled_at: datetime.datetime,
) -> bool:
    """原子写入待核查解除审计字段，返回是否仍命中可解除状态。"""
    updated = await (
        GtTaskRun
        .update(
            reconciliation_resolution=resolution,
            reconciliation_note=note,
            reconciled_by=reconciled_by,
            reconciled_at=reconciled_at,
        )
        .where(
            GtTaskRun.run_id == run_id,
            GtTaskRun.status == TaskRunStatus.NEEDS_RECONCILIATION,
            GtTaskRun.reconciled_at.is_null(True),  # type: ignore[attr-defined]
        )
        .aio_execute()
    )
    return updated > 0
