from __future__ import annotations

import datetime

import peewee

from .base import DbModelBase


class GtRepository(DbModelBase):
    """项目下的 Git 仓库（迁移 0027）。

    `name` 是项目内标识，不强制等于目录名：用户可能把 `foo-web` 目录登记成
    `frontend`，后续任务与 Worktree 用 `name` 引用，改目录名不必改业务记录。
    `path` 必须位于所属项目的 root_path 之内，由服务层校验。
    """

    project_id:     int                    = peewee.IntegerField()
    name:           str                    = peewee.CharField()
    path:           str                    = peewee.TextField()
    # 集成基线分支；留空表示沿用仓库当前分支，具体策略在集成批次决定。
    default_branch: str | None             = peewee.CharField(null=True)
    # 停用的仓库不再参与后续任务分配，但历史记录保留，不做物理删除级联。
    enabled:        bool                    = peewee.BooleanField(default=True)
    created_at:     datetime.datetime       = peewee.DateTimeField(default=datetime.datetime.now)
    updated_at:     datetime.datetime       = peewee.DateTimeField(default=datetime.datetime.now)

    class Meta:
        table_name = "repositories"
        indexes = (
            (("project_id", "name"), True),
            (("project_id",), False),
        )


__all__ = ["GtRepository"]
