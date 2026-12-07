"""仓库锁（`repository_locks`）的数据库访问。

与 `gtAgentRunLeaseManager` 同一套模式：**条件写入判定接管**，不是先查再写。
先查再写在并发下会两个进程都读到「已过期」然后都去写，锁形同虚设。
"""

from __future__ import annotations

from peewee import IntegrityError, SQL

from model.dbModel.gtRepositoryLock import GtRepositoryLock


async def acquire(repository_id: int, owner: str, ttl_seconds: int) -> bool:
    """尝试取得仓库锁，成功返回 True。

    两条成功路径与租约一致：
    - 没有记录 → 插入；并发插入撞主键视为抢锁失败；
    - 有记录但已过期 → 带过期条件的 UPDATE，rowcount 为 0 视为别人刚续上。
    """
    try:
        await GtRepositoryLock.insert(
            repository_id=repository_id,
            owner=owner,
            acquired_at=SQL("datetime('now')"),
            expires_at=SQL(f"datetime('now', '+{ttl_seconds} seconds')"),
        ).aio_execute()
        return True
    except IntegrityError:
        # 已有记录：走下面的「过期才能接管」条件更新。
        pass

    updated = await (
        GtRepositoryLock
        .update(
            owner=owner,
            acquired_at=SQL("datetime('now')"),
            expires_at=SQL(f"datetime('now', '+{ttl_seconds} seconds')"),
        )
        .where(
            (GtRepositoryLock.repository_id == repository_id)
            & (GtRepositoryLock.expires_at < SQL("datetime('now')"))
        )
        .aio_execute()
    )
    return bool(updated)


async def release(repository_id: int, owner: str) -> bool:
    """释放自己持有的仓库锁；owner 不符时不删（避免误放他人的锁）。"""
    deleted = await (
        GtRepositoryLock
        .delete()
        .where(
            (GtRepositoryLock.repository_id == repository_id)
            & (GtRepositoryLock.owner == owner)
        )
        .aio_execute()
    )
    return bool(deleted)


async def get(repository_id: int) -> GtRepositoryLock | None:
    """读取当前锁记录（诊断用）。"""
    return await GtRepositoryLock.aio_get_or_none(GtRepositoryLock.repository_id == repository_id)
