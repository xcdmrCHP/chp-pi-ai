"""仓库锁（`repository_locks`）的并发与接管回归。

锁写错的症状很隐蔽：要么两个进程同时改同一仓库（漏锁），要么持有者崩溃后仓库
永久锁死（不接管）。这里把两条都钉住。
"""

from __future__ import annotations

import asyncio
import datetime

from peewee import SQL

import pytest

import service.ormService as ormService
from dal.db import gtRepositoryLockManager
from exception import TogoException
from model.dbModel.gtRepositoryLock import GtRepositoryLock
from service import repositoryLockService
from tests.base import ServiceTestCase


class TestRepositoryLock(ServiceTestCase):
    """用真实迁移库验证互斥、接管与释放归属。"""

    @classmethod
    async def async_setup_class(cls) -> None:
        await ormService.startup(cls._get_test_db_path())

    @classmethod
    async def async_teardown_class(cls) -> None:
        await ormService.shutdown()

    async def _reset(self) -> None:
        await GtRepositoryLock.delete().aio_execute()

    async def test_hold_serializes_concurrent_callers(self) -> None:
        """同一仓库的并发 hold 串行执行，绝不重叠（重叠就说明锁没生效）。"""
        await self._reset()
        active = 0
        max_active = 0

        async def worker() -> None:
            nonlocal active, max_active
            async with repositoryLockService.hold(1):
                active += 1
                max_active = max(max_active, active)
                await asyncio.sleep(0.05)
                active -= 1

        await asyncio.gather(worker(), worker(), worker())
        assert max_active == 1, "同一仓库的临界区不应重叠"
        # 全部释放后锁记录应消失
        assert await gtRepositoryLockManager.get(1) is None

    async def test_hold_times_out_when_lock_held(self) -> None:
        """持锁期间另一个持有者超时后抛 repository_locked，不会永久等待。"""
        await self._reset()
        # 造一条未过期的锁，模拟另一进程正持有
        await GtRepositoryLock.insert(
            repository_id=9, owner="other:1",
            acquired_at=SQL("datetime('now')"),
            expires_at=SQL("datetime('now', '+600 seconds')"),
        ).aio_execute()
        with pytest.raises(TogoException) as err:
            async with repositoryLockService.hold(9, timeout_seconds=0.3):
                pass
        assert err.value.error_code == repositoryLockService.ERROR_REPOSITORY_LOCKED

    async def test_expired_lock_can_be_taken_over(self) -> None:
        """租约过期后别的持有者可以接管（防止崩溃导致仓库永久锁死）。"""
        await self._reset()
        # 直接造一条已过期的锁记录，模拟上一个持有者崩溃未释放。
        # 用 SQLite 的 UTC 时间构造过期记录：混用本地时间会因时区差导致"看着过期其实没过期"。
        await GtRepositoryLock.insert(
            repository_id=2, owner="dead-host:1",
            acquired_at=SQL("datetime('now', '-1 hour')"),
            expires_at=SQL("datetime('now', '-60 seconds')"),
        ).aio_execute()

        acquired = await gtRepositoryLockManager.acquire(2, "alive-host:2", 600)
        assert acquired is True
        record = await gtRepositoryLockManager.get(2)
        assert record is not None and record.owner == "alive-host:2"

    async def test_release_only_by_owner(self) -> None:
        """owner 不符不能释放他人锁，避免误放。"""
        await self._reset()
        await gtRepositoryLockManager.acquire(3, "owner-a", 600)
        assert await gtRepositoryLockManager.release(3, "owner-b") is False
        assert await gtRepositoryLockManager.get(3) is not None
        assert await gtRepositoryLockManager.release(3, "owner-a") is True
        assert await gtRepositoryLockManager.get(3) is None

    async def test_concurrent_acquire_single_winner(self) -> None:
        """并发抢同一把锁只有一个成功。"""
        await self._reset()
        results = await asyncio.gather(
            gtRepositoryLockManager.acquire(4, "a", 600),
            gtRepositoryLockManager.acquire(4, "b", 600),
        )
        assert results.count(True) == 1
