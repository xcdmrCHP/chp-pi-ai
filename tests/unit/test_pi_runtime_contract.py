"""Pi 接入契约的单元测试。

覆盖的是"错了会静默产生错误业务结果"的点，而不是实现细节：

- run_id / 租约必须由 job 与 attempt 决定，重放才不会重复执行副作用；
- 结算必须要求业务完成信号，否则 frame 会被误标成功；
- 加急能力位与循环所有权必须解耦，否则 Pi 的 steer 会被判不可用；
- 工具桥的拒绝顺序（先租约、后幂等）不能倒置。
"""

from __future__ import annotations

# 重模块（service / model / peewee）一律在用例内导入：collect 会执行本文件的顶层
# 导入，而 chat_flow 的 forked 用例要在子进程重新导入全部已加载模块；顶层导入重模块
# 会拉长该窗口，让时间敏感的用例更容易超时。
# 见 .docs/note/pitfalls/chat-flow-timing-flaky.md。
import pytest


class _HistoryItem:
    """最小 history item：与 AgentHistoryStore 的元素形状一致。"""

    def __init__(self, role: object, content: str) -> None:
        self.role = role
        self.message = type("Msg", (), {"content": content})()


class _FakeHost:
    """只提供驱动真正读取的字段，避免把 DB/房间依赖拖进单测。"""

    def __init__(self, items: list[_HistoryItem]) -> None:
        self.gt_agent = type("GtAgent", (), {"id": 7, "name": "unit-agent"})()
        self.system_prompt = "系统提示"
        self.agent_workdir = "/tmp/pi-unit"
        self._history = items
        self.tool_registry = type("Registry", (), {})()


def _make_driver(items: list[_HistoryItem]) -> object:
    """构造不启动运行时的驱动实例；只测纯逻辑，不发请求。"""
    from constants import DriverType
    from service.agentService.driver.base import AgentDriverConfig
    from service.agentService.driver.piDriver import PiAgentDriver

    return PiAgentDriver(
        _FakeHost(items),  # type: ignore[arg-type]
        AgentDriverConfig(
            driver_type=DriverType.PI,
            options={"team_id": 3, "runtime_url": "http://127.0.0.1:1", "runtime_token": "x" * 16},
        ),
    )


def _make_job(job_id: int = 11, attempt: int | None = None) -> object:
    """构造只填必要字段的 job；不落库。"""
    from constants import ScheduleJobType
    from model.dbModel.gtScheduleJob import GtScheduleJob

    task_data = {} if attempt is None else {"pi_attempt": attempt}
    return GtScheduleJob(id=job_id, agent_id=7, job_type=ScheduleJobType.ROOM_MESSAGE, task_data=task_data)


def test_driver_declares_capabilities_independently() -> None:
    """循环所有权与加急能力必须是两个独立声明。

    当前 Pi 的 steer 注入链路未接线，所以 `supports_steer` 是 False（加急会明确
    降级为普通消息）。它仍需是独立属性：接线完成后只改这一处即可打开。
    """
    driver = _make_driver([])
    # 循环在 Node 里，宿主管线不能驱动：否则两套循环并存。
    assert driver.host_managed_turn_loop is False
    # 独立声明：不能由 host_managed_turn_loop 推导（否则接线时无法单独打开）。
    assert driver.supports_steer is False


def test_steer_capability_of_base_driver_follows_turn_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    """旧驱动默认沿用宿主管循环的结论，避免这次改动让既有加急功能回归。"""
    from service.agentService.driver.base import AgentDriver, AgentDriverConfig

    base = AgentDriver(_FakeHost([]), AgentDriverConfig())  # type: ignore[arg-type]
    assert base.host_managed_turn_loop is False
    assert base.supports_steer is False


def test_run_id_is_stable_per_job_and_attempt() -> None:
    """同一 job 的同一 attempt 必须得到同一个 run_id，重放才能幂等。"""
    driver = _make_driver([])
    job = _make_job()
    assert driver._build_run_id(job) == "job-11-a1"
    # 属性重算不能引入随机性。
    assert driver._build_run_id(job) == "job-11-a1"
    # 换 attempt 才算新运行，租约代次同步推进。
    assert driver._build_run_id(_make_job(attempt=2)) == "job-11-a2"
    assert driver._lease_epoch(_make_job(attempt=2)) == 2


def test_attempt_falls_back_to_one_on_invalid_value() -> None:
    """脏数据不能让整轮崩掉，也不能复用异常代次。"""
    from model.dbModel.gtScheduleJob import GtScheduleJob

    driver = _make_driver([])
    assert driver._lease_epoch(_make_job(attempt=0)) == 1
    assert driver._lease_epoch(GtScheduleJob(id=12, agent_id=7, task_data={"pi_attempt": "abc"})) == 1


def test_turn_prompt_uses_last_user_message() -> None:
    """取最后一条用户消息：房间轮次与协作任务注入的都是完整 prompt。"""
    from constants import OpenaiApiRole

    driver = _make_driver([
        _HistoryItem(OpenaiApiRole.USER, "旧消息"),
        _HistoryItem(OpenaiApiRole.ASSISTANT, "旧回复"),
        _HistoryItem(OpenaiApiRole.USER, "本轮完整提示"),
    ])
    assert driver._build_turn_prompt(_make_job()) == "本轮完整提示"


def test_turn_prompt_ignores_non_user_and_empty_content() -> None:
    """没有可用提示词时返回空串，交给上层按"无事可做"收尾。"""
    from constants import OpenaiApiRole

    driver = _make_driver([
        _HistoryItem(OpenaiApiRole.USER, "   "),
        _HistoryItem(OpenaiApiRole.TOOL, "工具结果"),
    ])
    assert driver._build_turn_prompt(_make_job()) == ""


@pytest.fixture
def consumer_without_work(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch):
    """保留真实宿主的两条空转路径，替换存储与运行时以验证消费边界。"""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from constants import RoomState, ScheduleJobStatus, ScheduleJobType, TaskStatus
    from exception import TogoException
    from model.dbModel.gtAgent import GtAgent
    from model.dbModel.gtAgentTask import GtAgentTask
    from service.agentService import jobConsumer as consumer_module

    consumer = consumer_module.JobConsumer(gt_agent=GtAgent(id=7, name="unit-agent"), system_prompt="测试")
    runner = consumer._turn_runner
    runner.driver = _make_driver([])
    runner.run_task_turn = AsyncMock(wraps=runner.run_task_turn)
    driver_call = AsyncMock(wraps=runner.driver.run_task_turn)
    monkeypatch.setattr(runner.driver, "run_task_turn", driver_call)
    prompt_builder = Mock(wraps=runner.driver._build_turn_prompt)
    monkeypatch.setattr(runner.driver, "_build_turn_prompt", prompt_builder)
    job = _make_job()
    job.job_type = getattr(ScheduleJobType, request.param)
    job.status = ScheduleJobStatus.RUNNING
    job.task_data = {"agent_task_id": 42, "room_id": 1}
    # DONE 任务由真实复核门判定无需处理，避免仅靠模拟 runner 的返回值掩盖回归。
    agent_task = GtAgentTask(id=42, assignee_id=7, reviewer_id=8, status=TaskStatus.DONE)
    assert runner._needs_task_attention(agent_task) is False
    get_task = AsyncMock(return_value=agent_task)
    monkeypatch.setattr(consumer_module.gtAgentTaskManager, "get_task", get_task)
    # 房间替身只提供空消息路径需要的接口，确保该分支也不会进入驱动。
    room = SimpleNamespace(room_id=1, name="空房间", state=RoomState.IDLE, handle_finish_request=AsyncMock())
    monkeypatch.setattr(consumer_module.taskService, "claim_task", AsyncMock())
    monkeypatch.setattr("service.agentService.agentTurnRunner.roomService.get_room", lambda room_id: room)
    monkeypatch.setattr(runner, "collect_room_messages", AsyncMock(return_value=0))
    monkeypatch.setattr(runner, "_wake_next_turn_if_unread", AsyncMock())
    monkeypatch.setattr(consumer, "_check_and_schedule_collaboration_tasks", AsyncMock())
    manager = consumer_module.gtScheduleJobManager
    fetch = AsyncMock(side_effect=[job, None])
    update = AsyncMock()
    monkeypatch.setattr(manager, "get_first_unfinished_job", fetch)
    monkeypatch.setattr(manager, "update_job_status", update)
    gate = AsyncMock()
    monkeypatch.setattr(consumer_module.taskRunService, "needs_reconciliation", gate)
    exception_factory = Mock(wraps=TogoException)
    monkeypatch.setattr(consumer_module, "TogoException", exception_factory)
    return SimpleNamespace(
        consumer=consumer, runner=runner, job=job, gate=gate, update=update, fetch=fetch,
        get_task=get_task, driver_call=driver_call, prompt_builder=prompt_builder,
        exception_factory=exception_factory,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("consumer_without_work", ["ROOM_MESSAGE", "TODO_TASK"], indirect=True)
@pytest.mark.parametrize("job_status", ["PENDING", "FAILED", "RUNNING"])
async def test_pending_reconciliation_blocks_turn_without_prompt(
    consumer_without_work, job_status: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    """所有可消费状态都应在宿主空转前失败，不能把待核查账本覆盖成成功。"""
    import logging
    from unittest.mock import AsyncMock

    from constants import AgentStatus, ScheduleJobStatus
    from service.agentService import jobConsumer as consumer_module
    from service.agentService.driver import piDriver as pi_driver_module

    case = consumer_without_work
    case.job.status = getattr(ScheduleJobStatus, job_status)
    claim = AsyncMock(return_value=case.job)
    monkeypatch.setattr(consumer_module.gtScheduleJobManager, "transition_job_status", claim)
    case.gate.return_value = True

    with caplog.at_level(logging.INFO):
        await case.consumer.consume()

    case.gate.assert_awaited_once_with(case.job.id)
    case.update.assert_awaited_once()
    assert case.update.await_args.args == (case.job.id, ScheduleJobStatus.FAILED)
    error_message = case.update.await_args.kwargs["error_message"]
    assert "待核查" in error_message
    assert "副作用" in error_message
    assert "先核对上一轮外部副作用是否已生效" in error_message
    assert "人工重新触发" in error_message
    case.exception_factory.assert_called_once_with(error_message, pi_driver_module.ERROR_PI_RUN_NEEDS_RECONCILIATION)
    assert case.consumer.status == AgentStatus.FAILED
    case.fetch.assert_awaited_once()
    case.runner.run_task_turn.assert_not_called()
    case.get_task.assert_not_awaited()
    case.driver_call.assert_not_called()
    case.prompt_builder.assert_not_called()
    assert "无待处理提示词，跳过本轮" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("consumer_without_work", ["ROOM_MESSAGE", "TODO_TASK"], indirect=True)
async def test_turn_without_prompt_returns_when_reconciliation_is_clear(consumer_without_work) -> None:
    """放行后真实宿主仍可通过任务终态或房间空消息正常完成，且无需进入驱动。"""
    from constants import AgentStatus, ScheduleJobStatus, ScheduleJobType

    case = consumer_without_work
    case.gate.return_value = False

    await case.consumer.consume()

    case.gate.assert_awaited_once_with(case.job.id)
    case.runner.run_task_turn.assert_awaited_once_with(case.job)
    case.update.assert_awaited_once_with(case.job.id, ScheduleJobStatus.COMPLETED)
    assert case.consumer.status == AgentStatus.IDLE
    case.exception_factory.assert_not_called()
    case.driver_call.assert_not_called()
    # 对照组必须真实走到任务读取，证明 DONE 的复核分支确实参与了验证。
    if case.job.job_type == ScheduleJobType.TODO_TASK:
        case.get_task.assert_awaited_once_with(42)


@pytest.mark.asyncio
@pytest.mark.parametrize("job_type", ["ROOM_MESSAGE", "TODO_TASK"])
async def test_driver_without_prompt_skips_without_ledger_check(
    job_type: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    """驱动保留空提示词语义，闸门只能由消费层维护，避免两份规则逐渐分叉。"""
    import logging
    from unittest.mock import AsyncMock, Mock

    from constants import ScheduleJobType
    from service.agentService.driver import piDriver as pi_driver_module

    driver = _make_driver([])
    job = _make_job()
    job.job_type = getattr(ScheduleJobType, job_type)
    assert driver._build_turn_prompt(job) == ""
    monkeypatch.setattr(driver, "_client", object())
    gate = AsyncMock(return_value=True)
    monkeypatch.setattr(pi_driver_module.taskRunService, "needs_reconciliation", gate)
    prompt_builder = Mock(wraps=driver._build_turn_prompt)
    monkeypatch.setattr(driver, "_build_turn_prompt", prompt_builder)

    with caplog.at_level(logging.INFO, logger=pi_driver_module.__name__):
        result = await driver.run_task_turn(job, 0)

    assert result is None
    gate.assert_not_awaited()
    prompt_builder.assert_called_once_with(job)
    assert "无待处理提示词，跳过本轮" in caplog.text


@pytest.fixture(autouse=True)
def _stub_activity(monkeypatch: pytest.MonkeyPatch):
    """替换活动记录：它需要真实 GtAgent，单测只关心结算判定。"""
    from service.agentService.driver import piDriver as pi_driver_module

    recorded: list[str] = []

    async def fake_add_activity(**kwargs):
        recorded.append(kwargs.get("detail", ""))
        return None

    monkeypatch.setattr(pi_driver_module.agentActivityService, "add_activity", fake_add_activity)
    return recorded


@pytest.fixture(autouse=True)
def _stub_ledger(monkeypatch: pytest.MonkeyPatch):
    """把工具回执账本降级成"总是首次认领"。

    本文件测的是协议与结算判定，不启动数据库；而账本不可用时**有副作用的工具会被
    失败闭合拒绝**（这是刻意的安全行为）。若不替换，这些用例会因为"数据库没起"
    而拒绝执行，测不到它们真正关心的东西。账本本身的行为由
    `tests/integration/test_tool_invocation_ledger` 覆盖。
    """
    from service import piToolBridgeService

    class _Recorder:
        id = 1

    async def fake_claim(**kwargs):
        return _Recorder(), piToolBridgeService.gtToolInvocationManager.CLAIM_STARTED, "digest"

    async def fake_finish(invocation_id, *, status, result=None):
        return None

    monkeypatch.setattr(piToolBridgeService.gtToolInvocationManager, "claim", fake_claim)
    monkeypatch.setattr(piToolBridgeService.gtToolInvocationManager, "finish", fake_finish)

    async def fake_owns(agent_id: int, run_id: str, lease_epoch: int) -> bool:
        """工具执行前的实时所有权校验同样依赖数据库，这里按"仍持有"放行。"""
        return True

    # 所有权判定的真实行为（被接管后拒绝）由 tests/integration/test_run_ledger 覆盖。
    monkeypatch.setattr(piToolBridgeService.gtAgentRunLeaseManager, "owns", fake_owns)


@pytest.fixture(autouse=True)
def _stub_run_ledger(monkeypatch: pytest.MonkeyPatch):
    """把运行账本替换成"总是认领成功"。

    本文件不启动数据库；而账本不可用时驱动现在会**拒绝执行**（失败闭合），
    不替换的话这些协议用例会在认领阶段就退出，测不到结算、中止与收尾行为。
    账本真实行为由 `tests/integration/test_run_ledger` 覆盖。
    """
    from service import taskRunService

    class _Claim:
        run_id = "job-11-a1"
        task_run_id = 1
        lease_epoch = 1

    async def fake_claim(*args, **kwargs):
        return taskRunService.ClaimOutcome(claim=_Claim(), reason=taskRunService.CLAIMED)

    async def fake_finish(*args, **kwargs):
        return None

    async def fake_mark_running(*args, **kwargs):
        return None

    monkeypatch.setattr(taskRunService, "claim", fake_claim)
    monkeypatch.setattr(taskRunService, "finish", fake_finish)
    monkeypatch.setattr(taskRunService, "mark_running", fake_mark_running)


@pytest.mark.asyncio
async def test_settle_rejects_success_without_business_signal() -> None:
    """运行成功但业务未完成时必须抛错，不能让 job 被标为 COMPLETED。"""
    from service.agentService.driver.piRuntimeClient import PiRunResult

    driver = _make_driver([])
    result = PiRunResult(
        run_id="job-11-a1", status="NEEDS_RECONCILIATION", business_completed=False,
    )
    from exception import TogoException
    from service.agentService.driver.piDriver import ERROR_PI_RUN_NEEDS_RECONCILIATION

    with pytest.raises(TogoException) as exc:
        await driver._settle(_make_job(), result)
    assert exc.value.error_code == ERROR_PI_RUN_NEEDS_RECONCILIATION


@pytest.mark.asyncio
async def test_settle_rejects_failed_run() -> None:
    """运行失败同样要抛错，让 JobConsumer 走 FAILED 分支而不是继续推进。"""
    from service.agentService.driver.piRuntimeClient import PiRunResult

    driver = _make_driver([])
    result = PiRunResult(run_id="job-11-a1", status="FAILED", business_completed=False, error="boom")
    from exception import TogoException
    from service.agentService.driver.piDriver import ERROR_PI_RUN_FAILED

    with pytest.raises(TogoException) as exc:
        await driver._settle(_make_job(), result)
    assert exc.value.error_code == ERROR_PI_RUN_FAILED


@pytest.mark.asyncio
async def test_settle_accepts_completed_run() -> None:
    """两个条件都满足时正常返回，不抛错。"""
    from service.agentService.driver.piRuntimeClient import PiRunResult

    driver = _make_driver([])
    result = PiRunResult(run_id="job-11-a1", status="SUCCEEDED", business_completed=True)
    await driver._settle(_make_job(), result)


@pytest.mark.asyncio
async def test_tool_bridge_rejects_unknown_run() -> None:
    """未登记的运行不能触发任何业务动作。"""
    from service import piToolBridgeService

    piToolBridgeService.reset()
    result = await piToolBridgeService.execute_tool(
        run_id="missing", lease_epoch=1, tool_call_id="c1", tool_name="send_chat_msg", args={},
    )
    assert result.status == "rejected"


@pytest.mark.asyncio
async def test_tool_bridge_checks_lease_before_idempotency(monkeypatch: pytest.MonkeyPatch) -> None:
    """旧代次即使携带已缓存的 tool_call_id 也必须被拒，不能靠缓存绕过租约。"""
    from service import piToolBridgeService

    piToolBridgeService.reset()
    piToolBridgeService.register_run(
        "run-1", agent_id=7, team_id=3, lease_epoch=2, room_id=None, job_id=11,
    )

    calls: list[str] = []

    async def fake_run_tool_call(function_args: str, context=None):
        calls.append(getattr(context, "tool_name", ""))
        return {"success": True, "message": "ok"}

    from service import funcToolService

    monkeypatch.setattr(funcToolService, "run_tool_call", fake_run_tool_call)

    first = await piToolBridgeService.execute_tool(
        run_id="run-1", lease_epoch=2, tool_call_id="c1", tool_name="send_chat_msg", args={"msg": "hi"},
    )
    assert first.status == "ok"

    replay = await piToolBridgeService.execute_tool(
        run_id="run-1", lease_epoch=2, tool_call_id="c1", tool_name="send_chat_msg", args={"msg": "hi"},
    )
    assert replay.status == "duplicate"
    assert len(calls) == 1, "重放不得再次执行业务逻辑"

    stale = await piToolBridgeService.execute_tool(
        run_id="run-1", lease_epoch=1, tool_call_id="c1", tool_name="send_chat_msg", args={"msg": "hi"},
    )
    assert stale.status == "rejected"
    piToolBridgeService.reset()


@pytest.mark.asyncio
async def test_failed_run_advances_attempt(monkeypatch: pytest.MonkeyPatch) -> None:
    """失败后必须推进 attempt 并落库，否则重试会命中旧 run_id 拿到旧结果。"""
    from dal.db import gtScheduleJobManager

    written: list[tuple[int, dict]] = []

    async def fake_update(job_id: int, task_data: dict) -> None:
        written.append((job_id, task_data))

    monkeypatch.setattr(gtScheduleJobManager, "update_job_task_data", fake_update)

    driver = _make_driver([])
    job = _make_job(attempt=1)
    with pytest.raises(Exception):
        await driver._settle(job, _settle_result("FAILED", False))

    assert written == [(11, {"pi_attempt": 2})]
    # 内存对象同步更新，后续同一 job 再算 attempt 不会读到旧值。
    assert job.task_data["pi_attempt"] == 2


@pytest.mark.asyncio
async def test_successful_run_does_not_advance_attempt(monkeypatch: pytest.MonkeyPatch) -> None:
    """成功不推进代次：否则一次成功运行会被记成"又来了一次尝试"。"""
    from dal.db import gtScheduleJobManager

    written: list[tuple[int, dict]] = []

    async def fake_update(job_id: int, task_data: dict) -> None:
        written.append((job_id, task_data))

    monkeypatch.setattr(gtScheduleJobManager, "update_job_task_data", fake_update)

    driver = _make_driver([])
    job = _make_job(attempt=1)
    await driver._settle(job, _settle_result("SUCCEEDED", True))
    assert written == []


def _settle_result(status: str, completed: bool):
    """构造结算用的运行结果。"""
    from service.agentService.driver.piRuntimeClient import PiRunResult

    return PiRunResult(run_id="job-11-a1", status=status, business_completed=completed)


def test_system_prompt_carries_tool_contract() -> None:
    """工具行动约定必须随系统提示下发。

    Pi 的循环在 Node 里，宿主的 hint/reminder 机制不参与；约定不下发时模型只输出
    文字，既不进聊天室也不结束本轮（真实验收时已实测到）。
    """
    driver = _make_driver([])
    prompt = driver._effective_system_prompt
    assert "send_chat_msg" in prompt
    assert "finish_action" in prompt


@pytest.mark.asyncio
async def test_finish_action_receives_schedule_job(monkeypatch: pytest.MonkeyPatch) -> None:
    """工具上下文必须带 schedule_job。

    `finish_action` 用 `schedule_job.job_type` 判断当前是不是协作任务；
    传 None 会让「任务还没做完」的收尾被当成普通房间轮次放行。
    """
    from service import piToolBridgeService, funcToolService

    piToolBridgeService.reset()
    piToolBridgeService.register_run(
        "run-todo", agent_id=7, team_id=3, lease_epoch=1,
        room_id=None, job_id=21, job_type=_todo_job_type(), agent_task_id=99,
    )
    seen: list[tuple[str, object]] = []

    async def fake_run_tool_call(function_args: str, context=None):
        seen.append((context.tool_name, context.schedule_job))
        return {"success": True, "message": "ok"}

    monkeypatch.setattr(funcToolService, "run_tool_call", fake_run_tool_call)
    await piToolBridgeService.execute_tool(
        run_id="run-todo", lease_epoch=1, tool_call_id="c1", tool_name="finish_action", args={},
    )

    tool_name, job = seen[0]
    assert tool_name == "finish_action"
    assert job is not None, "schedule_job 不能是 None"
    assert job.job_type == _todo_job_type()
    assert job.task_data["agent_task_id"] == 99
    piToolBridgeService.reset()


@pytest.mark.asyncio
async def test_room_message_job_type_defaults_correctly(monkeypatch: pytest.MonkeyPatch) -> None:
    """房间轮次的工具上下文也要能还原 job_type，不能被误判成协作任务。"""
    from service import piToolBridgeService, funcToolService

    piToolBridgeService.reset()
    piToolBridgeService.register_run(
        "run-room", agent_id=7, team_id=3, lease_epoch=1, room_id=5, job_id=22,
    )
    captured: list[object] = []

    async def fake_run_tool_call(function_args: str, context=None):
        captured.append(context.schedule_job)
        return {"success": True, "message": "ok"}

    monkeypatch.setattr(funcToolService, "run_tool_call", fake_run_tool_call)
    await piToolBridgeService.execute_tool(
        run_id="run-room", lease_epoch=1, tool_call_id="c1", tool_name="send_chat_msg", args={},
    )
    job = captured[0]
    assert job is not None
    from constants import ScheduleJobType

    assert job.job_type == ScheduleJobType.ROOM_MESSAGE
    piToolBridgeService.reset()


def test_turn_prompt_requires_injected_content() -> None:
    """Pi 路径的提示词由 AgentTurnRunner 注入 history，驱动只取最后一条 USER。

    回归点：此前 Pi 分支没有注入任务提示词，驱动会取到上一轮的旧房间消息。
    """
    from constants import OpenaiApiRole

    driver = _make_driver([
        _HistoryItem(OpenaiApiRole.USER, "上一轮的旧消息"),
        _HistoryItem(OpenaiApiRole.USER, "本轮的协作任务通知"),
    ])
    assert driver._build_turn_prompt(_make_job()) == "本轮的协作任务通知"


@pytest.mark.asyncio
async def test_wait_run_returns_archived_events_for_reconciliation(monkeypatch: pytest.MonkeyPatch) -> None:
    """归档仅证明有历史事件，即使轮询期限已到也应直接返回待核查。"""
    from unittest.mock import AsyncMock, call

    from service.agentService.driver.piRuntimeClient import PiRuntimeClient

    client = PiRuntimeClient("http://127.0.0.1:1", "x" * 16)
    events = [{"seq": 1}, {"seq": 2}, {"seq": 3}]
    request = AsyncMock(side_effect=[{"status": "ARCHIVED", "event_count": 3}, {"events": events}])
    monkeypatch.setattr(client, "_request", request)

    # 零秒期限让旧逻辑立即抛超时，回归测试无需等待真实的轮询间隔。
    result = await client.wait_run("job-11-a1", timeout_seconds=0)

    assert result.run_id == "job-11-a1"
    assert result.status == "NEEDS_RECONCILIATION"
    assert result.business_completed is False
    assert result.events == events
    assert result.error and all(
        hint in result.error for hint in ("运行时已重启", "原运行终态不可知", "人工核查", "避免重试")
    )
    # 只查一次状态，再按常规接口从头取事件，不等待后续状态变化。
    assert request.await_args_list == [
        call("GET", "/internal/v1/runs/job-11-a1"),
        call("GET", "/internal/v1/runs/job-11-a1/events?after_seq=0"),
    ]


@pytest.mark.asyncio
async def test_timeout_triggers_abort(monkeypatch: pytest.MonkeyPatch) -> None:
    """等待超时必须主动中止运行时。

    否则 Node 里的循环继续跑，而工具上下文已被清理：后续工具全部被拒，
    形成「Python 认为失败、Node 仍在产生副作用」的不一致。
    """
    from constants import OpenaiApiRole
    from service.agentService.driver.piRuntimeClient import PiRuntimeError

    # 必须有可用的本轮提示词，否则驱动会在发起 run 之前就返回。
    driver = _make_driver([_HistoryItem(OpenaiApiRole.USER, "本轮提示")])
    aborted: list[tuple[str, str]] = []

    class _FakeClient:
        async def ensure_session_record(self, **_kwargs):
            # 服务层取会话要的是完整记录（账本需要 session_file）；
            # 只提供 ref 的旧替身会在这里暴露成 AttributeError。
            return {"session_ref": "pisess-x", "session_file": "/x.jsonl", "cwd": "/w"}

        async def start_run(self, **_kwargs):
            return {"status": "accepted"}

        async def wait_run(self, run_id, timeout_seconds=0):
            raise PiRuntimeError("超时")

        async def abort_run(self, run_id, reason):
            aborted.append((run_id, reason))
            return {"status": "cancellation_accepted"}

    driver._client = _FakeClient()  # type: ignore[assignment]

    from service import piToolBridgeService

    with pytest.raises(PiRuntimeError):
        await driver.run_task_turn(_make_job(), 1)

    assert len(aborted) == 1
    assert aborted[0][0] == "job-11-a1"
    # 中止后运行上下文必须清理干净
    assert piToolBridgeService._runs.get("job-11-a1") is None


def _todo_job_type():
    """协作任务类型的枚举值；单独取一次避免多处重复导入。"""
    from constants import ScheduleJobType

    return ScheduleJobType.TODO_TASK


@pytest.mark.asyncio
async def test_settle_closes_host_active_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    """结算后必须关闭宿主侧的 active turn。

    回归点：Pi 的工具结果不经过 host 循环，不打 ROOM_TURN_FINISH。不补这一条，
    `has_active_turn()` 会一直为真，后续每一轮都被当成"续跑上一轮"而不注入新消息，
    表现为 Agent 一直重复上一轮内容（真实服务上复现过）。
    """
    from service.agentService.driver import piDriver as pi_driver_module  # noqa: F401

    closed: list[str] = []

    class _History:
        """同时提供"可迭代出本轮提示词"与 close_active_turn 两件事。"""

        def __iter__(self):
            from constants import OpenaiApiRole

            return iter([_HistoryItem(OpenaiApiRole.USER, "本轮提示")])

        async def close_active_turn(self, note: str) -> None:
            closed.append(note)

    host = _FakeHost([])
    host._history = _History()  # type: ignore[assignment]

    from constants import DriverType
    from service.agentService.driver.base import AgentDriverConfig
    from service.agentService.driver.piDriver import PiAgentDriver
    from service.agentService.driver.piRuntimeClient import PiRunResult

    driver = PiAgentDriver(
        host,  # type: ignore[arg-type]
        AgentDriverConfig(driver_type=DriverType.PI, options={"team_id": 3}),
    )

    class _Client:
        async def ensure_session_record(self, **_kwargs):
            # 服务层取会话要的是完整记录（账本需要 session_file）；
            # 只提供 ref 的旧替身会在这里暴露成 AttributeError。
            return {"session_ref": "pisess-x", "session_file": "/x.jsonl", "cwd": "/w"}

        async def start_run(self, **_kwargs):
            return {"status": "accepted"}

        async def wait_run(self, run_id, timeout_seconds=0):
            return PiRunResult(run_id=run_id, status="SUCCEEDED", business_completed=True)

    driver._client = _Client()  # type: ignore[assignment]
    await driver.run_task_turn(_make_job(), 1)

    assert len(closed) == 1
    assert "Pi Runtime" in closed[0]


@pytest.mark.asyncio
async def test_settle_closes_turn_even_on_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """失败路径也要关闭，否则一次失败会让该 Agent 永远停在"有未完成 turn"。"""
    closed: list[str] = []

    class _History:
        """失败路径同样需要一条可用的本轮提示词。"""

        def __iter__(self):
            from constants import OpenaiApiRole

            return iter([_HistoryItem(OpenaiApiRole.USER, "本轮提示")])

        async def close_active_turn(self, note: str) -> None:
            closed.append(note)

    host = _FakeHost([])
    host._history = _History()  # type: ignore[assignment]

    from constants import DriverType
    from service.agentService.driver.base import AgentDriverConfig
    from service.agentService.driver.piDriver import PiAgentDriver
    from service.agentService.driver.piRuntimeClient import PiRunResult

    driver = PiAgentDriver(
        host,  # type: ignore[arg-type]
        AgentDriverConfig(driver_type=DriverType.PI, options={"team_id": 3}),
    )

    class _Client:
        async def ensure_session_record(self, **_kwargs):
            # 服务层取会话要的是完整记录（账本需要 session_file）；
            # 只提供 ref 的旧替身会在这里暴露成 AttributeError。
            return {"session_ref": "pisess-x", "session_file": "/x.jsonl", "cwd": "/w"}

        async def start_run(self, **_kwargs):
            return {"status": "accepted"}

        async def wait_run(self, run_id, timeout_seconds=0):
            return PiRunResult(run_id=run_id, status="FAILED", business_completed=False, error="boom")

    driver._client = _Client()  # type: ignore[assignment]
    with pytest.raises(Exception):
        await driver.run_task_turn(_make_job(), 1)
    assert len(closed) == 1


def test_tool_result_text_keeps_stdout() -> None:
    """工具结果文本必须保留数据主体，不能只剩说明文案。

    回归点：`container_bash` 返回 `{success, exit_code, stdout, message}`，
    只发 message 会让模型"执行成功但看不到任何输出"（真实验收时模型据此判定
    "未回显 stdout"，改用写文件再读回绕过）。
    """
    from service.piToolBridgeService import _result_to_text

    text = _result_to_text(
        {"success": True, "exit_code": 0, "stdout": "x86_64\nUID=0\n", "message": "命令执行完成"}
    )
    assert "x86_64" in text, text
    assert "命令执行完成" in text, text


def test_tool_result_text_prefers_body_for_file_content() -> None:
    """文件读写类工具用 `content` 承载数据，同样不能被 message 顶掉。"""
    from service.piToolBridgeService import _result_to_text

    assert _result_to_text({"success": True, "content": "文件内容"}) == "文件内容"


def test_tool_result_text_falls_back_to_message() -> None:
    """没有数据主体的工具（如 send_chat_msg）继续只回 message。"""
    from service.piToolBridgeService import _result_to_text

    assert _result_to_text({"success": True, "message": "消息已送达"}) == "消息已送达"


def test_room_turn_uses_agent_scoped_session() -> None:
    """房间轮次在第一阶段按 Agent 复用会话（保持跨房间连续的记忆表现）。

    第二阶段才会切到 room 级隔离；这里锁定"不要提前切"，否则用户会突然觉得
    Agent 换个房间就失忆。
    """
    from constants import ScheduleJobType

    driver = _make_driver([])
    job = _make_job()
    job.task_data = {"room_id": 9}
    job.job_type = ScheduleJobType.ROOM_MESSAGE

    mode, scope = driver._session_scope(job)
    assert mode == "project"
    assert scope == "", "Agent 级会话不需要 scope_key"


def test_todo_task_uses_task_scoped_session() -> None:
    """协作任务按任务隔离，且同一任务的重试继续复用同一会话。"""
    from constants import ScheduleJobType

    driver = _make_driver([])
    job = _make_job()
    job.task_data = {"agent_task_id": 99}
    job.job_type = ScheduleJobType.TODO_TASK

    mode, scope = driver._session_scope(job)
    assert mode == "task"
    assert scope == "task:99"

    # 重试（attempt 变化）仍落在同一 scope 上，上下文不丢。
    retry = _make_job(attempt=2)
    retry.task_data = {"agent_task_id": 99}
    retry.job_type = ScheduleJobType.TODO_TASK
    assert driver._session_scope(retry) == ("task", "task:99")


def test_task_without_id_is_rejected_instead_of_falling_back() -> None:
    """任务 job 缺 agent_task_id 时必须拒绝。

    回退到 Agent 会话看起来"更宽容"，代价是把任务上下文写进房间对话，并把本该
    任务级的执行悄悄降级成一次普通发言 —— 两个后果都比直接报错严重。
    """
    import pytest

    from constants import ScheduleJobType
    from exception import TogoException
    from service.agentService.driver.piDriver import ERROR_PI_TASK_SCOPE_MISSING

    driver = _make_driver([])
    job = _make_job()
    job.task_data = {}
    job.job_type = ScheduleJobType.TODO_TASK

    with pytest.raises(TogoException) as caught:
        driver._session_scope(job)
    assert caught.value.error_code == ERROR_PI_TASK_SCOPE_MISSING


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "should_advance"),
    [
        # 运行抛错：需要一次真正的新运行，代次必须推进，否则重试命中幂等缓存。
        ("FAILED", True),
        # 用户主动叫停：job 不会再被认领，推进代次只会把它记成一次失败尝试。
        ("CANCELLED", False),
        # 外部副作用不可确认：推进代次会真的再执行一遍可能已生效的操作，
        # 保持代次则重试只会拿到同一个"待核查"结论（卡住但安全）。
        ("NEEDS_RECONCILIATION", False),
    ],
)
async def test_settle_advances_attempt_only_for_retryable_failures(
    status: str, should_advance: bool, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """只有可重试的失败才推进执行代次。

    代次的作用是让下一次 run_id 变化，从而避开运行时的幂等缓存。把它当成
    "出错了就 +1"会带来两个后果：取消被记成失败尝试；待核查状态下重复执行
    可能已经生效的外部副作用。后者无法用日志补救。
    """
    from exception import TogoException
    from service.agentService.driver.piRuntimeClient import PiRunResult

    driver = _make_driver([])
    advanced: list[object] = []

    async def fake_advance(job: object) -> None:
        advanced.append(job)

    monkeypatch.setattr(driver, "_advance_attempt", fake_advance)
    # 活动记录由文件级 autouse fixture 顶替，这里不再手工调用。

    result = PiRunResult(run_id="job-11-a1", status=status, business_completed=False, error="x")
    with pytest.raises(TogoException):
        await driver._settle(_make_job(), result)

    assert bool(advanced) is should_advance
