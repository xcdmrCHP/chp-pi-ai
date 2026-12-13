from __future__ import annotations

import datetime

import peewee

from .base import DbModelBase


class GtDocument(DbModelBase):
    """项目文档（迁移 0031）。

    只存稳定身份；正文在 `document_versions` 里按版本累积，编辑不覆盖历史。
    """

    project_id: int                = peewee.IntegerField()
    title:      str                = peewee.TextField()
    created_by: str                = peewee.TextField(default="")
    created_at: datetime.datetime  = peewee.DateTimeField(default=datetime.datetime.now)
    updated_at: datetime.datetime  = peewee.DateTimeField(default=datetime.datetime.now)

    class Meta:
        table_name = "documents"
        indexes = (
            (("project_id", "title"), True),
        )


class GtDocumentVersion(DbModelBase):
    """文档的一个不可变版本（迁移 0031）。

    `version_no` 在文档内单调递增；同号只能有一行。读取历史版本即可重建任意时刻的正文。
    """

    document_id: int                = peewee.IntegerField()
    version_no:  int                = peewee.IntegerField()
    content:     str                = peewee.TextField(default="")
    note:        str                = peewee.TextField(default="")
    created_by:  str                = peewee.TextField(default="")
    created_at:  datetime.datetime  = peewee.DateTimeField(default=datetime.datetime.now)

    class Meta:
        table_name = "document_versions"
        indexes = (
            (("document_id", "version_no"), True),
            (("document_id",), False),
        )


__all__ = ["GtDocument", "GtDocumentVersion"]