"""运行账本的服务层：认领（租约 + 运行记录）、结算、待核查闸门。

**当前阶段仍是"记账 + 观察"，不是强制闭合**：账本写入失败只告警，运行继续。
理由是现有链路还没有任何账本依赖，突然把记账失败升级成"不能运行"，
会让一次数据库抖动直接停掉所有 Agent。等工具回执也迁到账本之后，
再由独立的开关决定是否失败闭合。

为什么放在驱动层而不是 `JobConsumer`：一次 Pi 运行才对应一条 `task_runs`，
而会话是在驱动里才确定的；放在 `JobConsumer` 会多一层"传下去再传回来"的胶水。
Agent 级串行目前由每个 Agent 一个消费协程保证，账本租约在此之上补的是
**跨进程与崩溃恢复**能力，不是替代现有串行。
"""

from __future__ import annotations

import datetime
import logging
import os
import socket
from dataclasses import dataclass
from typing import Any

from constants import (
    ERROR_PI_RUN_LEDGER_UNAVAILABLE,
    ERROR_RECONCILIATION_NOT_RESOLVABLE,
    ERROR_RECONCILIATION_STALE_RUN,
    MessageBusTopic,
    ReconciliationResolution,
    ScheduleJobStatus,
    TaskRunStatus,
)
from dal.db import gtAgentRunLeaseManager, gtRoomManager, gtScheduleJobManager, gtTaskRunManager, gtTeamManager
from exception import TogoException
from model.dbModel.base import atomic
from model.dbModel.gtScheduleJob import GtScheduleJob
from service.messageBus import publish

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RunClaim:
    """一次认领的结果。`lease_epoch` 是 fencing token，后续结算要用它校验。"""

    run_id: str
    task_run_id: int
    lease_epoch: int


@dataclass(frozen=True)
class ClaimOutcome:
    """认领结论。三种原因必须分开，否则会把"别人正在跑"当成"可以继续跑"。

    - ``claimed``：拿到租约并写好运行记录，可以执行。
    - ``busy``：租约被其它执行者持有。**必须跳过本次执行**，否则两个进程会同时
      对同一个 Agent 产生副作用，租约等于白设。
    - ``ledger_error``：账本写失败（数据库抖动等）。此时没有任何证据表明别人在跑，
      继续执行比停掉所有 Agent 更合理；这是双写阶段的取舍，账本成为唯一真源后
      这里要改成失败闭合。
    """

    claim: RunClaim | None
    reason: str


#: 认领原因常量；用字符串而不是枚举：只在进程内流转，不需要持久化。
CLAIMED = "claimed"
BUSY = "busy"
LEDGER_ERROR = "ledger_error"


def _owner_id() -> str:
    """租约持有者标识：主机名 + pid。

    只用 pid 不够：不同机器上同一个 pid 会互相误认成"自己"。
    """
    return f"{socket.gethostname()}:{os.getpid()}"


async def claim(
    job: GtScheduleJob,
    *,
    agent_id: int,
    team_id: int,
    run_id: str,
    job_attempt_no: int,
) -> ClaimOutcome:
    """认领一次运行：取租约 + 落运行记录。

    租约与运行记录在**同一个事务**里写：分开提交会出现"租约拿到了、运行记录没写成"，
    表现为这个 Agent 卡住直到租约过期，而账本上什么都没有。
    """
    try:
        async with atomic():
            epoch = await gtAgentRunLeaseManager.acquire(agent_id, run_id, _owner_id())
            if epoch is None:
                logger.warning(
                    "[PI] Agent 租约被占用，跳过本次运行: agent_id=%s run_id=%s", agent_id, run_id,
                )
                return ClaimOutcome(claim=None, reason=BUSY)

            room = await _resolve_room(job)
            record, _created = await gtTaskRunManager.create_pending(
                run_id=run_id,
                job_id=job.id,
                job_attempt_no=job_attempt_no,
                agent_id=agent_id,
                team_id=team_id,
                lease_epoch=epoch,
                room_id=room.get("room_id"),
                room_uuid=room.get("room_uuid"),
                room_key_snapshot=room.get("room_key"),
            )
    except Exception:
        logger.exception(
            "[PI] 运行账本写入失败（本次继续执行）: agent_id=%s run_id=%s", agent_id, run_id,
        )
        return ClaimOutcome(claim=None, reason=LEDGER_ERROR)

    claim = RunClaim(run_id=run_id, task_run_id=record.id, lease_epoch=epoch)
    return ClaimOutcome(claim=claim, reason=CLAIMED)


async def _resolve_room(job: GtScheduleJob) -> dict[str, Any]:
    """整理房间来源信息，供第二阶段按房间切分历史使用。

    `room_uuid` 是身份真相（改名不变、删建同名不复用）；`room_key` 只是当时的展示值，
    存成快照便于人工对账，**不能**拿它做作用域。
    """
    task_data = job.task_data or {}
    room_id = task_data.get("room_id")
    if not isinstance(room_id, int):
        return {}

    room = await gtRoomManager.get_room_by_id(room_id)
    if room is None:
        # 房间已被删除：保留 room_id 供追溯，但不要凭它编造 uuid。
        return {"room_id": room_id}

    team = await gtTeamManager.get_team_by_id(room.team_id)
    room_key = f"{room.name}@{team.name}" if team is not None else None
    return {"room_id": room_id, "room_uuid": room.uuid, "room_key": room_key}


async def mark_running(run_id: str, *, session_ref: str | None, config_version: str = "") -> int | None:
    """运行真正开始：把会话关联写到运行记录上，返回 `pi_sessions.id`。"""
    session_id: int | None = None
    if session_ref:
        try:
            from dal.db import gtPiSessionManager

            session_row = await gtPiSessionManager.get_by_ref(session_ref)
            session_id = session_row.id if session_row is not None else None
        except Exception:
            logger.exception("[PI] 读取会话记录失败: session_ref=%s", session_ref)

    try:
        await gtTaskRunManager.mark_running(
            run_id, session_id=session_id, config_version=config_version or None,
        )
    except Exception:
        logger.exception("[PI] 运行记录转 RUNNING 失败（本次继续执行）: run_id=%s", run_id)
    return session_id


async def finish(
    run_id: str,
    *,
    status: TaskRunStatus,
    agent_id: int,
    error_category: str | None = None,
    lease_epoch: int | None = None,
) -> None:
    """写运行终态并释放租约。失败只告警。

    传 `lease_epoch` 时终态写入自带代次条件：被接管后的旧执行者迟到结算不会
    覆盖新一轮记录（日志会写明跳过）。释放租约本来就按 run_id 条件，旧执行者
    不会把新持有者的租约清掉。
    """
    committed = False
    try:
        committed = await gtTaskRunManager.finish(
            run_id, status=status, error_category=error_category, lease_epoch=lease_epoch,
        )
        if not committed and lease_epoch is not None:
            # 代次不匹配：本轮已失去写入资格，不能把"未写入"伪装成已结算。
            logger.warning(
                "[PI] 运行终态未写入（代次或状态已变化，跳过覆盖）: run_id=%s epoch=%s status=%s",
                run_id, lease_epoch, status.name,
            )
    except Exception:
        logger.exception("[PI] 运行终态写入失败: run_id=%s status=%s", run_id, status.name)
    try:
        await gtAgentRunLeaseManager.release(agent_id, run_id)
    except Exception:
        logger.exception("[PI] 租约释放失败（等待过期接管）: agent_id=%s run_id=%s", agent_id, run_id)
    if not committed:
        return
    # 提交成功后才发总线通知；job_id 由账本行反查，避免调用方重复传递或传错。
    # 发布失败只告警，绝不影响已落库的终态。
    try:
        run_row = await gtTaskRunManager.get_by_run_id(run_id)
        publish(
            MessageBusTopic.RUN_STATE_CHANGED,
            run_id=run_id,
            job_id=run_row.job_id if run_row is not None else None,
        )
    except Exception:
        logger.exception("[PI] 运行状态总线通知失败: run_id=%s", run_id)


def to_run_status(runtime_status: str) -> TaskRunStatus:
    """把运行时返回的字符串映射成账本枚举。

    用显式映射而不是 `TaskRunStatus[name]`：运行时是独立进程，状态拼写属于协议的一部分，
    未知值应当落到 FAILED 并保留原始串，而不是让 KeyError 把一次运行变成异常。
    """
    try:
        return TaskRunStatus[runtime_status]
    except KeyError:
        logger.warning("[PI] 未知运行状态，按 FAILED 记账: %r", runtime_status)
        return TaskRunStatus.FAILED


async def needs_reconciliation(job_id: int) -> bool:
    """该 job 上一次运行是否停在待核查；用于挡住无人工介入的重复认领。

    失败闭合：账本读不出来时**不能**当成"不需要核查"。没有证据就放行，等于在
    数据库抖动期间重新执行可能已生效的外部操作；宁可让本轮 job 失败并等人处理。
    因此读失败会抛 `TogoException`，消费层按失败分支处理（job 记 FAILED）。
    """
    try:
        return await gtTaskRunManager.needs_reconciliation(job_id)
    except Exception as exc:
        logger.error("[PI] 待核查闸门读取失败，按阻断处理: job_id=%s error=%s", job_id, exc)
        raise TogoException(
            f"无法确认 job_id={job_id} 是否仍有待核查运行，已阻断自动执行（账本不可读）",
            ERROR_PI_RUN_LEDGER_UNAVAILABLE,
        ) from exc


async def resolve_reconciliation(
    job_id: int,
    *,
    resolution: ReconciliationResolution,
    note: str,
    resolved_by: str = "",
    expected_run_id: str | None = None,
    expected_job_attempt_no: int | None = None,
) -> str:
    """人工解除待核查闸门；调用方必须已核对外部副作用，不能把它当自动重试捷径。

    ``NO_EFFECT_RETRY`` 只确认未产生副作用并推进 Pi 代次，供后续人工触发新运行；
    ``EFFECT_CONFIRMED_DONE`` 确认副作用已经生效并结束 job。两种路径都写完整审计字段。

    ``expected_run_id`` / ``expected_job_attempt_no`` 是调用方提交请求时所看到的快照：
    传入时必须在事务内与账本实际状态比对，不一致则零写入回滚，防止页面停留在
    旧一轮数据时误把新一轮运行解除掉。不传则保持旧行为，向后兼容。
    """
    if not isinstance(resolution, ReconciliationResolution):
        raise TogoException(
            "待核查解除方式无效，必须使用 ReconciliationResolution",
            ERROR_RECONCILIATION_NOT_RESOLVABLE,
        )

    async with atomic():
        latest = await gtTaskRunManager.get_latest_for_job(job_id)
        if (
            latest is None
            or latest.status != TaskRunStatus.NEEDS_RECONCILIATION
            or latest.reconciled_at is not None
        ):
            raise TogoException(
                f"job_id={job_id} 最近一次运行不是待核查或已经解除，拒绝重复解除",
                ERROR_RECONCILIATION_NOT_RESOLVABLE,
            )

        job = await gtScheduleJobManager.get_job(job_id)
        if job is None:
            raise TogoException(
                f"job_id={job_id} 不存在，无法解除待核查",
                ERROR_RECONCILIATION_NOT_RESOLVABLE,
            )

        # 快照一致性预条件：只在调用方明确传入时才校验，旧调用方不受影响。
        # 校验放在写库之前且失败抛异常，事务上下文会整体回滚，保证零写入。
        if expected_run_id is not None and latest.run_id != expected_run_id:
            raise TogoException(
                f"待核查运行已变化：账本当前是 {latest.run_id}，请求仍针对 {expected_run_id}，拒绝解除",
                ERROR_RECONCILIATION_STALE_RUN,
            )
        if expected_job_attempt_no is not None:
            # pi_attempt 与 run 的 job_attempt_no 来自同一来源；这里以账本字段为準，
            # task_data 缺失或非法时不猜值，直接拒绝以便人工重新核对。
            task_data = dict(job.task_data or {})
            raw_attempt = task_data.get("pi_attempt")
            try:
                current_attempt = int(raw_attempt)  # type: ignore[arg-type]
            except (TypeError, ValueError):
                raise TogoException(
                    f"job_id={job_id} 的 pi_attempt 无法解析（task_data={task_data!r}），无法校验代次一致性，拒绝解除",
                    ERROR_RECONCILIATION_STALE_RUN,
                ) from None
            if current_attempt != expected_job_attempt_no:
                raise TogoException(
                    f"待核查运行代次已变化：账本当前 pi_attempt={current_attempt}，请求仍针对 {expected_job_attempt_no}，拒绝解除",
                    ERROR_RECONCILIATION_STALE_RUN,
                )

        now = datetime.datetime.now()
        updated = await gtTaskRunManager.resolve_reconciliation(
            latest.run_id,
            resolution=resolution.name,
            note=note,
            reconciled_by=resolved_by,
            reconciled_at=now,
        )
        if not updated:
            # 防止并发人工操作把同一条记录解除两次而返回成功。
            raise TogoException(
                f"job_id={job_id} 待核查解除状态已变化，拒绝重复解除",
                ERROR_RECONCILIATION_NOT_RESOLVABLE,
            )

        if resolution == ReconciliationResolution.NO_EFFECT_RETRY:
            task_data = dict(job.task_data or {})
            raw_attempt = task_data.get("pi_attempt", 1)
            try:
                current_attempt = max(1, int(raw_attempt))
            except (TypeError, ValueError):
                current_attempt = 1
            # 必须换 run_id；仅放开闸门会再次命中旧 run 的 duplicate/ARCHIVED 幂等分支。
            task_data["pi_attempt"] = current_attempt + 1
            await gtScheduleJobManager.update_job_task_data(job_id, task_data)
        else:
            await gtScheduleJobManager.update_job_status(job_id, ScheduleJobStatus.COMPLETED)

    # 提交成功后再发总线通知；发布失败只告警，绝不影响已落库的解除结果。
    try:
        publish(
            MessageBusTopic.RUN_STATE_CHANGED,
            run_id=latest.run_id,
            job_id=job_id,
        )
    except Exception:
        logger.exception("[PI] 待核查解除总线通知失败: run_id=%s", latest.run_id)

    return latest.run_id
