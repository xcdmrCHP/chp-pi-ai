"""Pi 工具桥的业务侧实现。

Pi（Node）运行中调用工具时，经 ``/internal/v1/tools/execute`` 交给这里执行。
分层意图：controller 只做协议与鉴权，真正的业务判定与副作用落在本 service。

三条硬约束（都来自真实踩过的失败模式）：

1. **未知 run 一律拒绝**。运行上下文由 driver 在启动 run 前登记；没登记的调用
   无法确定属于哪个 Agent/房间，放行等于让外部请求凭空触发业务动作。
2. **租约校验先于幂等命中**。已被接管的运行即使携带旧 tool_call_id，也必须拒绝，
   不能让"缓存里有结果"变成绕过租约的通道。
3. **副作用只执行一次**。同一 ``(run_id, tool_call_id)`` 重放返回首次结果，
   绝不再跑一遍业务逻辑（重复发言、重复改任务状态是最典型的后果）。

阶段说明：登记表与幂等表目前是进程内内存。进程重启会丢失，届时已执行的副作用
无法凭表判断 —— 这部分必须迁到数据库（``task_runs``/``tool_invocations``），
属于后续工单；在迁移完成前，重启后的运行按"待核查"处理，不自动重放。
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any

from constants import EffectStatus, ScheduleJobType
from dal.db import gtAgentRunLeaseManager, gtToolInvocationManager
from model.dbModel.gtScheduleJob import GtScheduleJob
from service import containerExecService, funcToolService, roomService
from service.roomService import ToolCallContext

logger = logging.getLogger(__name__)

# 本轮结束类工具：成功即表示"这个 Agent 这一轮主动收尾"。
_FINISH_TOOL_NAME = "finish_action"


@dataclass
class PiRunContext:
    """一次 Pi 运行所需的业务上下文。

    只存标识，不存 ORM 对象：运行可能跨多轮 await，持有对象会让状态快照失真。
    """

    run_id: str
    agent_id: int
    team_id: int
    lease_epoch: int
    room_id: int | None = None
    job_id: int | None = None
    # 调度类型与协作任务 id：`finish_action` 要靠它们判断"这是不是协作任务"。
    # 之前只传 job_id、工具上下文里 schedule_job=None，导致协作任务的收尾校验被整段跳过。
    # 存枚举本身而不是字符串：ScheduleJobType 是 auto() 枚举，value 是整数，
    # 转成 str 再解析会丢类型（"2" 无法回推成成员），协作任务因此被误判成房间轮次。
    job_type: ScheduleJobType = ScheduleJobType.ROOM_MESSAGE
    agent_task_id: int | None = None
    # 任务级临时容器 ID（容器开启且任务有 worktree 时由驱动创建），供容器工具执行时使用。
    run_container_id: str | None = None
    # 已返回给模型的工具结论，键为 tool_call_id。
    results: dict[str, "PiToolResult"] = field(default_factory=dict)


@dataclass(frozen=True)
class PiToolResult:
    """工具执行结论；``completed`` 表示业务侧认可本轮可以结束。"""

    status: str
    completed: bool
    result_text: str
    message: str = ""


# run_id → 运行上下文。运行结束由 `forget_run` 清理，避免进程内表无限增长。
_runs: dict[str, PiRunContext] = {}


def register_run(
    run_id: str,
    *,
    agent_id: int,
    team_id: int,
    lease_epoch: int,
    room_id: int | None = None,
    job_id: int | None = None,
    job_type: ScheduleJobType = ScheduleJobType.ROOM_MESSAGE,
    agent_task_id: int | None = None,
    run_container_id: str | None = None,
) -> PiRunContext:
    """登记一次运行。重复登记同一 run_id 视为同一运行（幂等）。"""
    existing = _runs.get(run_id)
    if existing is not None:
        return existing
    context = PiRunContext(
        run_id=run_id,
        agent_id=agent_id,
        team_id=team_id,
        lease_epoch=lease_epoch,
        room_id=room_id,
        job_id=job_id,
        job_type=job_type,
        agent_task_id=agent_task_id,
        run_container_id=run_container_id,
    )
    _runs[run_id] = context
    return context


def forget_run(run_id: str) -> None:
    """运行结束后清理进程内上下文。"""
    _runs.pop(run_id, None)


async def finalize_run(run_id: str) -> int:
    """运行收尾：把仍未结算的工具调用标成 UNKNOWN，再清上下文。

    为什么必须有这一步：运行结束时若有工具调用既没拿到回执、也没抛错（进程被杀、
    等待超时），账本会停在 PENDING。PENDING 与 UNKNOWN 在后续判断里必须区分开 ——
    前者可能还在执行，后者是"执行过但结果不可知"，两者都不能当作成功或失败重放，
    但 UNKNOWN 才是事实描述。返回被标记的条数，便于日志核对。
    """
    marked = 0
    try:
        marked = await gtToolInvocationManager.mark_run_unknown(run_id)
    except Exception:
        logger.exception("[PI] 未结算工具调用标记失败: run_id=%s", run_id)
    if marked:
        logger.warning("[PI] 运行结束仍有未结算工具调用，已标为 UNKNOWN: run_id=%s count=%d", run_id, marked)
    forget_run(run_id)
    return marked


def reset() -> None:
    """清空全部运行上下文；仅用于测试与进程级重启。"""
    _runs.clear()


#: 结束本轮的工具名。只有它成功才代表业务侧认可"这一轮结束"。
FINISH_TOOL_NAME = "finish_action"


async def describe_tools(run_id: str) -> dict[str, Any]:
    """返回该运行可用工具的 OpenAI schema 与结束类工具名。

    为什么由 Python 提供而不是 Node 硬编码：工具的参数名、必填项与权限都由业务侧
    定义，Node 另写一份必然漂移（真实验收时就出现了 `finish_action(reason=...)`
    与业务签名不匹配、`send_chat_msg` 缺 `room_name`）。这里直接用注册表里的
    schema，保证两个驱动看到同一份工具定义。
    """
    from service import funcToolService
    from service.agentService import toolRegistry
    from dal.db import gtAgentManager

    context = _runs.get(run_id)
    if context is None:
        return {"status": "rejected", "message": f"未知运行: {run_id}", "tools": []}

    agent = await gtAgentManager.get_agent_by_id(context.agent_id)
    if agent is None:
        return {"status": "rejected", "message": f"Agent 不存在: {context.agent_id}", "tools": []}

    # 与其它驱动共用同一套授权推导：先按 Agent 的 allow_tools 解析出工具名，
    # 只暴露它本来就能用的工具，避免 Pi 越权看到别的工具。
    exec_tool_names = set(funcToolService.EXEC_TOOL_NAMES)
    registry = toolRegistry.AgentToolRegistry()
    for tool in funcToolService.get_tools():
        registry.register(
            tool,
            funcToolService.run_tool_call,
            marks_turn_finish=tool.function.name == FINISH_TOOL_NAME,
        )
    specs = toolRegistry.build_runtime_allow_specs(agent.allow_tools, is_root_leader=False)
    allowed_names = set(registry.resolve_enabled_tool_names(specs))

    # 执行容器工具额外追加：它们不进 allow_tools 授权集（那是角色模板层面的可见工具），
    # 是否可用只由"容器是否真的能干活"决定 —— 列给模型一个注定失败的工具，
    # 会让它把环境问题误判成自己用错了参数。
    exec_tools = []
    if containerExecService.is_available():
        exec_tools = funcToolService.get_exec_tools()

    tools = []
    for tool in list(funcToolService.get_tools()) + exec_tools:
        name = tool.function.name
        # 容器工具不走 allow_tools 过滤，其余仍按 Agent 授权集判断。
        if name not in exec_tool_names and name not in allowed_names:
            continue
        payload = tool.model_dump(mode="json", by_alias=True)
        # 结束类工具单独标记：运行时据此判断"哪个工具的结果意味着本轮可以结束"。
        payload["marks_turn_finish"] = name == FINISH_TOOL_NAME
        tools.append(payload)
    return {
        "status": "ok",
        "finish_tool_names": [FINISH_TOOL_NAME],
        "tools": tools,
    }


#: 工具返回里"数据主体"的字段名，按优先级排列。
#:
#: 只把 `message` 发给模型是不够的：容器命令的 stdout、文件内容、查询结果都在这些键里，
#: 丢掉它们等于让模型"执行成功但看不到结果"（实测模型会回一句
#: "container_bash 未回显 stdout"，然后改用写文件再读回来绕过）。
_PAYLOAD_BODY_KEYS = ("content", "stdout", "result", "data")


def _result_to_text(payload: dict[str, Any]) -> str:
    """把工具返回字典转成给模型看的文本。

    规则：主体数据（content/stdout/result/data）与说明文案（message）都保留；
    两者都没有时整体序列化，保证模型总能拿到内容而不是空串。
    """
    body = ""
    for key in _PAYLOAD_BODY_KEYS:
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            body = value.strip()
            break
        if value is not None and not isinstance(value, str):
            body = json.dumps(value, ensure_ascii=False)
            break

    message = payload.get("message")
    has_message = isinstance(message, str) and message.strip()

    if body and has_message:
        return f"{message}\n{body}"
    if body:
        return body
    if has_message:
        return message
    return json.dumps(payload, ensure_ascii=False)


async def _verify_ownership(context: "PiRunContext", tool_name: str) -> PiToolResult | None:
    """读库确认本次运行仍持有租约；返回 None 表示放行。

    读库失败时的取舍：有副作用的工具（`_FAIL_CLOSED_TOOLS`）拒绝，只读工具放行。
    理由与回执账本一致——没有所有权证据就去改外部状态，等于放弃 fencing；
    而读操作重复执行没有危害，全部拒绝只会让一次数据库抖动变成整轮不可用。
    """
    try:
        still_owner = await gtAgentRunLeaseManager.owns(
            context.agent_id, context.run_id, context.lease_epoch,
        )
    except Exception:
        if tool_name in _FAIL_CLOSED_TOOLS:
            logger.error(
                "[PI] 租约状态不可读，拒绝有副作用的工具: run_id=%s tool=%s",
                context.run_id, tool_name,
            )
            return PiToolResult(
                status="rejected",
                completed=False,
                result_text="",
                message=(
                    "无法确认当前运行仍持有租约，已拒绝该操作: "
                    f"{tool_name}。请核查上一轮结果后再试"
                ),
            )
        logger.warning(
            "[PI] 租约状态不可读，仅只读工具放行: run_id=%s tool=%s", context.run_id, tool_name,
        )
        return None

    if still_owner:
        return None
    logger.warning(
        "[PI] 运行已失去租约所有权，拒绝工具: run_id=%s epoch=%s tool=%s",
        context.run_id, context.lease_epoch, tool_name,
    )
    return PiToolResult(
        status="rejected",
        completed=False,
        result_text="",
        message=f"当前运行已失去租约所有权（可能已被接管），已拒绝: {tool_name}",
    )


async def execute_tool(
    *,
    run_id: str,
    lease_epoch: int,
    tool_call_id: str,
    tool_name: str,
    args: dict[str, Any],
) -> PiToolResult:
    """执行一次工具调用；所有拒绝路径都返回结构化结论而不是抛异常。"""
    context = _runs.get(run_id)
    if context is None:
        # 未登记 = 无法确定属于哪个 Agent，必须拒绝而不是"尽力执行"。
        return PiToolResult(
            status="rejected",
            completed=False,
            result_text="",
            message=f"未知运行: {run_id}",
        )

    if lease_epoch != context.lease_epoch:
        return PiToolResult(
            status="rejected",
            completed=False,
            result_text="",
            message=f"租约代次不匹配: 期望 {context.lease_epoch}, 收到 {lease_epoch}",
        )

    # 以上比较的只是"消息里带的代次"与"本进程记着的代次"是否一致，不能证明现在仍拥有租约：
    # 租约可能在运行期间过期并被其它执行者接管。工具是真正产生副作用的地方，
    # 所以这里必须每次读库确认所有权（agent + run + epoch 三者一致且未过期）。
    ownership_error = await _verify_ownership(context, tool_name)
    if ownership_error is not None:
        return ownership_error

    # 幂等必须在租约校验之后：否则旧代次可以靠缓存绕过租约。
    #
    # 两级幂等：进程内缓存挡重复调用（快），账本挡跨进程/重启的重复调用（可靠）。
    # 先查内存：命中就不必碰数据库。
    cached = context.results.get(tool_call_id)
    if cached is not None:
        return PiToolResult(
            status="duplicate",
            completed=cached.completed,
            result_text=cached.result_text,
            message=cached.message,
        )

    record, verdict, _digest = await gtToolInvocationManager.claim(
        run_id=run_id,
        tool_call_id=tool_call_id,
        tool_name=tool_name,
        args=args,
        effect_key=_effect_key_for(tool_name, args),
    )

    if verdict == gtToolInvocationManager.CLAIM_DUPLICATE and record is not None:
        # 账本里有成功回执：跨进程重放也能直接得到旧结果，不再执行业务。
        replayed = _payload_to_result(record.result_json or {})
        context.results[tool_call_id] = replayed
        return PiToolResult(
            status="duplicate",
            completed=replayed.completed,
            result_text=replayed.result_text,
            message=replayed.message,
        )

    if verdict == gtToolInvocationManager.CLAIM_CONFLICT:
        # 同一调用 id 换了参数：不是合法重试，拒绝而不是"尽力执行一次"。
        return PiToolResult(
            status="rejected",
            completed=False,
            result_text="",
            message=f"工具调用参数与首次记录不一致，已拒绝: {tool_name}/{tool_call_id}",
        )

    if verdict == gtToolInvocationManager.CLAIM_UNRESOLVED:
        # 上次结果不可确认（执行中崩溃/超时）。再执行一遍可能造成重复副作用，
        # 只能如实拒绝，把判断留给人工核对。
        return PiToolResult(
            status="rejected",
            completed=False,
            result_text="",
            message=(
                f"该工具调用上次的执行结果不可确认，已阻止重复执行: {tool_name}/{tool_call_id}。"
                f"请先核对外部副作用是否已生效"
            ),
        )

    if verdict == gtToolInvocationManager.CLAIM_LEDGER_ERROR:
        # 账本不可用时不能一概放行：没有回执就无法判断"是否已经执行过"，
        # 对有副作用的工具继续执行等于在数据库故障期间放弃幂等保证 ——
        # 重放会重复发消息、重复跑命令。这类工具必须失败闭合。
        # 只读工具没有副作用，放行只是少了一次审计记录，可接受。
        if tool_name in _FAIL_CLOSED_TOOLS:
            logger.error(
                "[PI] 账本不可用，拒绝有副作用的工具调用: run_id=%s call_id=%s tool=%s",
                run_id, tool_call_id, tool_name,
            )
            return PiToolResult(
                status="rejected",
                completed=False,
                result_text="",
                message=(
                    f"运行账本不可用，无法保证该操作只执行一次，已拒绝: {tool_name}/{tool_call_id}"
                ),
            )
        logger.error(
            "[PI] 工具回执写库失败，仅只读工具放行: run_id=%s call_id=%s tool=%s",
            run_id, tool_call_id, tool_name,
        )

    try:
        if tool_name == _FINISH_TOOL_NAME:
            outcome = await _execute_finish_action(context, args)
        else:
            outcome = await _execute_func_tool(context, tool_name, args, tool_call_id)
    except Exception:
        # 执行抛错时结果同样不可确认：标 UNKNOWN 而不是 FAILED，
        # 因为异常可能发生在副作用已经发生之后。
        if record is not None:
            await _finish_quietly(record.id, EffectStatus.UNKNOWN, None)
        raise

    context.results[tool_call_id] = outcome
    if record is not None:
        await _finish_quietly(
            record.id,
            EffectStatus.SUCCEEDED if outcome.status in ("ok", "duplicate") else EffectStatus.FAILED,
            _result_to_payload(outcome),
        )
    return outcome


def _effect_key_for(tool_name: str, args: dict[str, Any]) -> str | None:
    """给有外部副作用的工具算一个稳定效果键；纯读取类工具不产生效果键。

    只对"做了就留下痕迹"的工具计算：容器命令、写文件、发消息。读取类工具重复执行
    没有危害，给它们编效果键只会让账本噪音变多。

    注意这里**只记录不拦截**：效果键是否构成"同一动作"需要业务判断（例如同一房间
    发两条内容相同的消息可能是合法的），所以跨运行的去重留给任务级账本与人工核查，
    本函数只负责把可复算的键留下来。
    """
    if not (tool_name in _EXTERNAL_EFFECT_TOOLS):
        return None
    digest = gtToolInvocationManager.args_hash(args)
    return f"{tool_name}:{digest[:32]}"


#: 会产生外部副作用的工具名前缀/全名。新增有副作用的工具时必须登记到这里，
#: 否则它在账本里没有效果键，跨运行的重放就无从核对。
_EXTERNAL_EFFECT_TOOLS = frozenset({
    "send_chat_msg",
    "container_bash",
    "container_write_file",
})

#: 账本不可用必须失败闭合的工具：有外部副作用的，加上会改动业务状态的收尾工具。
#: `finish_action` 虽不发外部请求，但它把任务状态往前推，重复接受会让"已完成"被记两次。
_FAIL_CLOSED_TOOLS = _EXTERNAL_EFFECT_TOOLS | {_FINISH_TOOL_NAME}


def _result_to_payload(outcome: PiToolResult) -> dict[str, Any]:
    """把工具结论转成可落库的字典，重放时能原样还原。"""
    return {
        "status": outcome.status,
        "completed": outcome.completed,
        "result_text": outcome.result_text,
        "message": outcome.message,
    }


def _payload_to_result(payload: dict[str, Any]) -> PiToolResult:
    """从落库字典还原工具结论；缺字段时给出保守默认值。"""
    return PiToolResult(
        status=str(payload.get("status") or "ok"),
        completed=payload.get("completed") is True,
        result_text=str(payload.get("result_text") or ""),
        message=str(payload.get("message") or ""),
    )


async def _finish_quietly(
    invocation_id: int,
    status: EffectStatus,
    result: dict[str, Any] | None,
) -> None:
    """回写回执，失败只记日志。

    回执写失败不能让已经发生的业务动作"变成失败"：业务已经执行完了，
    这里只是记录。真正需要纠偏的是启动恢复时的 UNKNOWN 汇总。
    """
    try:
        await gtToolInvocationManager.finish(invocation_id, status=status, result=result)
    except Exception:
        logger.exception("[PI] 工具回执写入失败: invocation_id=%s status=%s", invocation_id, status.name)


def _build_tool_call_context(context: PiRunContext, tool_name: str) -> ToolCallContext:
    """还原工具调用所需的业务上下文。

    必须带上 `schedule_job`：`finish_action` 用它判断当前是不是协作任务，
    从而决定要不要校验任务状态。传 None 会让协作任务被当成普通房间轮次直接放行。
    """
    room = roomService.get_room(context.room_id) if context.room_id is not None else None
    job = None
    if context.job_id is not None:
        # 只填工具真正会读的字段，不查库：job 可能已在前一刻被清理，
        # 而这里只需要 job_type 与 task_data 两项事实。
        job = GtScheduleJob(
            id=context.job_id,
            agent_id=context.agent_id,
            job_type=context.job_type,
            task_data={"agent_task_id": context.agent_task_id} if context.agent_task_id else {"room_id": context.room_id},
        )
    return ToolCallContext(
        agent_id=context.agent_id,
        team_id=context.team_id,
        chat_room=room,
        tool_name=tool_name,
        schedule_job=job,
        # 运行标识让工具层区分 Pi 调用（状态流转必须带版本），并把效果记到具体运行。
        run_id=context.run_id,
        # 有临时运行容器时容器工具用它；否则为空，走 Agent 持久容器。
        container_id=context.run_container_id,
    )


async def _execute_func_tool(
    context: PiRunContext,
    tool_name: str,
    args: dict[str, Any],
    tool_call_id: str,
) -> PiToolResult:
    """把工具调用转给现有 funcToolService 执行。

    复用现有工具实现，而不是在 Pi 侧另写一套：团队权限、房间状态、任务状态机
    这些校验必须只有一份，否则两个驱动会走出不同行为。
    """
    tool_context = _build_tool_call_context(context, tool_name)
    payload = await funcToolService.run_tool_call(
        json.dumps(args, ensure_ascii=False),
        tool_context,
    )
    success = payload.get("success", True) is True
    logger.info(
        "[PI] 工具执行完毕: run_id=%s call_id=%s tool=%s success=%s",
        context.run_id, tool_call_id, tool_name, success,
    )
    return PiToolResult(
        status="ok" if success else "error",
        # 普通工具不结束本轮；结束由 finish_action 单独表达。
        completed=False,
        result_text=_result_to_text(payload),
    )


async def _execute_finish_action(context: PiRunContext, args: dict[str, Any]) -> PiToolResult:
    """执行 ``finish_action``，其成功即业务侧认可本轮结束。

    单独走一条路径而不是复用通用分支，是因为只有它的返回值决定 run 的结算状态。
    """
    tool_context = _build_tool_call_context(context, _FINISH_TOOL_NAME)
    payload = await funcToolService.run_tool_call(
        json.dumps(args, ensure_ascii=False),
        tool_context,
    )
    success = payload.get("success", True) is True
    logger.info(
        "[PI] finish_action: run_id=%s success=%s", context.run_id, success,
    )
    return PiToolResult(
        status="ok" if success else "error",
        completed=success,
        result_text=_result_to_text(payload),
    )
