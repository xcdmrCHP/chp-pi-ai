from __future__ import annotations

import datetime

import peewee

from constants import WorktreeStatus

from .base import DbModelBase, EnumField


class GtTaskWorktree(DbModelBase):
    """任务级 Worktree 记录（迁移 0028）。

    作用域是 `(task_id, repository_id)`：同一任务在同一仓库上只允许一个 worktree。
    `path` 与 `branch` 落库而不是每次现算：分支名一旦生成就应稳定，重启后要能复用
    同一目录与同一分支，否则会出现两份互不相干的分支。
    """

    task_id:       int            = peewee.IntegerField()
    project_id:    int            = peewee.IntegerField()
    repository_id: int            = peewee.IntegerField()
    path:          str            = peewee.TextField()
    branch:        str            = peewee.CharField()
    status:        WorktreeStatus = EnumField(WorktreeStatus, default=WorktreeStatus.ACTIVE)
    created_at:    datetime.datetime = peewee.DateTimeField(default=datetime.datetime.now)
    updated_at:    datetime.datetime = peewee.DateTimeField(default=datetime.datetime.now)

    class Meta:
        table_name = "task_worktrees"
        indexes = (
            (("task_id", "repository_id"), True),
            (("repository_id",), False),
        )


__all__ = ["GtTaskWorktree"]
