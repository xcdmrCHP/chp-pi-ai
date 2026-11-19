from __future__ import annotations

import datetime

import peewee

from .base import DbModelBase


class GtAgentRunLease(DbModelBase):
    """Agent 级执行租约（迁移 0023）。

    独立成表而不是塞进 `task_runs`：Agent 级串行的语义是"这个 Agent 同时只有一个
    独立 Run 在执行"，它必须能跨不同 job 与会话存在。若由某条 run 记录兼任，
    就无法表达"当前没有任何 run，但租约尚未释放"这种中间状态。

    "一个 Agent 至多一条租约"由 `agent_id` 上的唯一索引保证（不用它当主键：本项目
    模型基类自带自增 `id`，两者会冲突）。接管时递增 `lease_epoch`：旧代次的工具回调
    与结算一律拒绝，否则一个被判超时、实际仍在跑的执行者可以继续写入业务状态。

    过期判定必须用**数据库时间**。用进程时钟会遇到容器时钟漂移、多实例时钟不同步，
    表现为租约提前被别人抢走或永远抢不到。
    """

    # agent_id 上有唯一索引（见迁移 0023）：一个 Agent 只能有一条租约。
    agent_id:    int                          = peewee.IntegerField()
    run_id:      str | None                    = peewee.CharField(null=True)
    lease_owner: str                          = peewee.CharField(default="")
    # fencing token：接管时 +1，旧值一律失效，不依赖旧执行者主动退出。
    lease_epoch: int                          = peewee.IntegerField(default=0)
    lease_until: datetime.datetime | None      = peewee.DateTimeField(null=True)

    class Meta:
        table_name = "agent_run_leases"
        indexes = (
            # 一个 Agent 一条租约；查询永远按 agent_id 精确命中。
            (("agent_id",), True),
        )
