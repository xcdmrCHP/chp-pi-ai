from __future__ import annotations

import peewee

from constants import TaskPriority, TaskStatus

from .base import DbModelBase, EnumField, JsonField


class GtAgentTask(DbModelBase):
    """协作任务记录（Agent 间结构化任务管理）。"""

    team_id:      int            = peewee.IntegerField()
    title:        str            = peewee.TextField()
    description:  str            = peewee.TextField(default='')
    assignee_id:  int            = peewee.IntegerField()
    creator_id:   int            = peewee.IntegerField()
    reviewer_id:  int | None     = peewee.IntegerField(null=True)
    status:       TaskStatus     = EnumField(TaskStatus, default=TaskStatus.TODO)
    priority:     TaskPriority   = EnumField(TaskPriority, default=TaskPriority.NORMAL)
    parent_id:    int | None     = peewee.IntegerField(null=True)
    depends_on:   list[int]      = JsonField(default=list)   # 依赖的 task_id 列表
    room_id:      int | None     = peewee.IntegerField(null=True)
    # 任务绑定的项目与仓库（迁移 0027）。二者均可空：为空时沿用现有 Agent
    # 工作目录，不进入 Worktree 分配；非空为后续按任务开 Worktree 提供依据。
    project_id:    int | None    = peewee.IntegerField(null=True)
    repository_id: int | None    = peewee.IntegerField(null=True)

    class Meta:
        table_name = "agent_tasks"
        indexes = (
            (("team_id", "status"), False),
            (("team_id", "assignee_id"), False),
        )
