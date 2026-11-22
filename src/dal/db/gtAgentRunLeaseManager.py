"""Agent 级执行租约的数据库访问（迁移 0023 的 `agent_run_leases`）。

租约回答的问题是"这个 Agent 现在归谁在跑"。它与"某条 run 在跑"不是一回事：
run 结束到状态写库之间仍有窗口，而租约必须能跨这个窗口存在。

三条实现约束：

1. **接管是条件更新，不是先查再写**。读到的"已过期"可能在写之前被别的执行者续上；
   只有带过期条件的 UPDATE（或"无记录时插入"撞唯一索引）才能判定接管成功。
2. **代次单调递增**。每次接管 `lease_epoch + 1`；旧代次的工具回调与结算一律拒绝，
   否则一个被判超时、实际仍在跑的执行者可以继续写业务状态（fencing token 的意义）。
3. **过期判定用数据库时间**。用进程时钟会受时钟漂移与多实例不同步影响，表现为
   租约提前被抢或永远抢不到。
"""

from __future__ import annotations

from peewee import SQL

from model.dbModel.gtAgentRunLease import GtAgentRunLease

#: 租约有效期。取 5 分钟：远大于一次工具调用的正常耗时，又短到执行者崩溃后
#: 不必等太久就能被接管。真正的安全来自 fencing token，而不是这个时长的精确度。
LEASE_TTL_SECONDS = 300


async def get_lease(agent_id: int) -> GtAgentRunLease | None:
    """读取该 Agent 的租约记录（不存在表示从未运行过）。"""
    return await GtAgentRunLease.aio_get_or_none(GtAgentRunLease.agent_id == agent_id)


async def acquire(agent_id: int, run_id: str, owner: str) -> int | None:
    """尝试为该 Agent 取得租约，成功返回新的 lease_epoch，失败返回 None。

    必须在调用方的事务里执行（`atomic()`）：接管与"插入运行记录"属于同一次认领，
    分两次提交会出现"租约拿到了但运行记录没写成"的空转窗口。

    两种成功路径：
    - 没有记录 → 插入一条，代次从 1 开始；并发插入撞唯一索引视为抢租失败。
    - 有记录但已过期 → 带过期条件的 UPDATE，rowcount 为 0 视为别人刚续上。
    """
    existing = await get_lease(agent_id)
    next_epoch = 1 if existing is None else int(existing.lease_epoch) + 1

    if existing is None:
        from peewee import IntegrityError

        try:
            await GtAgentRunLease.insert(
                agent_id=agent_id,
                run_id=run_id,
                lease_owner=owner,
                lease_epoch=next_epoch,
                lease_until=SQL(f"datetime('now', '+{LEASE_TTL_SECONDS} seconds')"),
            ).aio_execute()
        except IntegrityError:
            # 另一个执行者刚刚创建了租约；这不是异常，是抢租失败。
            return None
        return next_epoch

    # 条件更新：只有"确实已过期"才允许接管。不带这个条件的话，
    # 上面读到的过期状态可能已被别人续期，会形成双持有。
    updated = await (
        GtAgentRunLease
        .update(
            run_id=run_id,
            lease_owner=owner,
            lease_epoch=next_epoch,
            lease_until=SQL(f"datetime('now', '+{LEASE_TTL_SECONDS} seconds')"),
            updated_at=SQL("datetime('now')"),
        )
        .where(
            (GtAgentRunLease.agent_id == agent_id)
            & (
                GtAgentRunLease.lease_until.is_null(True)  # type: ignore[attr-defined]
                | (GtAgentRunLease.lease_until < SQL("datetime('now')"))
            )
        )
        .aio_execute()
    )
    return next_epoch if updated else None


async def release(agent_id: int, run_id: str) -> bool:
    """释放租约；返回是否真的释放了。

    按 `run_id` 做条件：只释放自己持有的租约。否则一个早已被接管的执行者在收尾时
    会把新持有者的租约清掉，等于制造"无主可跑"的空洞。
    """
    updated = await (
        GtAgentRunLease
        .update(
            run_id=None,
            # 明确写成"已过期"而不是"现在"：接管条件是 lease_until < now，
            # 把时间设成 now 会留下"等于 now 既不算过期也不算有效"的边界，
            # 表现为刚释放的租约仍取不到。
            lease_until=SQL("datetime('now', '-1 seconds')"),
            updated_at=SQL("datetime('now')"),
        )
        .where((GtAgentRunLease.agent_id == agent_id) & (GtAgentRunLease.run_id == run_id))
        .aio_execute()
    )
    return bool(updated)


async def renew(agent_id: int, run_id: str, lease_epoch: int) -> bool:
    """续期自己持有的租约；返回是否仍持有。

    必须同时匹配 `run_id` 与 `lease_epoch`：只看 agent 会把新持有者的租约续长，
    等于帮被接管的旧执行者续命；只看 run_id 则挡不住"代次已推进但 run 号相同"
    的重放。返回 False 表示所有权已经丢失，调用方应停止续期并让后续校验拒绝。
    """
    updated = await (
        GtAgentRunLease
        .update(
            lease_until=SQL(f"datetime('now', '+{LEASE_TTL_SECONDS} seconds')"),
            updated_at=SQL("datetime('now')"),
        )
        .where(
            (GtAgentRunLease.agent_id == agent_id)
            & (GtAgentRunLease.run_id == run_id)
            & (GtAgentRunLease.lease_epoch == lease_epoch)
        )
        .aio_execute()
    )
    return bool(updated)


async def owns(agent_id: int, run_id: str, lease_epoch: int) -> bool:
    """判断当前执行者是否仍拥有租约（未过期且 agent/run/epoch 三者一致）。

    工具执行前用它做**实时**校验：进程内记住的代次只能证明"当初拿到过"，
    不能证明"现在还没有被接管"。过期比较交给数据库时间（同一条 WHERE），
    避免进程时钟漂移，也避免"先读再比"的竞态窗口。
    """
    row = await (
        GtAgentRunLease
        .select(GtAgentRunLease.id)
        .where(
            (GtAgentRunLease.agent_id == agent_id)
            & (GtAgentRunLease.run_id == run_id)
            & (GtAgentRunLease.lease_epoch == lease_epoch)
            & (GtAgentRunLease.lease_until > SQL("datetime('now')"))
        )
        .aio_first()
    )
    return row is not None
