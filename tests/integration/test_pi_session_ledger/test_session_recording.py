"""会话作用域映射（`pi_sessions`）的写入行为。

这是账本接线的第一步：运行时仍决定用哪个会话，Python 把结果同步进数据库。
本文件钉住四件事：

1. 同一作用域重复登记同一个 ref → 只刷新 `last_used_at`，不产生新代次；
2. 同一作用域换了 ref → **归档旧行并新增一代**，而不是覆盖（覆盖会让"记忆何时断裂"
   无从追溯，而那正是排查 Agent 失忆的第一现场）；
3. 作用域解析：任务前缀进 TASK，其余进 AGENT，且 Agent 级用空串而不是 NULL
   （SQLite 唯一索引不比较 NULL，用 NULL 会让约束失效）；
4. 写库失败不影响取会话：这一步是双写，账本不可用时仍应能跑。
"""

from __future__ import annotations

import os
import sys

import pytest

import service.ormService as ormService
from constants import PiSessionScopeType, PiSessionStatus
from dal.db import gtPiSessionManager
from model.dbModel.gtPiSession import GtPiSession
from service import piSessionService
from tests.base import ServiceTestCase

if os.name == "posix" and sys.platform == "darwin":
    os.environ.setdefault("OBJC_DISABLE_INITIALIZE_FORK_SAFETY", "YES")


class _FakeClient:
    """只回答会话申请，不发真实请求。"""

    def __init__(self, refs: list[str]) -> None:
        self._refs = list(refs)
        self.calls: list[dict[str, object]] = []

    async def ensure_session_record(self, **kwargs: object) -> dict[str, object]:
        self.calls.append(kwargs)
        # 依次弹出预设的 ref，模拟"同一作用域先后拿到不同会话"的换代场景。
        ref = self._refs[min(len(self.calls) - 1, len(self._refs) - 1)]
        return {"session_ref": ref, "session_file": f"/data/{ref}.jsonl", "cwd": str(kwargs.get("cwd") or "")}


class TestPiSessionRecording(ServiceTestCase):
    """验证会话映射的落库规则。"""

    @classmethod
    async def async_setup_class(cls):
        db_path = cls._get_test_db_path()
        await ormService.startup(db_path)

    @classmethod
    async def async_teardown_class(cls):
        await ormService.shutdown()

    async def _reset(self) -> None:
        await GtPiSession.delete().aio_execute()

    async def _active(self, agent_id: int = 7, scope_id: str = "") -> GtPiSession | None:
        return await gtPiSessionManager.get_active(1, agent_id, PiSessionScopeType.AGENT, scope_id)

    async def test_repeated_use_updates_timestamp_without_new_generation(self):
        """同一 ref 重复登记只刷新时间，不换代。"""
        await self._reset()

        first, switched_first = await gtPiSessionManager.record_active(
            session_ref="pisess-a", team_id=1, agent_id=7,
            scope_type=PiSessionScopeType.AGENT, scope_id="", session_file="/a.jsonl",
        )
        again, switched_again = await gtPiSessionManager.record_active(
            session_ref="pisess-a", team_id=1, agent_id=7,
            scope_type=PiSessionScopeType.AGENT, scope_id="", session_file="/a.jsonl",
        )

        assert switched_first is True
        assert switched_again is False
        assert again.id == first.id
        assert again.generation == 0

    async def test_new_ref_archives_previous_and_starts_next_generation(self):
        """ref 变了就是换代：旧行变 ARCHIVED，新行代次 +1 且记录血缘。"""
        await self._reset()

        old, _ = await gtPiSessionManager.record_active(
            session_ref="pisess-a", team_id=1, agent_id=7,
            scope_type=PiSessionScopeType.AGENT, scope_id="", session_file="/a.jsonl",
        )
        new, switched = await gtPiSessionManager.record_active(
            session_ref="pisess-b", team_id=1, agent_id=7,
            scope_type=PiSessionScopeType.AGENT, scope_id="", session_file="/b.jsonl",
        )

        assert switched is True
        assert new.generation == 1
        assert new.parent_session_id == old.id

        archived = await GtPiSession.aio_get_or_none(GtPiSession.id == old.id)
        assert archived is not None
        assert archived.status == PiSessionStatus.ARCHIVED

        # 同一作用域仍然只有一条 ACTIVE —— 这正是部分唯一索引在守的东西。
        active = await self._active()
        assert active is not None and active.session_ref == "pisess-b"

    async def test_different_scopes_keep_independent_sessions(self):
        """任务作用域与 Agent 作用域互不影响，即便属于同一个 Agent。"""
        await self._reset()

        await gtPiSessionManager.record_active(
            session_ref="pisess-agent", team_id=1, agent_id=7,
            scope_type=PiSessionScopeType.AGENT, scope_id="",
        )
        await gtPiSessionManager.record_active(
            session_ref="pisess-task", team_id=1, agent_id=7,
            scope_type=PiSessionScopeType.TASK, scope_id="99",
        )

        agent_row = await gtPiSessionManager.get_active(1, 7, PiSessionScopeType.AGENT, "")
        task_row = await gtPiSessionManager.get_active(1, 7, PiSessionScopeType.TASK, "99")
        assert agent_row is not None and agent_row.session_ref == "pisess-agent"
        assert task_row is not None and task_row.session_ref == "pisess-task"
        assert agent_row.id != task_row.id

    async def test_service_records_agent_scope_with_empty_id(self):
        """服务层把 `project` + 空 scope 落到 AGENT 且 scope_id 为空串。"""
        await self._reset()
        client = _FakeClient(["pisess-a"])

        ref = await piSessionService.ensure_session(
            client, agent_id=7, team_id=1, cwd="/w",  # type: ignore[arg-type]
        )

        assert ref == "pisess-a"
        row = await gtPiSessionManager.get_active(1, 7, PiSessionScopeType.AGENT, "")
        assert row is not None
        assert row.scope_id == "", "Agent 级必须用空串，NULL 会让唯一索引失效"
        assert row.session_file == "/data/pisess-a.jsonl"
        assert row.cwd == "/w"

    async def test_service_routes_task_scope_to_task_type(self):
        """`task:<id>` 落到 TASK，scope_id 只保留 id。"""
        await self._reset()
        client = _FakeClient(["pisess-task"])

        await piSessionService.ensure_session(
            client, agent_id=7, team_id=1, cwd="/w",
            session_mode="task", scope_key="task:99",  # type: ignore[arg-type]
        )

        row = await gtPiSessionManager.get_active(1, 7, PiSessionScopeType.TASK, "99")
        assert row is not None and row.session_ref == "pisess-task"

    async def test_ledger_failure_does_not_block_the_run(self, monkeypatch: pytest.MonkeyPatch):
        """账本写失败只告警：双写阶段里它不该把一次可用运行变成失败。"""
        await self._reset()

        async def boom(**kwargs: object) -> None:
            raise RuntimeError("ledger down")

        monkeypatch.setattr(gtPiSessionManager, "record_active", boom)
        client = _FakeClient(["pisess-a"])

        ref = await piSessionService.ensure_session(
            client, agent_id=7, team_id=1, cwd="/w",  # type: ignore[arg-type]
        )

        assert ref == "pisess-a"
        assert await self._active() is None


@pytest.mark.parametrize(
    ("session_mode", "scope_key", "expected_type", "expected_id"),
    [
        ("project", "", PiSessionScopeType.AGENT, ""),
        ("task", "task:99", PiSessionScopeType.TASK, "99"),
        # 第二阶段才启用房间级隔离，但解析规则先固定，避免届时改两处。
        ("project", "room:abc-uuid", PiSessionScopeType.ROOM, "abc-uuid"),
        # 未知前缀的任务作用域保留原串，便于定位是谁写错了 key；
        # 悄悄归到 Agent 级会把任务上下文漏进房间对话。
        ("task", "legacy-key", PiSessionScopeType.TASK, "legacy-key"),
    ],
)
def test_parse_scope(session_mode: str, scope_key: str, expected_type: PiSessionScopeType, expected_id: str):
    """作用域解析规则（纯函数，无需数据库）。"""
    assert piSessionService.parse_scope(session_mode, scope_key) == (expected_type, expected_id)
