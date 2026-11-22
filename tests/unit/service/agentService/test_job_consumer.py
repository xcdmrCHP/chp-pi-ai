"""JobConsumer 单元测试：测试任务消费逻辑。"""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from constants import AgentActivityStatus, AgentActivityType, AgentStatus, ScheduleJobStatus, ScheduleJobType, TaskStatus
from exception import TogoException
from model.dbModel.gtAgent import GtAgent
from model.dbModel.gtAgentTask import GtAgentTask
from model.dbModel.gtScheduleJob import GtScheduleJob
from service import taskRunService
from service.agentService import jobConsumer as consumer_module
from service.agentService.agentTurnRunner import AgentTurnRunner
from service.agentService.driver import piDriver
from service.agentService.jobConsumer import JobConsumer

@pytest.fixture
def mock_gt_agent():
    gt_agent = MagicMock(spec=GtAgent)
    gt_agent.id = 1
    return gt_agent


@pytest.fixture
def mock_turn_runner():
    turn_runner = MagicMock()
    turn_runner.run_task_turn = AsyncMock()
    return turn_runner


@pytest.fixture
def reconciliation_gate(monkeypatch):
    """隔离新增的消费层依赖，避免既有消费测试受真实账本状态影响。"""
    gate = AsyncMock(return_value=False)
    monkeypatch.setattr(taskRunService, "needs_reconciliation", gate)
    return gate


@pytest.fixture
def consumer(mock_gt_agent, mock_turn_runner, reconciliation_gate):
    with patch("service.agentService.jobConsumer.AgentTurnRunner", return_value=mock_turn_runner):
        with patch("service.agentService.jobConsumer.agentActivityService") as mock_activity_svc:
            mock_activity_svc.add_activity = AsyncMock()
            c = JobConsumer(gt_agent=mock_gt_agent, system_prompt="test")
            c._mock_activity_service = mock_activity_svc
            yield c


@pytest.fixture
def single_job_queue(consumer, mock_gt_agent, monkeypatch):
    """保留单个 job 的最终状态与写入记录，防止失败后又被覆盖为完成。"""
    job = GtScheduleJob(
        id=401,
        agent_id=mock_gt_agent.id,
        job_type=ScheduleJobType.ROOM_MESSAGE,
        status=ScheduleJobStatus.PENDING,
        task_data={"room_id": 1},
    )

    async def claim_job(job_id, previous_status, next_status):
        """校验消费层认领条件，避免用不匹配的 job 假装完成状态流转。"""
        assert job_id == job.id
        assert previous_status == job.status
        job.status = next_status
        return job

    async def update_job(job_id, status, error_message=None):
        """同步持有对象，确保断言覆盖最终状态而非仅检查中途调用。"""
        assert job_id == job.id
        job.status = status
        job.error_message = error_message

    fetch = AsyncMock(side_effect=[job, None])
    claim = AsyncMock(side_effect=claim_job)
    update = AsyncMock(side_effect=update_job)
    manager = consumer_module.gtScheduleJobManager
    monkeypatch.setattr(manager, "get_first_unfinished_job", fetch)
    monkeypatch.setattr(manager, "transition_job_status", claim)
    monkeypatch.setattr(manager, "update_job_status", update)
    monkeypatch.setattr(manager, "has_consumable_job", AsyncMock(return_value=False))
    monkeypatch.setattr(consumer, "_check_and_schedule_collaboration_tasks", AsyncMock())
    return SimpleNamespace(job=job, fetch=fetch, claim=claim, update=update)


@pytest.mark.asyncio
async def test_consume_reconciliation_blocks_before_turn(
    consumer, mock_turn_runner, reconciliation_gate, single_job_queue, monkeypatch,
):
    """待核查必须在宿主入口前失败，并保留人工核对提示及结构化错误码。"""
    reconciliation_gate.return_value = True
    errors = []

    def capture_error(error_message, error_code):
        """消费循环会吞掉业务异常，保留真实异常以核验文本之外的错误码。"""
        error = TogoException(error_message, error_code)
        errors.append(error)
        return error

    monkeypatch.setattr(consumer_module, "TogoException", capture_error)

    await consumer.consume()

    job = single_job_queue.job
    reconciliation_gate.assert_awaited_once_with(job.id)
    assert job.status == ScheduleJobStatus.FAILED
    assert "待核查" in job.error_message or "核对" in job.error_message
    single_job_queue.update.assert_awaited_once_with(
        job.id, ScheduleJobStatus.FAILED, error_message=job.error_message,
    )
    assert len(errors) == 1
    assert errors[0].error_code == piDriver.ERROR_PI_RUN_NEEDS_RECONCILIATION
    assert errors[0].error_message == job.error_message
    mock_turn_runner.run_task_turn.assert_not_called()
    assert consumer.status == AgentStatus.FAILED
    single_job_queue.fetch.assert_awaited_once()


@pytest.mark.asyncio
async def test_consume_reconciliation_blocks_before_claiming_todo(
    consumer, mock_gt_agent, mock_turn_runner, reconciliation_gate, single_job_queue, monkeypatch,
):
    """待核查的 job 必须保持协作任务为 TODO，避免留下无人执行的在途任务。"""
    agent_task = GtAgentTask(id=42, assignee_id=mock_gt_agent.id, status=TaskStatus.TODO)
    job = single_job_queue.job
    job.job_type = ScheduleJobType.TODO_TASK
    job.task_data = {"agent_task_id": agent_task.id}
    reconciliation_gate.return_value = True

    async def claim_task(assignee_id, agent_task_id):
        """模拟真实认领的状态副作用，使错误的调用顺序可被状态断言捕获。"""
        assert assignee_id == agent_task.assignee_id
        assert agent_task_id == agent_task.id
        agent_task.status = TaskStatus.IN_PROGRESS

    claim = AsyncMock(side_effect=claim_task)
    monkeypatch.setattr(consumer_module.taskService, "claim_task", claim)

    await consumer.consume()

    reconciliation_gate.assert_awaited_once_with(job.id)
    assert job.status == ScheduleJobStatus.FAILED
    assert "请先核对上一轮外部副作用是否已生效，再人工重新触发" in job.error_message
    single_job_queue.update.assert_awaited_once_with(
        job.id, ScheduleJobStatus.FAILED, error_message=job.error_message,
    )
    claim.assert_not_called()
    assert agent_task.status == TaskStatus.TODO
    mock_turn_runner.run_task_turn.assert_not_called()
    assert consumer.status == AgentStatus.FAILED
    single_job_queue.fetch.assert_awaited_once()


@pytest.mark.asyncio
async def test_consume_reconciliation_blocks_todo_without_attention(
    consumer, mock_gt_agent, reconciliation_gate, single_job_queue, monkeypatch,
):
    """防止闸门退回驱动或宿主复核门之后，使无需处理的 TODO_TASK 被误标完成。"""
    job = single_job_queue.job
    job.job_type = ScheduleJobType.TODO_TASK
    job.task_data = {"agent_task_id": 42}
    agent_task = GtAgentTask(id=42, assignee_id=mock_gt_agent.id, reviewer_id=2, status=TaskStatus.DONE)
    runner = AgentTurnRunner(gt_agent=mock_gt_agent, system_prompt="test")
    needs_attention = MagicMock(return_value=False)
    get_task = AsyncMock(return_value=agent_task)
    host_loop = AsyncMock()
    driver_turn = AsyncMock()
    monkeypatch.setattr(runner, "_needs_task_attention", needs_attention)
    monkeypatch.setattr(runner, "_run_turn_loop", host_loop)
    monkeypatch.setattr(runner.driver, "run_task_turn", driver_turn)
    monkeypatch.setattr(consumer_module.gtAgentTaskManager, "get_task", get_task)
    monkeypatch.setattr(consumer_module.taskService, "claim_task", AsyncMock())
    reconciliation_gate.return_value = True

    # 先确认真实宿主确实会提前返回，防止错误的测试前置条件掩盖闸门移位。
    await runner.run_task_turn(job)
    needs_attention.assert_called_once_with(agent_task)
    get_task.assert_awaited_once_with(42)
    host_loop.assert_not_called()
    driver_turn.assert_not_called()
    needs_attention.reset_mock()
    get_task.reset_mock()
    run_turn = AsyncMock(wraps=runner.run_task_turn)
    monkeypatch.setattr(runner, "run_task_turn", run_turn)
    monkeypatch.setattr(consumer, "_turn_runner", runner)

    await consumer.consume()

    reconciliation_gate.assert_awaited_once_with(job.id)
    assert job.status == ScheduleJobStatus.FAILED
    assert job.status != ScheduleJobStatus.COMPLETED
    single_job_queue.update.assert_awaited_once_with(
        job.id, ScheduleJobStatus.FAILED, error_message=job.error_message,
    )
    run_turn.assert_not_called()
    needs_attention.assert_not_called()
    get_task.assert_not_called()
    host_loop.assert_not_called()
    driver_turn.assert_not_called()


@pytest.mark.asyncio
async def test_consume_reconciliation_clear_runs_turn_once(
    consumer, mock_turn_runner, reconciliation_gate, single_job_queue,
):
    """正常账本状态仍须完成一轮消费，防止闸门把所有任务一并拒绝。"""
    reconciliation_gate.return_value = False

    await consumer.consume()

    job = single_job_queue.job
    reconciliation_gate.assert_awaited_once_with(job.id)
    mock_turn_runner.run_task_turn.assert_awaited_once_with(job)
    single_job_queue.update.assert_awaited_once_with(job.id, ScheduleJobStatus.COMPLETED)
    assert job.status == ScheduleJobStatus.COMPLETED
    assert consumer.status == AgentStatus.IDLE
    assert single_job_queue.fetch.await_count == 2


@pytest.mark.asyncio
async def test_consume_no_task_returns_early(consumer, mock_gt_agent, mock_turn_runner):
    with patch("service.agentService.jobConsumer.gtScheduleJobManager") as mock_manager:
        mock_manager.get_first_unfinished_job = AsyncMock(return_value=None)
        mock_manager.has_consumable_job = AsyncMock(return_value=False)

        await consumer.consume()

        mock_manager.get_first_unfinished_job.assert_called_once_with(mock_gt_agent.id)
        mock_turn_runner.run_task_turn.assert_not_called()



@pytest.mark.asyncio
async def test_consume_stops_on_failed_task(consumer, mock_gt_agent, mock_turn_runner):
    pending_task = MagicMock(spec=GtScheduleJob)
    pending_task.id = 100
    pending_task.status = ScheduleJobStatus.PENDING
    pending_task.task_data = {"room_id": 1}

    running_task = MagicMock(spec=GtScheduleJob)
    running_task.id = 100
    running_task.status = ScheduleJobStatus.RUNNING
    running_task.task_data = {"room_id": 1}

    with patch("service.agentService.jobConsumer.gtScheduleJobManager") as mock_manager:
            mock_manager.get_first_unfinished_job = AsyncMock(return_value=pending_task)
            mock_manager.transition_job_status = AsyncMock(return_value=running_task)
            mock_manager.update_job_status = AsyncMock()
            mock_manager.has_consumable_job = AsyncMock(return_value=False)

            mock_turn_runner.run_task_turn = AsyncMock(side_effect=RuntimeError("inference failed"))

            await consumer.consume()

            assert consumer.status == AgentStatus.FAILED
            mock_manager.update_job_status.assert_called_once_with(100, ScheduleJobStatus.FAILED, error_message="inference failed")
            assert consumer._mock_activity_service.add_activity.await_args_list[-1].kwargs == {
                "gt_agent": mock_gt_agent,
                "activity_type": AgentActivityType.AGENT_STATE,
                "status": AgentActivityStatus.SUCCEEDED,
                "detail": AgentStatus.FAILED.name,
                "error_message": "inference failed",
            }


@pytest.mark.asyncio
async def test_consume_running_task_retries_and_keeps_failed_status_on_error(consumer, mock_gt_agent, mock_turn_runner):
    running_task = MagicMock(spec=GtScheduleJob)
    running_task.id = 101
    running_task.status = ScheduleJobStatus.RUNNING
    running_task.task_data = {"room_id": 42}

    with patch("service.agentService.jobConsumer.gtScheduleJobManager") as mock_manager:
        mock_manager.get_first_unfinished_job = AsyncMock(return_value=running_task)
        mock_manager.update_job_status = AsyncMock()

        mock_turn_runner.run_task_turn = AsyncMock(side_effect=RuntimeError("retry failed"))

        await consumer.consume()

        mock_turn_runner.run_task_turn.assert_called_once_with(running_task)
        mock_manager.update_job_status.assert_called_once_with(101, ScheduleJobStatus.FAILED, error_message="retry failed")
        assert consumer.status == AgentStatus.FAILED
        assert consumer._mock_activity_service.add_activity.await_args_list[-1].kwargs == {
            "gt_agent": mock_gt_agent,
            "activity_type": AgentActivityType.AGENT_STATE,
            "status": AgentActivityStatus.SUCCEEDED,
            "detail": AgentStatus.FAILED.name,
            "error_message": "retry failed",
        }




# ─── cancel_current_turn 相关测试 ────────────────────────────


def test_cancel_current_turn_returns_false_when_not_active(consumer):
    """非 ACTIVE 状态时，cancel_current_turn 返回 False。"""
    consumer.status = AgentStatus.IDLE
    assert consumer.cancel_current_turn() is False

    consumer.status = AgentStatus.FAILED
    assert consumer.cancel_current_turn() is False


def test_cancel_current_turn_returns_false_when_no_consumer_task(consumer):
    """ACTIVE 但无消费协程时，cancel_current_turn 返回 False。"""
    consumer.status = AgentStatus.ACTIVE
    consumer._aio_consumer_task = None
    assert consumer.cancel_current_turn() is False


def test_cancel_current_turn_returns_false_when_task_already_done(consumer):
    """ACTIVE 但协程已结束时，cancel_current_turn 返回 False。"""
    consumer.status = AgentStatus.ACTIVE
    done_task = MagicMock()
    done_task.done.return_value = True
    consumer._aio_consumer_task = done_task
    assert consumer.cancel_current_turn() is False


def test_cancel_current_turn_sets_flag_and_cancels_task(consumer):
    """正常情况下，cancel_current_turn 设置 _cancel_requested 并取消 Task。"""
    consumer.status = AgentStatus.ACTIVE
    mock_task = MagicMock()
    mock_task.done.return_value = False
    consumer._aio_consumer_task = mock_task

    result = consumer.cancel_current_turn()

    assert result is True
    assert consumer._cancel_requested is True
    mock_task.cancel.assert_called_once()


@pytest.mark.asyncio
async def test_consume_handles_cancel_request(consumer, mock_gt_agent, mock_turn_runner):
    """人工取消：CancelledError + _cancel_requested=True → 执行 cancel 收尾逻辑。"""
    pending_task = MagicMock(spec=GtScheduleJob)
    pending_task.id = 200
    pending_task.status = ScheduleJobStatus.PENDING

    running_task = MagicMock(spec=GtScheduleJob)
    running_task.id = 200
    running_task.status = ScheduleJobStatus.RUNNING

    # 模拟 cancel_current_turn() 的行为：先设置标志，再引发 CancelledError
    def _simulate_cancel(*args, **kwargs):
        consumer._cancel_requested = True
        raise asyncio.CancelledError

    mock_turn_runner.run_task_turn = AsyncMock(side_effect=_simulate_cancel)
    mock_turn_runner.handle_cancel_turn = AsyncMock()

    with patch("service.agentService.jobConsumer.gtScheduleJobManager") as mock_manager:
        mock_manager.get_first_unfinished_job = AsyncMock(return_value=pending_task)
        mock_manager.transition_job_status = AsyncMock(return_value=running_task)
        mock_manager.update_job_status = AsyncMock()
        mock_manager.has_consumable_job = AsyncMock(return_value=False)

        await consumer.consume()

    # handle_cancel_turn 应被调用
    mock_turn_runner.handle_cancel_turn.assert_awaited_once()
    # task 应被标记为 CANCELLED
    mock_manager.update_job_status.assert_called_once_with(200, ScheduleJobStatus.CANCELLED, error_message="cancelled by user")
    # 活动记录应包含 CANCELLED
    cancel_activity_calls = [
        call for call in consumer._mock_activity_service.add_activity.await_args_list
        if call.kwargs.get("status") == AgentActivityStatus.CANCELLED
    ]
    assert len(cancel_activity_calls) == 1
    # 最终状态应是 IDLE（不是 FAILED）
    assert consumer.status == AgentStatus.IDLE
    # flag 应已重置
    assert consumer._cancel_requested is False


@pytest.mark.asyncio
async def test_consume_reraises_cancelled_error_when_not_human_stop(consumer, mock_gt_agent, mock_turn_runner):
    """非人工取消的 CancelledError（如 hot reload）应原样 re-raise。"""
    pending_task = MagicMock(spec=GtScheduleJob)
    pending_task.id = 300
    pending_task.status = ScheduleJobStatus.PENDING

    running_task = MagicMock(spec=GtScheduleJob)
    running_task.id = 300
    running_task.status = ScheduleJobStatus.RUNNING

    mock_turn_runner.run_task_turn = AsyncMock(side_effect=asyncio.CancelledError)
    mock_turn_runner.handle_cancel_turn = AsyncMock()

    with patch("service.agentService.jobConsumer.gtScheduleJobManager") as mock_manager:
        mock_manager.get_first_unfinished_job = AsyncMock(return_value=pending_task)
        mock_manager.transition_job_status = AsyncMock(return_value=running_task)
        mock_manager.update_job_status = AsyncMock()

        # _cancel_requested 保持 False（默认）
        consumer._cancel_requested = False

        with pytest.raises(asyncio.CancelledError):
            await consumer.consume()

    # handle_cancel_turn 不应被调用
    mock_turn_runner.handle_cancel_turn.assert_not_awaited()
    # task 状态不应被更新（CancelledError 直接穿透）
    mock_manager.update_job_status.assert_not_called()


@pytest.mark.asyncio
async def test_consume_resets_cancel_flag_at_entry(consumer, mock_turn_runner):
    """consume() 入口应防御性重置 _cancel_requested。"""
    consumer._cancel_requested = True  # 残留的脏状态

    with patch("service.agentService.jobConsumer.gtScheduleJobManager") as mock_manager:
        mock_manager.get_first_unfinished_job = AsyncMock(return_value=None)
        mock_manager.has_consumable_job = AsyncMock(return_value=False)

        await consumer.consume()

    assert consumer._cancel_requested is False


# ─── 任务驱动型唤醒（TODO_TASK）相关测试 ────────────────────────────


@pytest.mark.asyncio
async def test_check_and_schedule_creates_collaboration_task(consumer, mock_gt_agent):
    """有活跃协作任务且无已有调度记录时，应自动创建 TODO_TASK 调度。"""
    mock_agent_task = MagicMock()
    mock_agent_task.id = 42
    mock_agent_task.title = "整理文档"

    with patch("service.agentService.jobConsumer.gtScheduleJobManager") as mock_sched_mgr:
        mock_sched_mgr.has_pending_collaboration_job = AsyncMock(return_value=False)
        mock_sched_mgr.create_job = AsyncMock()

        with patch("dal.db.gtAgentTaskManager.get_first_active_task", new=AsyncMock(return_value=mock_agent_task)):
            await consumer._check_and_schedule_collaboration_tasks()

        mock_sched_mgr.create_job.assert_awaited_once_with(
            mock_gt_agent.id,
            ScheduleJobType.TODO_TASK,
            {"agent_task_id": 42},
        )


@pytest.mark.asyncio
async def test_check_and_schedule_skips_when_no_active_task(consumer):
    """无活跃协作任务时，不创建调度记录。"""
    with patch("service.agentService.jobConsumer.gtScheduleJobManager") as mock_sched_mgr:
        mock_sched_mgr.create_job = AsyncMock()

        with patch("dal.db.gtAgentTaskManager.get_first_active_task", new=AsyncMock(return_value=None)):
            await consumer._check_and_schedule_collaboration_tasks()

        mock_sched_mgr.create_job.assert_not_awaited()


@pytest.mark.asyncio
async def test_check_and_schedule_idempotent_when_already_scheduled(consumer, mock_gt_agent):
    """已有 PENDING TODO_TASK 调度记录时，不重复创建（幂等）。"""
    mock_agent_task = MagicMock()
    mock_agent_task.id = 42
    mock_agent_task.title = "整理文档"

    with patch("service.agentService.jobConsumer.gtScheduleJobManager") as mock_sched_mgr:
        mock_sched_mgr.has_pending_collaboration_job = AsyncMock(return_value=True)
        mock_sched_mgr.create_job = AsyncMock()

        with patch("dal.db.gtAgentTaskManager.get_first_active_task", new=AsyncMock(return_value=mock_agent_task)):
            await consumer._check_and_schedule_collaboration_tasks()

        mock_sched_mgr.create_job.assert_not_awaited()


@pytest.mark.asyncio
async def test_consume_triggers_collaboration_task_check_after_completion(consumer, mock_gt_agent, mock_turn_runner):
    """任务完成（COMPLETED）后，应调用 _check_and_schedule_collaboration_tasks。"""
    pending_task = MagicMock(spec=GtScheduleJob)
    pending_task.id = 100
    pending_task.status = ScheduleJobStatus.PENDING
    pending_task.task_data = {"room_id": 1}

    running_task = MagicMock(spec=GtScheduleJob)
    running_task.id = 100
    running_task.status = ScheduleJobStatus.RUNNING
    running_task.task_data = {"room_id": 1}

    with patch("service.agentService.jobConsumer.gtScheduleJobManager") as mock_manager:
        mock_manager.get_first_unfinished_job = AsyncMock(side_effect=[pending_task, None])
        mock_manager.transition_job_status = AsyncMock(return_value=running_task)
        mock_manager.update_job_status = AsyncMock()
        mock_manager.has_consumable_job = AsyncMock(return_value=False)

        with patch.object(consumer, "_check_and_schedule_collaboration_tasks", new=AsyncMock()) as mock_check:
            await consumer.consume()
            mock_check.assert_awaited_once()


# ─── 认领置位（D5=(a)，#68）相关测试 ────────────────────────────


@pytest.mark.asyncio
async def test_claim_collaboration_task_delegates_to_service(consumer):
    """认领置位应委托 `taskService.claim_task(assignee_id, agent_task_id)`。"""
    with patch("service.taskService.claim_task", new=AsyncMock()) as mock_claim:
        await consumer._claim_collaboration_task(42)

    mock_claim.assert_awaited_once_with(consumer.gt_agent.id, 42)


@pytest.mark.asyncio
async def test_claim_collaboration_task_propagates_errors(consumer):
    """认领置位失败必须上抛：吞掉会让"任务被副作用阻断"的执行继续跑完整轮。"""
    with patch("service.taskService.claim_task", new=AsyncMock(side_effect=RuntimeError("boom"))):
        with pytest.raises(RuntimeError):
            await consumer._claim_collaboration_task(42)


@pytest.mark.asyncio
async def test_consume_fails_job_when_claim_task_raises(consumer, mock_gt_agent, mock_turn_runner):
    """认领置位抛异常 ⇒ 本轮不执行、job 记失败。

    认领失败现在意味着任务被副作用阻断（UNKNOWN）或账本不可读；继续执行会让闸门失效，
    因此消费循环必须走失败分支，而不是"照常执行完成"。
    """
    pending_task = MagicMock(spec=GtScheduleJob)
    pending_task.id = 100
    pending_task.status = ScheduleJobStatus.PENDING
    pending_task.job_type = ScheduleJobType.TODO_TASK
    pending_task.task_data = {"room_id": 1, "agent_task_id": 42}

    running_task = MagicMock(spec=GtScheduleJob)
    running_task.id = 100
    running_task.status = ScheduleJobStatus.RUNNING
    running_task.job_type = ScheduleJobType.TODO_TASK
    running_task.task_data = {"room_id": 1, "agent_task_id": 42}

    with patch("service.agentService.jobConsumer.gtScheduleJobManager") as mock_manager:
        mock_manager.get_first_unfinished_job = AsyncMock(side_effect=[pending_task, None])
        mock_manager.transition_job_status = AsyncMock(return_value=running_task)
        mock_manager.update_job_status = AsyncMock()
        mock_manager.has_consumable_job = AsyncMock(return_value=False)

        with patch.object(consumer, "_check_and_schedule_collaboration_tasks", new=AsyncMock()):
            with patch("service.taskService.claim_task", new=AsyncMock(side_effect=RuntimeError("claim boom"))):
                await consumer.consume()  # 不应抛出

    # 本轮不执行，job 进入失败分支并保留原因
    mock_turn_runner.run_task_turn.assert_not_called()
    mock_manager.update_job_status.assert_any_await(
        100, ScheduleJobStatus.FAILED, error_message="claim boom",
    )


@pytest.mark.asyncio
async def test_consume_blocks_when_reconciliation_gate_unreadable(
    consumer, mock_turn_runner, reconciliation_gate, single_job_queue, monkeypatch,
):
    """闸门不可读时必须阻断执行，而不是当成"不需要核查"放行。

    没有证据就执行，等于在数据库抖动期间重跑可能已生效的外部操作；
    正确处置是本轮 job 失败并等人工处理。
    """
    errors = []

    def capture_error(error_message, error_code):
        """保留真实异常，便于断言错误码而不只是文案。"""
        error = TogoException(error_message, error_code)
        errors.append(error)
        return error

    reconciliation_gate.side_effect = TogoException(
        "无法确认待核查状态", piDriver.ERROR_PI_RUN_LEDGER_UNAVAILABLE,
    )
    monkeypatch.setattr(consumer_module, "TogoException", capture_error)

    await consumer.consume()

    job = single_job_queue.job
    assert job.status == ScheduleJobStatus.FAILED
    mock_turn_runner.run_task_turn.assert_not_called()
    single_job_queue.update.assert_awaited_once_with(
        job.id, ScheduleJobStatus.FAILED, error_message=job.error_message,
    )
    # 错误码由 taskRunService 的闸门函数负责（其单测覆盖），这里只锁定"不放行"。
    assert "无法确认待核查状态" in (job.error_message or "")
