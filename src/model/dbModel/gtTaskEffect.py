from __future__ import annotations

import datetime

import peewee

from constants import EffectStatus

from .base import DbModelBase, EnumField


class GtTaskEffect(DbModelBase):
    """任务级外部副作用账本（迁移 0023）。

    存在的理由：会话可以换代，任务身份与**已经发生的外部副作用不能跟着重置**。
    换了新会话再跑一遍"通知某人/部署一次"，表现就是重复执行。

    作用域是 `task_id`，不是 run：run 换代、job 重投都不该让这条记录消失。
    `effect_key` 必须能由业务稳定复算（例如 `notify:room-12:msg-88`），
    不能用随机值或时间戳，否则跨代次核对永远对不上。

    `UNKNOWN` 必须阻塞自动重试：超时可能意味着操作已生效，当成失败重跑是最危险的
    错误处理方式。人工核查后把结论写进 `reconciliation_note`，避免每次重新排查。
    """

    task_id:             int                          = peewee.IntegerField()
    # 由业务复算出的稳定键，不用自增/随机值，否则换代后无法与新键对应。
    effect_key:          str                          = peewee.CharField()
    first_invocation_id: int | None                    = peewee.IntegerField(null=True)
    effect_status:       EffectStatus                 = EnumField(EffectStatus, default=EffectStatus.PENDING)
    verified_at:         datetime.datetime | None      = peewee.DateTimeField(null=True)
    reconciliation_note: str | None                    = peewee.TextField(null=True)
    # 迁移 0026：效果的业务身份快照。源状态事件 id 记下“基于哪一次流转”，
    # 原/目标状态记下“转成了什么”；三项一起才能复核同键是否对应同一次转换。
    status_version:      int | None                    = peewee.IntegerField(null=True)
    from_status:         str | None                    = peewee.CharField(null=True)
    to_status:           str | None                    = peewee.CharField(null=True)
    # 产生这次流转的运行标识；跨 Run 核对与审计都用它，但不是唯一键的一部分。
    run_id:              str | None                    = peewee.CharField(null=True)
    # 人工核查证据：与 0024 对 task_runs 的做法一致，保留“谁、何时、依据什么”的结论。
    reconciled_by:       str | None                    = peewee.TextField(null=True)
    reconciled_at:       datetime.datetime | None      = peewee.DateTimeField(null=True)

    class Meta:
        table_name = "task_effects"
        indexes = (
            (("task_id", "effect_status"), False),
        )
