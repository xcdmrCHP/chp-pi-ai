from __future__ import annotations

import datetime

import peewee
import peewee_async

from .base import JsonField, _database_proxy


class GtRunEvent(peewee_async.AioModel):
    """一次运行的事件流记录（迁移 0023）。

    原先事件只在运行时内存里：进程重启即丢失，Web 断线也无法补齐。落库之后才能
    按 `(run_id, seq)` 做增量补齐。

    **刻意不继承 `DbModelBase`**：那个基类带 `updated_at`，而事件是**不可变的**——
    落库即事实，不存在"更新一条事件"。多一个永远不该变的列会误导后来者以为事件可以
    修改，也会让"同序号内容冲突"这件事变含糊（到底哪次算更新？）。

    两条纪律：

    - `seq` 由运行时赋值且连续，接收方以 `(run_id, seq)` 幂等写入后才向前端广播，
      否则前端看到的顺序与落库顺序可能不同。
    - 事件是**事实记录，不是完成信号**。`SUCCEEDED` 仍须由业务侧的 `finish_action`
      回执决定；把"事件里没报错"当成完成，会把模型放弃说话误判成成功。
    """

    id:           int                          = peewee.AutoField()
    run_id:       str                          = peewee.CharField()
    seq:          int                          = peewee.IntegerField()
    event_type:   str                          = peewee.CharField()
    # 只存为审计与回放所需字段；敏感内容按日志脱敏口径处理，不整段透传前端。
    payload_json: dict                         = JsonField(default=dict)
    occurred_at:  datetime.datetime | None      = peewee.DateTimeField(null=True)
    created_at:   datetime.datetime            = peewee.DateTimeField(default=datetime.datetime.now)

    class Meta:
        database = _database_proxy
        legacy_table_names = False
        table_name = "run_events"
        indexes = (
            # 按游标取增量：`seq > after_seq` 顺序读。
            (("run_id", "seq"), False),
        )
