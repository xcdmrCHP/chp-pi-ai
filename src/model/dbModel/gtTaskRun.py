from __future__ import annotations

import datetime

import peewee

from constants import TaskRunStatus

from .base import DbModelBase, EnumField, JsonField


class GtTaskRun(DbModelBase):
    """一次 Pi 运行的持久化记录（迁移 0023）。

    这张表要解决的核心问题不是"记录好看"，而是**重启后能判断发生了什么**：
    运行状态与工具回执原先只在进程内存，重启后既不知道上次是否跑完，也不知道
    某个工具调用到底执行了没有。

    `run_id` 沿用 `job-{job_id}-a{attempt}`：同一 (job, attempt) 重放必须命中运行时
    的幂等分支，换 attempt 才是一次新运行。当前口径是"一个 job attempt 最多一个 run"，
    由唯一索引固定；将来若要 1:N，必须先定义"何时另起一个 run"的语义再放宽约束。

    `room_uuid` 是房间身份**真相**：`room_key`（name@team）会在改名时失效、在删建
    同名房间时静默指到新房间，只能作为展示快照。`message_range` 供第二阶段按房间
    切分会话时确定"这条消息属于哪一段历史"。
    """

    run_id:              str                          = peewee.CharField()
    job_id:              int                          = peewee.IntegerField()
    # 房间轮次没有任务尝试，故可空；任务级运行会指到具体一次 attempt。
    task_attempt_id:     int | None                    = peewee.IntegerField(null=True)
    agent_id:            int                          = peewee.IntegerField()
    team_id:             int                          = peewee.IntegerField()
    session_id:          int | None                    = peewee.IntegerField(null=True)
    job_attempt_no:      int                          = peewee.IntegerField(default=1)
    status:              TaskRunStatus                 = EnumField(TaskRunStatus, default=TaskRunStatus.QUEUED)
    # 与 job 的 pi_attempt 同源：新一代次 <=> 新运行，避免"代次没变却重跑"。
    lease_epoch:         int                          = peewee.IntegerField(default=1)
    room_id:             int | None                    = peewee.IntegerField(null=True)
    room_uuid:           str | None                    = peewee.CharField(null=True)
    room_key_snapshot:   str | None                    = peewee.CharField(null=True)
    message_range:       str | None                    = peewee.TextField(null=True)
    # 实际使用的 provider/model/参数快照。只记模型标识与参数，**不含任何密钥**。
    model_snapshot_json: dict                         = JsonField(default=dict)
    config_version:      str | None                    = peewee.CharField(null=True)
    error_category:      str | None                    = peewee.CharField(null=True)
    started_at:          datetime.datetime | None      = peewee.DateTimeField(null=True)
    finished_at:         datetime.datetime | None      = peewee.DateTimeField(null=True)
    # 解除记录只由人工核查通道写入，NULL 表示待核查仍未解除。
    reconciliation_resolution: str | None       = peewee.TextField(null=True)
    reconciliation_note: str | None             = peewee.TextField(null=True)
    reconciled_by: str | None                   = peewee.TextField(null=True)
    reconciled_at: datetime.datetime | None     = peewee.DateTimeField(null=True)

    class Meta:
        table_name = "task_runs"
        indexes = (
            # 启动恢复：按 Agent 捞未终结的运行。
            (("agent_id", "status"), False),
            # 反查某个会话上跑过哪些运行（会话诊断）。
            (("session_id",), False),
        )
