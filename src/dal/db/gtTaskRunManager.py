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
) -> None:
    """写入运行终态。

    终态只写一次：重复写会让"第一次失败、随后重放成功"这类历史被覆盖，
    而待核查判定恰恰依赖"最近一次到底是谁"。
    """
    await (
        GtTaskRun
        .update(
            status=status,
            error_category=error_category,
            finished_at=datetime.datetime.now(),
        )
        # Peewee 的字段描述符在类型层被当作 Python 值，`.is_null()` 只能在实际对象上调用；
        # gtRoomManager 里有同样写法的先例。
        .where((GtTaskRun.run_id == run_id) & (GtTaskRun.finished_at.is_null(True)))  # type: ignore[attr-defined]
        .aio_execute()
    )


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
