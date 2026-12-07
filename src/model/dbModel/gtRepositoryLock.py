from __future__ import annotations

import datetime

import peewee

from .base import DbModelBase


class GtRepositoryLock(DbModelBase):
    """仓库级锁（迁移 0029）。

    `repository_id` 是主键：一个仓库同一时刻只有一个持有者。
    `expires_at` 是租约到期时间，到期后任何进程都可以条件接管，避免持有者崩溃后
    仓库被永久锁死。用数据库时间比较，避免进程时钟漂移。
    """

    repository_id: int                    = peewee.IntegerField(primary_key=True)
    owner:         str                    = peewee.CharField()
    acquired_at:   datetime.datetime      = peewee.DateTimeField(default=datetime.datetime.now)
    expires_at:    datetime.datetime      = peewee.DateTimeField()

    class Meta:
        table_name = "repository_locks"


__all__ = ["GtRepositoryLock"]
