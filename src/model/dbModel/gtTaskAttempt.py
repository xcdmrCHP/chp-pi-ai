from __future__ import annotations

import peewee

from constants import TaskAttemptStatus

from .base import DbModelBase, EnumField


class GtTaskAttempt(DbModelBase):
    """协作任务的一次业务尝试（迁移 0023）。

    与 `task_runs` 的分工是这张表存在的理由：attempt 回答"这个任务第几次尝试"，
    可以跨多个 job；run 回答"这一轮 Pi 实际执行了什么"。把两者合成一层会丢失
    "同一 job 重放"与"换配置重新尝试"的区分，后者不该被当成重放。

    `failure_category` / `retryable` / `switch_reason` 是为"要不要换会话"服务的：
    只有确认属于上下文问题的失败才累计到换代阈值；超时、取消、外部结果未知都不计。
    把这些判断留在代码里而不落库，事后无法回答"为什么这次换了会话"。
    """

    task_id:          int                          = peewee.IntegerField()
    # 触发本次尝试的调度 job。可为空：一次尝试可能由重试链上的另一个 job 触发。
    job_id:           int | None                    = peewee.IntegerField(null=True)
    # 任务内只增不重置：重置会让"连续失败"的历史被抹掉，换代阈值永远攒不满。
    attempt_no:       int                          = peewee.IntegerField()
    generation:       int                          = peewee.IntegerField(default=0)
    session_id:       int | None                    = peewee.IntegerField(null=True)
    status:           TaskAttemptStatus             = EnumField(TaskAttemptStatus, default=TaskAttemptStatus.RUNNING)
    failure_category: str | None                    = peewee.CharField(null=True)
    # 是否允许自动重试。默认 0：宁可停在待核查，也不要在副作用未知时自动再跑一遍。
    retryable:        int                          = peewee.IntegerField(default=0)
    switch_reason:    str | None                    = peewee.TextField(null=True)

    class Meta:
        table_name = "task_attempts"
        indexes = (
            # 按任务回看尝试历史（详情页/审计）。
            (("task_id", "created_at"), False),
        )
