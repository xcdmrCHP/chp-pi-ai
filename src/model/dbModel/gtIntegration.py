from __future__ import annotations

import datetime

import peewee

from .base import DbModelBase


class GtIntegrationBatch(DbModelBase):
    """一次本地集成（迁移 0030）。

    批次记录整体状态与目标分支；具体仓库的合并结果在 `integration_items` 里逐条记录。
    分开的理由：多仓库集成可能部分成功（PARTIAL），整体状态无法表达"哪几个已合"。
    """

    project_id:    int                = peewee.IntegerField()
    status:        str                = peewee.CharField(default="PENDING")
    target_branch: str                = peewee.CharField()
    created_by:    str                = peewee.TextField(default="")
    note:          str                = peewee.TextField(default="")
    created_at:    datetime.datetime  = peewee.DateTimeField(default=datetime.datetime.now)
    updated_at:    datetime.datetime  = peewee.DateTimeField(default=datetime.datetime.now)

    class Meta:
        table_name = "integration_batches"
        indexes = (
            (("project_id", "status"), False),
        )


class GtIntegrationItem(DbModelBase):
    """批次中的一个任务×仓库条目（迁移 0030）。

    `baseline_commit` 是回滚锚点：回滚只把该仓库的集成分支 reset 到它，
    不动任务分支与用户主分支。`backup_branch` 是双保险（可配置）。
    """

    batch_id:        int                    = peewee.IntegerField()
    task_id:         int                    = peewee.IntegerField()
    repository_id:   int                    = peewee.IntegerField()
    source_branch:   str                    = peewee.CharField()
    target_branch:   str                    = peewee.CharField()
    baseline_commit: str | None             = peewee.CharField(null=True)
    result_commit:   str | None             = peewee.CharField(null=True)
    backup_branch:   str | None             = peewee.CharField(null=True)
    status:          str                    = peewee.CharField(default="PENDING")
    error_message:   str | None             = peewee.TextField(null=True)
    created_at:      datetime.datetime      = peewee.DateTimeField(default=datetime.datetime.now)
    updated_at:      datetime.datetime      = peewee.DateTimeField(default=datetime.datetime.now)

    class Meta:
        table_name = "integration_items"
        indexes = (
            (("batch_id", "task_id", "repository_id"), True),
            (("batch_id", "status"), False),
        )


__all__ = ["GtIntegrationBatch", "GtIntegrationItem"]
