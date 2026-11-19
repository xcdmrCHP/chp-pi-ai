from __future__ import annotations

import datetime

import peewee

from constants import PiSessionScopeType, PiSessionStatus

from .base import DbModelBase, EnumField


class GtPiSession(DbModelBase):
    """业务作用域到 Pi 会话文件的映射（迁移 0023）。

    当前这类映射在 Node 的 `sessions.index.json` 里；本表是它的数据库真源，
    切换期间两处并存。之所以必须落库而不是留在运行时：进程重启后映射丢失会让
    所有 Agent 的上下文断成新会话，表现为"重启即失忆"。

    设计要点（见 `.docs/design/2026-11-16-pi-runtime-integration/step2_technical.md` §11）：

    - `scope_id` 用空串表示 Agent 级、**不用 NULL**：SQLite 的唯一索引不比较 NULL，
      一旦用 NULL 表达"无 scope"，同一 Agent 能无限插入重复的 ACTIVE 会话而约束毫无察觉。
    - 同一作用域只有一行的限制**只针对 ACTIVE**（部分唯一索引）。不能用
      `(team,agent,scope)` 上的普通唯一索引：换代与 fork 都需要同一作用域存在多条历史。
    - `generation` 是同一作用域的代次，换代 +1；`parent_session_id` 只记血缘，
      **不复制旧 JSONL**，避免把上一代（可能含跨房间私密内容）整份灌进新会话。
    - `session_file` 由 Node 管理，不由业务 ID 拼出路径；前端不应拿到宿主绝对路径。
    - `config_version` 参与"能否复用"的判定：权限/工具集收紧后，复用旧会话等于让
      旧工具继续可用，这是安全边界，不能只记录不比较。
    """

    session_ref:       str                       = peewee.CharField()
    team_id:           int                       = peewee.IntegerField()
    agent_id:          int                       = peewee.IntegerField()
    scope_type:        PiSessionScopeType        = EnumField(PiSessionScopeType)
    # Agent 级作用域用空串；room 级存 rooms.uuid（不可变），不存 name@team 形式的展示键。
    scope_id:          str                       = peewee.TextField(default="")
    generation:        int                       = peewee.IntegerField(default=0)
    parent_session_id: int | None                = peewee.IntegerField(null=True)
    status:            PiSessionStatus           = EnumField(PiSessionStatus, default=PiSessionStatus.ACTIVE)
    session_file:      str                       = peewee.TextField(default="")
    cwd:               str                       = peewee.TextField(default="")
    config_version:    str                       = peewee.CharField(default="")
    last_run_id:       str | None                = peewee.CharField(null=True)
    last_used_at:      datetime.datetime | None  = peewee.DateTimeField(null=True)

    class Meta:
        table_name = "pi_sessions"
        indexes = (
            # 按作用域取当前会话（最常见的查询）：命中这条即可拿到 ACTIVE 那一行。
            (("team_id", "agent_id", "scope_type", "scope_id"), False),
            # 启动恢复与诊断：按 Agent 列出活跃会话。
            (("agent_id", "status"), False),
        )
