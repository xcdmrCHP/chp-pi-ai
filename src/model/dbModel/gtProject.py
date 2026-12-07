from __future__ import annotations

import datetime

import peewee

from .base import DbModelBase


class GtProject(DbModelBase):
    """项目（工作台一级入口，迁移 0027）。

    项目本身只是一个普通目录：它不需要是 git 仓库，仓库作为子资源挂进来。
    这样“先建项目做需求与任务、之后再关联代码仓库”成为合法状态，
    也符合产品边界里“Project 可关联零到多个 Repository”的约定。
    """

    name:        str                  = peewee.CharField(unique=True)
    # 项目根目录。仓库路径必须落在它之内，校验在服务层做（含符号链接逃逸检查）。
    root_path:   str                  = peewee.TextField()
    description: str                  = peewee.TextField(default='')
    created_at:  datetime.datetime     = peewee.DateTimeField(default=datetime.datetime.now)
    updated_at:  datetime.datetime     = peewee.DateTimeField(default=datetime.datetime.now)

    class Meta:
        table_name = "projects"


__all__ = ["GtProject"]
