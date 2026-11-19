"""Pi 会话作用域映射的数据库访问。

把"业务作用域 → 会话"落库（迁移 0023 的 `pi_sessions`），替代只在 Node
`sessions.index.json` 里维护的单一来源。

三条不变量都在这里维护：

1. **同一作用域只能有一条 ACTIVE**。约束在数据库（部分唯一索引），但"归档旧行再插新行"
   必须放在同一个事务里，否则并发下会撞唯一索引并抛给调用方。
2. **代次只增不重置**。换代时 `generation + 1` 并记 `parent_session_id`，用于追溯
   "这一代会话是从哪一代换出来的"。
3. **session_ref 变了就是换代**。Node 的索引丢失、会话文件被清理都会导致同一作用域
   返回不同的 ref；此时必须归档旧行而不是覆盖，否则线索断在这里。

使用 `datetime.now()` 与应用其它模型保持一致；租约过期判定才需要 DB 时间（见账本设计）。
"""

from __future__ import annotations

import datetime

from constants import PiSessionScopeType, PiSessionStatus
from model.dbModel.base import atomic
from model.dbModel.gtPiSession import GtPiSession


async def get_active(
    team_id: int,
    agent_id: int,
    scope_type: PiSessionScopeType,
    scope_id: str,
) -> GtPiSession | None:
    """取该作用域当前使用的会话；没有则返回 None。"""
    return await GtPiSession.aio_get_or_none(
        (GtPiSession.team_id == team_id)
        & (GtPiSession.agent_id == agent_id)
        & (GtPiSession.scope_type == scope_type)
        & (GtPiSession.scope_id == scope_id)
        & (GtPiSession.status == PiSessionStatus.ACTIVE)
    )


async def get_by_ref(session_ref: str) -> GtPiSession | None:
    """按运行时返回的会话引用反查记录；用于运行记录关联与诊断。"""
    return await GtPiSession.aio_get_or_none(GtPiSession.session_ref == session_ref)


async def _next_generation(team_id: int, agent_id: int, scope_type: PiSessionScopeType, scope_id: str) -> int:
    """算出该作用域下一个可用代次。

    取已有最大值 +1，而不是"ACTIVE 行的代次 +1"：ACTIVE 行可能已被归档而留下更高代次的
    历史行（例如人工回滚），按最大值推进才不会与历史冲突。
    """
    rows = await (
        GtPiSession
        .select(GtPiSession.generation)
        .where(
            (GtPiSession.team_id == team_id)
            & (GtPiSession.agent_id == agent_id)
            & (GtPiSession.scope_type == scope_type)
            & (GtPiSession.scope_id == scope_id)
        )
        .order_by(GtPiSession.generation.desc())  # type: ignore[attr-defined]
        .aio_first()
    )
    if rows is None:
        return 0
    return int(rows.generation) + 1


async def record_active(
    *,
    session_ref: str,
    team_id: int,
    agent_id: int,
    scope_type: PiSessionScopeType,
    scope_id: str,
    session_file: str = "",
    cwd: str = "",
    config_version: str = "",
) -> tuple[GtPiSession, bool]:
    """登记"该作用域当前使用这个会话"，返回 (记录, 是否发生了换代)。

    三种情形：

    - 已有 ACTIVE 且 ref 相同 → 只更新 `last_used_at`，不动代次（最常见的路径）。
    - 已有 ACTIVE 但 ref 不同 → 归档旧行、插入新代次。**这不是覆盖**：ref 变化意味着
      运行时那边换了一个会话文件，旧记录必须留着供追溯。
    - 没有 ACTIVE → 插入新行。

    归档与插入必须在同一事务里：部分唯一索引只允许一条 ACTIVE，分开写会出现
    "已归档但新行插入失败"的空窗，让该作用域短暂失去当前会话。
    """
    now = datetime.datetime.now()
    async with atomic():
        existing = await get_active(team_id, agent_id, scope_type, scope_id)
        if existing is not None and existing.session_ref == session_ref:
            existing.last_used_at = now
            # 只更新用到的列：整行保存会把其它路径（例如并发更新 config_version）覆盖回去。
            await existing.aio_save(only=[GtPiSession.last_used_at])
            return existing, False

        parent_id: int | None = None
        if existing is not None:
            parent_id = existing.id
            existing.status = PiSessionStatus.ARCHIVED
            existing.last_used_at = now
            await existing.aio_save(only=[GtPiSession.status, GtPiSession.last_used_at])

        record = GtPiSession(
            session_ref=session_ref,
            team_id=team_id,
            agent_id=agent_id,
            scope_type=scope_type,
            scope_id=scope_id,
            generation=await _next_generation(team_id, agent_id, scope_type, scope_id),
            parent_session_id=parent_id,
            status=PiSessionStatus.ACTIVE,
            session_file=session_file,
            cwd=cwd,
            config_version=config_version,
            last_used_at=now,
        )
        await record.aio_save(force_insert=True)
        return record, True
