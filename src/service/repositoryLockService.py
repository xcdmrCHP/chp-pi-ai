"""仓库级互斥锁的业务封装。

用途：同一仓库的 Worktree 创建与后续本地集成可能在不同进程里发生，必须串行。
实现是数据库租约（`repository_locks`）+ 进程内锁双层：

- 数据库锁负责**跨进程**：条件写入 + 到期接管，持有者崩溃后不会永久锁死；
- 进程内锁负责**同进程**：减少同一仓库的数据库抖动与自旋，不承担跨进程语义。

租约 TTL 不宜太短：一次集成（检出、合并、跑测试）可能持续数分钟。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import socket
import time
from collections.abc import AsyncIterator

from dal.db import gtRepositoryLockManager
from exception import TogoException

logger = logging.getLogger(__name__)

#: 锁租约时长。集成可能包含多个仓库与测试，给足时间；到期后可被接管。
LOCK_TTL_SECONDS = 600
#: 等待获取锁的上限。超过仍拿不到才报错，避免一个卡死的操作把调用方永久挂住。
LOCK_WAIT_SECONDS = 60
#: 等待期间的重试间隔，避免高频打数据库。
_RETRY_INTERVAL_SECONDS = 0.2

ERROR_REPOSITORY_LOCKED = "repository_locked"

# 进程内锁：同一仓库在本进程内的操作仍然串行，避免多个协程同时抢数据库锁。
# 键带上事件循环 id：asyncio.Lock 绑定创建它的循环，测试里每个用例一个循环，
# 若只用 repository_id 作键，第二次在别的循环里 await 会报 "bound to a different
# event loop"。生产只有一个循环，这层键不影响行为。
_local_locks: dict[tuple[int, int], asyncio.Lock] = {}


def _owner() -> str:
    """锁持有者标识：主机名 + pid。跨机器同名 pid 不会误认成同一持有者。"""
    return f"{socket.gethostname()}:{os.getpid()}"


def _local_lock(repository_id: int) -> asyncio.Lock:
    """取进程内锁，按（当前事件循环, 仓库）惰性创建并常驻。"""
    key = (id(asyncio.get_running_loop()), repository_id)
    lock = _local_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _local_locks[key] = lock
    return lock


@contextlib.asynccontextmanager
async def hold(repository_id: int, *, timeout_seconds: float = LOCK_WAIT_SECONDS) -> AsyncIterator[None]:
    """持有某仓库的锁执行一段操作。

    语义是**串行等待**而不是「拿不到就失败」：同一任务并发创建 worktree、两个任务
    先后改同一仓库，都应排队而不是直接报错。只有超过 `timeout_seconds` 仍拿不到才抛
    `repository_locked`，防止真的死锁把调用方挂死。

    先拿进程内锁（同进程协程串行），再抢数据库锁（跨进程）：
    - 进程内锁避免同进程多个协程同时打数据库；顺序固定不会锁顺序反转；
    - 数据库锁保证跨进程唯一，到期可接管。
    """
    owner = _owner()
    async with _local_lock(repository_id):
        deadline = time.monotonic() + timeout_seconds
        while True:
            if await gtRepositoryLockManager.acquire(repository_id, owner, LOCK_TTL_SECONDS):
                break
            if time.monotonic() >= deadline:
                raise TogoException(
                    f"等待仓库锁超时，请稍后重试: repository_id={repository_id}",
                    ERROR_REPOSITORY_LOCKED,
                )
            await asyncio.sleep(_RETRY_INTERVAL_SECONDS)
        try:
            yield
        finally:
            released = await gtRepositoryLockManager.release(repository_id, owner)
            if not released:
                # 正常路径不该发生：说明锁已过期并被别人接管，只记录不抛错。
                logger.warning("释放仓库锁未命中（可能已过期被接管）: repository_id=%s", repository_id)


async def peek(repository_id: int) -> dict | None:
    """查看当前锁记录（诊断用），无锁返回 None。"""
    record = await gtRepositoryLockManager.get(repository_id)
    if record is None:
        return None
    return record.to_json()
