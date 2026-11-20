"""工具调用回执（`tool_invocations`）的数据库访问。

迁出进程内幂等表的理由：重启后无法判断某个外部动作到底执行了没有。内存表在
进程活着时够用，一旦崩溃就只剩"未知"，而"未知"最危险的处置方式就是当成失败重跑。

状态机只有四态，语义刻意不对称：

- `PENDING`：意图已落库，尚未回写结果。
- `SUCCEEDED` / `FAILED`：有明确回执。
- `UNKNOWN`：执行中崩溃或超时，**结果不可确认**。它与 `FAILED` 必须区分开：
  超时可能意味着操作已经生效（消息已发出、命令已执行），当成失败重试就是重复副作用。

因此"同一 `(run_id, tool_call_id)` 再次出现"时的处理取决于状态：
`SUCCEEDED` → 返回旧结果（duplicate）；`PENDING`/`UNKNOWN` → 拒绝重放（不能凭猜测再执行
一遍）；参数哈希不同 → 拒绝（否则"幂等"可以靠改参数绕过）。
"""

from __future__ import annotations

import datetime
import hashlib
import json

from constants import EffectStatus
from model.dbModel.gtToolInvocation import GtToolInvocation

#: 认领结论。调用方据此决定"执行 / 返回旧结果 / 拒绝"。
CLAIM_STARTED = "started"
CLAIM_DUPLICATE = "duplicate"
CLAIM_UNRESOLVED = "unresolved"
CLAIM_CONFLICT = "conflict"
CLAIM_LEDGER_ERROR = "ledger_error"


def args_hash(args: dict[str, object]) -> str:
    """参数摘要：排序后序列化再哈希。

    必须排序：同一份参数在不同调用里字典顺序可能不同，不排序会让"相同调用"
    算出不同哈希，进而被误判成"同 ID 换参数"而拒绝。
    """
    payload = json.dumps(args, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _verdict_for(existing: GtToolInvocation, digest: str) -> str:
    """按既有记录判定本次认领的结论（冲突 / 可重放 / 不可重放）。"""
    if existing.args_hash and existing.args_hash != digest:
        # 同一个调用 id 换了参数：这是异常重放，不是合法重试。
        return CLAIM_CONFLICT
    if existing.effect_status == EffectStatus.SUCCEEDED:
        return CLAIM_DUPLICATE
    # PENDING / UNKNOWN / FAILED：结果不可信或未确认，不允许再执行一次。
    # FAILED 也走这里的原因：无法区分"业务明确失败"与"执行到一半失败"，
    # 一律交给人工核查比自动重试安全。
    return CLAIM_UNRESOLVED


async def claim(
    *,
    run_id: str,
    tool_call_id: str,
    tool_name: str,
    args: dict[str, object],
    effect_key: str | None = None,
) -> tuple[GtToolInvocation | None, str, str]:
    """登记一次工具调用的意图，返回 (记录, 结论, 参数哈希)。

    **用"先插入、撞唯一键再读"而不是"先查再插"**：后者在并发下两个请求可以同时
    查到"不存在"，然后都去执行业务，唯一索引只能挡住第二次插入，挡不住第二次执行。
    插入成功才代表"本次由我执行"，这是唯一的原子认领点。

    结论含义见模块文档。`ledger_error` 表示账本不可用：调用方对**有副作用的工具**
    必须拒绝（不能把内存缓存当作数据库故障时的安全替代），对只读工具可以继续。
    """
    from peewee import IntegrityError

    digest = args_hash(args)
    record = GtToolInvocation(
        run_id=run_id,
        tool_call_id=tool_call_id,
        tool_name=tool_name,
        args_hash=digest,
        effect_status=EffectStatus.PENDING,
        effect_key=effect_key,
        started_at=datetime.datetime.now(),
    )
    try:
        await record.aio_save(force_insert=True)
        return record, CLAIM_STARTED, digest
    except IntegrityError:
        # 唯一键冲突：别人已经认领过。读回来按状态判定，绝不能再执行一次。
        try:
            existing = await _get_quietly(run_id, tool_call_id)
        except Exception:
            return None, CLAIM_LEDGER_ERROR, digest
        if existing is None:
            # 冲突却读不到：状态不可判定，按"不可重放"处理，宁可拒绝也不重复执行。
            return None, CLAIM_UNRESOLVED, digest
        return existing, _verdict_for(existing, digest), digest
    except Exception:
        return None, CLAIM_LEDGER_ERROR, digest


async def _get_quietly(run_id: str, tool_call_id: str) -> GtToolInvocation | None:
    """读回既有记录；独立成函数便于在冲突分支里单独包异常。"""
    return await GtToolInvocation.aio_get_or_none(
        (GtToolInvocation.run_id == run_id) & (GtToolInvocation.tool_call_id == tool_call_id)
    )


async def finish(
    invocation_id: int,
    *,
    status: EffectStatus,
    result: dict[str, object] | None = None,
) -> None:
    """回写执行结果。

    只更新仍是 `PENDING` 的行：`UNKNOWN` 是"结果不可确认"的事实，不能被随后到达的
    一次成功写入覆盖成 SUCCEEDED —— 那会让账本声称"确认成功"，而实际可能有两次执行。
    """
    payload: dict[str, object] = {
        "effect_status": status,
        "finished_at": datetime.datetime.now(),
    }
    if result is not None:
        payload["result_json"] = result
    await (
        GtToolInvocation
        .update(payload)
        .where(
            (GtToolInvocation.id == invocation_id)
            & (GtToolInvocation.effect_status == EffectStatus.PENDING)
        )
        .aio_execute()
    )


async def get_invocation(run_id: str, tool_call_id: str) -> GtToolInvocation | None:
    return await GtToolInvocation.aio_get_or_none(
        (GtToolInvocation.run_id == run_id) & (GtToolInvocation.tool_call_id == tool_call_id)
    )


async def mark_run_unknown(run_id: str) -> int:
    """把某次运行里所有未结算的调用标成 UNKNOWN，返回条数。

    运行结束时调用：这些调用既没拿到回执，也不知道是否生效，只能如实记为未知，
    让后续的重复执行判断（以及人工核查）有据可依。
    """
    return int(
        await (
            GtToolInvocation
            .update(
                effect_status=EffectStatus.UNKNOWN,
                finished_at=datetime.datetime.now(),
            )
            .where(
                (GtToolInvocation.run_id == run_id)
                & (GtToolInvocation.effect_status == EffectStatus.PENDING)
            )
            .aio_execute()
        )
    )
