from __future__ import annotations

import datetime

import peewee

from constants import EffectStatus

from .base import DbModelBase, EnumField, JsonField


class GtToolInvocation(DbModelBase):
    """单次工具调用的落库记录（迁移 0023，替代进程内幂等表）。

    原先幂等表与运行上下文都在内存，重启即失忆；重启后既无法判断某个外部动作
    执行了没有，也无法阻止它被重复执行。这里至少把"意图"与"回执"留下来。

    两个边界必须记清：

    - `(run_id, tool_call_id)` **只在单次运行内**去重。跨 run、跨代次的重复副作用
      不能靠它，要靠 `task_effects` 的稳定 `effect_key`。
    - 同 `tool_call_id` 换了参数必须拒绝（`args_hash` 不同），否则"幂等"可以靠改参数绕过。
    """

    run_id:        str                          = peewee.CharField()
    tool_call_id:  str                          = peewee.CharField()
    tool_name:     str                          = peewee.CharField()
    # 参数摘要：同 ID 不同参数视为异常重放，直接拒绝而不是执行。
    args_hash:     str                          = peewee.CharField(default="")
    effect_status: EffectStatus                 = EnumField(EffectStatus, default=EffectStatus.PENDING)
    # 有外部副作用的调用必须给稳定键，供 task_effects 跨代次核对。
    effect_key:    str | None                    = peewee.CharField(null=True)
    result_json:   dict                         = JsonField(default=dict)
    started_at:    datetime.datetime | None      = peewee.DateTimeField(null=True)
    finished_at:   datetime.datetime | None      = peewee.DateTimeField(null=True)

    class Meta:
        table_name = "tool_invocations"
        indexes = (
            # 启动恢复：捞出所有"未结算/结果未知"的副作用。
            (("effect_status",), False),
            (("run_id",), False),
        )
