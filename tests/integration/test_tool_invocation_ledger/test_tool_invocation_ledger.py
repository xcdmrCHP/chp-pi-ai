"""工具回执账本（`tool_invocations`）的幂等与安全边界。

把幂等表从进程内存搬到数据库，真正要解决的不是"省一次执行"，而是重启后的判定：

1. **成功回执可重放**：跨进程重放直接返回旧结果，不再执行业务；
2. **结果不可确认时拒绝重放**：`PENDING`/`UNKNOWN`/`FAILED` 都不能当成"可以再跑一遍"。
   超时可能意味着副作用已生效（消息已发、命令已执行），重试就是重复副作用；
3. **同 id 换参数是异常**：否则"幂等"可以靠改参数绕过；
4. **只在 PENDING 上回写终态**：`UNKNOWN` 是事实，不能被随后的一次成功覆盖；
5. **运行结束时把未结算的标成 UNKNOWN**：停在 PENDING 会让下一次无法判断该不该重放。
"""

from __future__ import annotations

import os
import sys

import pytest

import service.ormService as ormService
from constants import EffectStatus
from dal.db import gtAgentRunLeaseManager, gtToolInvocationManager
from model.dbModel.gtToolInvocation import GtToolInvocation
from service import piToolBridgeService
from tests.base import ServiceTestCase

if os.name == "posix" and sys.platform == "darwin":
    os.environ.setdefault("OBJC_DISABLE_INITIALIZE_FORK_SAFETY", "YES")


class TestToolInvocationLedger(ServiceTestCase):
    """验证工具回执的落库规则。"""

    @classmethod
    async def async_setup_class(cls):
        db_path = cls._get_test_db_path()
        await ormService.startup(db_path)

    @classmethod
    async def async_teardown_class(cls):
        await ormService.shutdown()

    async def _reset(self) -> None:
        await GtToolInvocation.delete().aio_execute()

    async def test_first_claim_starts_and_second_is_conflict_on_new_args(self):
        """首次认领进入执行；同 id 换参数被判冲突。"""
        await self._reset()

        record, verdict, _ = await gtToolInvocationManager.claim(
            run_id="job-1-a1", tool_call_id="call-1", tool_name="send_chat_msg",
            args={"room_name": "general", "msg": "hi"},
        )
        assert verdict == gtToolInvocationManager.CLAIM_STARTED
        assert record is not None

        _, again, _ = await gtToolInvocationManager.claim(
            run_id="job-1-a1", tool_call_id="call-1", tool_name="send_chat_msg",
            # 同一个调用 id，内容不同：这是异常重放，不能当成合法重试。
            args={"room_name": "general", "msg": "different"},
        )
        assert again == gtToolInvocationManager.CLAIM_CONFLICT

    async def test_args_hash_is_order_insensitive(self):
        """参数哈希与字典顺序无关，否则同一调用会被误判成换参数。"""
        left = gtToolInvocationManager.args_hash({"a": 1, "b": 2})
        right = gtToolInvocationManager.args_hash({"b": 2, "a": 1})
        assert left == right

    async def test_succeeded_invocation_replays_stored_result(self):
        """成功回执在重放时返回旧结果，不再执行业务。"""
        await self._reset()
        record, _, _ = await gtToolInvocationManager.claim(
            run_id="job-1-a1", tool_call_id="call-1", tool_name="send_chat_msg",
            args={"msg": "hi"},
        )
        assert record is not None
        await gtToolInvocationManager.finish(
            record.id, status=EffectStatus.SUCCEEDED,
            result={"status": "ok", "completed": True, "result_text": "已发送", "message": ""},
        )

        _, verdict, _ = await gtToolInvocationManager.claim(
            run_id="job-1-a1", tool_call_id="call-1", tool_name="send_chat_msg",
            args={"msg": "hi"},
        )

        assert verdict == gtToolInvocationManager.CLAIM_DUPLICATE
        stored = await gtToolInvocationManager.get_invocation("job-1-a1", "call-1")
        assert stored is not None
        assert stored.result_json["result_text"] == "已发送"

    @pytest.mark.parametrize(
        "status",
        # 三种状态都不得重放：PENDING 可能还在执行、UNKNOWN 可能已生效、
        # FAILED 无法区分"业务拒绝"与"执行到一半失败"。
        [EffectStatus.PENDING, EffectStatus.UNKNOWN, EffectStatus.FAILED],
    )
    async def test_unresolved_invocations_are_never_replayed(self, status: EffectStatus):
        """结果不可确认时拒绝再次执行，而不是"尽力重试"。"""
        await self._reset()
        record, _, _ = await gtToolInvocationManager.claim(
            run_id="job-1-a1", tool_call_id="call-1", tool_name="container_bash",
            args={"command": "echo hi"},
        )
        assert record is not None
        if status != EffectStatus.PENDING:
            await gtToolInvocationManager.finish(record.id, status=status)
            # finish 只在 PENDING 上生效；为了构造"已是该状态"的行，直接改库。
            await GtToolInvocation.update(effect_status=status).where(GtToolInvocation.id == record.id).aio_execute()

        _, verdict, _ = await gtToolInvocationManager.claim(
            run_id="job-1-a1", tool_call_id="call-1", tool_name="container_bash",
            args={"command": "echo hi"},
        )

        assert verdict == gtToolInvocationManager.CLAIM_UNRESOLVED

    async def test_finish_does_not_overwrite_unknown(self):
        """`UNKNOWN` 不能被随后到达的成功写入覆盖：那等于谎称"确认成功"。"""
        await self._reset()
        record, _, _ = await gtToolInvocationManager.claim(
            run_id="job-1-a1", tool_call_id="call-1", tool_name="container_bash",
            args={"command": "echo hi"},
        )
        assert record is not None
        await GtToolInvocation.update(effect_status=EffectStatus.UNKNOWN).where(
            GtToolInvocation.id == record.id
        ).aio_execute()

        await gtToolInvocationManager.finish(record.id, status=EffectStatus.SUCCEEDED)

        stored = await gtToolInvocationManager.get_invocation("job-1-a1", "call-1")
        assert stored is not None
        assert stored.effect_status == EffectStatus.UNKNOWN

    async def test_finalize_run_marks_pending_as_unknown(self):
        """运行结束收尾：未结算的调用如实标成 UNKNOWN，并清理进程内上下文。"""
        await self._reset()
        await gtToolInvocationManager.claim(
            run_id="job-9-a1", tool_call_id="call-9", tool_name="send_chat_msg",
            args={"msg": "hi"},
        )

        marked = await piToolBridgeService.finalize_run("job-9-a1")

        assert marked == 1
        stored = await gtToolInvocationManager.get_invocation("job-9-a1", "call-9")
        assert stored is not None
        assert stored.effect_status == EffectStatus.UNKNOWN

    async def test_effect_key_only_for_side_effect_tools(self):
        """只有会留下痕迹的工具才记效果键；读取类工具不该制造账本噪音。"""
        assert piToolBridgeService._effect_key_for("send_chat_msg", {"msg": "hi"})
        assert piToolBridgeService._effect_key_for("container_bash", {"command": "ls"})
        assert piToolBridgeService._effect_key_for("list_tasks", {}) is None

    async def test_unknown_invocation_blocks_the_tool_call(self):
        """端到端：账本里停在 UNKNOWN 的调用会阻止同名同 id 的再次执行。"""
        await self._reset()
        context = piToolBridgeService.register_run(
            "job-11-a1", agent_id=1, team_id=1, lease_epoch=1, room_id=None, job_id=11,
        )
        # 工具执行前会实时校验租约所有权，这里先建立一条真实租约，
        # 否则用例测到的是"失去所有权"而不是"回执不可确认"。
        assert await gtAgentRunLeaseManager.acquire(1, "job-11-a1", "test-owner") is not None
        record, _, _ = await gtToolInvocationManager.claim(
            run_id="job-11-a1", tool_call_id="call-x", tool_name="send_chat_msg",
            args={"room_name": "general", "msg": "hi"},
        )
        assert record is not None
        await GtToolInvocation.update(effect_status=EffectStatus.UNKNOWN).where(
            GtToolInvocation.id == record.id
        ).aio_execute()

        outcome = await piToolBridgeService.execute_tool(
            run_id="job-11-a1",
            lease_epoch=context.lease_epoch,
            tool_call_id="call-x",
            tool_name="send_chat_msg",
            args={"room_name": "general", "msg": "hi"},
        )
        await piToolBridgeService.finalize_run("job-11-a1")

        assert outcome.status == "rejected"
        assert "不可确认" in outcome.message
        assert outcome.completed is False


class TestToolOwnershipGuard(ServiceTestCase):
    """工具执行前的实时所有权校验：被接管后旧运行不得继续产生副作用。"""

    @classmethod
    async def async_setup_class(cls) -> None:
        await ormService.startup(cls._get_test_db_path())

    @classmethod
    async def async_teardown_class(cls) -> None:
        await ormService.shutdown()

    async def _reset(self) -> None:
        await GtToolInvocation.delete().aio_execute()
        from model.dbModel.gtAgentRunLease import GtAgentRunLease

        await GtAgentRunLease.delete().aio_execute()

    async def test_takeover_rejects_old_run_tools(self) -> None:
        """租约被另一 Run 接管后，旧 Run 的同参数工具调用必须被拒且不执行。"""
        await self._reset()
        first = await gtAgentRunLeaseManager.acquire(9, "job-9-a1", "owner-old")
        assert first is not None
        context = piToolBridgeService.register_run(
            "job-9-a1", agent_id=9, team_id=1, lease_epoch=first, room_id=None, job_id=9,
        )
        # 模拟租约过期后被另一执行者接管：Ownership 已转移到 job-9-a2。
        await gtAgentRunLeaseManager.release(9, "job-9-a1")
        second = await gtAgentRunLeaseManager.acquire(9, "job-9-a2", "owner-new")
        assert second is not None and second > first

        executed: list[str] = []

        from service import funcToolService

        original = funcToolService.run_tool_call
        started = False

        async def fake_run_tool_call(function_args, tool_context=None):
            """只要被执行就记录，用于证明拒绝发生在副作用之前。"""
            executed.append("called")
            return {"success": True, "message": "ok"}

        funcToolService.run_tool_call = fake_run_tool_call  # type: ignore[assignment]
        try:
            started = True
            outcome = await piToolBridgeService.execute_tool(
                run_id="job-9-a1",
                lease_epoch=context.lease_epoch,
                tool_call_id="call-own",
                tool_name="send_chat_msg",
                args={"room_name": "general", "msg": "hi"},
            )
        finally:
            if started:
                funcToolService.run_tool_call = original  # type: ignore[assignment]
            await piToolBridgeService.finalize_run("job-9-a1")

        assert outcome.status == "rejected"
        assert "失去租约" in outcome.message
        assert executed == [], "被接管的运行不得再执行业务工具"
