"""Pi 会话作用域的服务层：把运行时的会话选择同步进数据库账本。

**当前阶段是双写**（迁移 0023 建表之后的接线第一步）：

- 运行时（Node）仍是"做决定"的一方 —— 它按 `(agent_id, scope_key)` 复用或新建会话；
- Python 在拿到结果后写 `pi_sessions`，使会话映射在进程重启、索引文件丢失之后
  仍有据可查；
- 写库失败**只告警不阻断**。此时会话本身是可用的，把它变成硬失败会让一次数据库
  抖动升级成"Agent 不能工作"，代价不对称。等账本成为唯一真源时这里要改成失败闭合。

为什么值得单独一层而不是塞进 driver：作用域解析（`session_mode`/`scope_key` →
`scope_type`/`scope_id`）与"ref 变了算换代"这两条规则，后续房间级隔离和换代逻辑
都要复用，散在 driver 里必然出现两份不一致的判定。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from constants import PiSessionScopeType
from dal.db import gtPiSessionManager
from model.dbModel.gtPiSession import GtPiSession

if TYPE_CHECKING:
    from service.agentService.driver.piRuntimeClient import PiRuntimeClient

logger = logging.getLogger(__name__)

#: 作用域键前缀 → 作用域类型。
#:
#: 用前缀而不是另开参数：运行时协议与数据库都要表达"这是哪个作用域"，
#: 一个字符串就能同时满足，多一个字段就多一处不一致的可能。
_SCOPE_PREFIXES: tuple[tuple[str, PiSessionScopeType], ...] = (
    ("task:", PiSessionScopeType.TASK),
    ("room:", PiSessionScopeType.ROOM),
)


def parse_scope(session_mode: str, scope_key: str) -> tuple[PiSessionScopeType, str]:
    """把运行时的 `(session_mode, scope_key)` 解析成数据库作用域。

    - `task:<id>` → TASK，scope_id = `<id>`
    - `room:<uuid>` → ROOM，scope_id = `<uuid>`
    - 其余（含 `project` + 空串）→ AGENT，scope_id 用**空串**

    Agent 级统一落到空串而不是 `None`：`pi_sessions.scope_id` 是 NOT NULL，
    并且 SQLite 的唯一索引不比较 NULL —— 用 NULL 表示"无作用域"会让
    "同一作用域只一条 ACTIVE"的约束直接失效。
    """
    for prefix, scope_type in _SCOPE_PREFIXES:
        if scope_key.startswith(prefix):
            return scope_type, scope_key[len(prefix):]
    if session_mode == "task" and scope_key:
        # 兜底：未知前缀的任务作用域，保留原串以便事后定位是谁写错了 key，
        # 而不是悄悄归到 Agent 级（那会把任务上下文漏进房间对话）。
        return PiSessionScopeType.TASK, scope_key
    return PiSessionScopeType.AGENT, ""


async def ensure_session(
    client: "PiRuntimeClient",
    *,
    agent_id: int,
    team_id: int,
    cwd: str,
    session_mode: str = "project",
    scope_key: str = "",
    config_version: str = "",
) -> str:
    """取得会话引用，并把该作用域的当前会话同步进账本。

    返回运行时要用的 `session_ref`。数据库侧的一致性在这里顺带维护。
    """
    record = await client.ensure_session_record(
        agent_id=agent_id,
        project_id=team_id,
        cwd=cwd,
        session_mode=session_mode,
        scope_key=scope_key,
    )
    session_ref = str(record["session_ref"])
    scope_type, scope_id = parse_scope(session_mode, scope_key)
    await _record(
        session_ref=session_ref,
        team_id=team_id,
        agent_id=agent_id,
        scope_type=scope_type,
        scope_id=scope_id,
        session_file=str(record.get("session_file") or ""),
        cwd=str(record.get("cwd") or cwd),
        config_version=config_version,
    )
    return session_ref


async def _record(
    *,
    session_ref: str,
    team_id: int,
    agent_id: int,
    scope_type: PiSessionScopeType,
    scope_id: str,
    session_file: str,
    cwd: str,
    config_version: str,
) -> None:
    """写账本；失败只告警。

    换代（同一作用域换了 ref）单独记一条 WARNING：这是"会话身份发生变化"的事实，
    后续若发现 Agent 记忆断裂，这条日志是第一个该看的地方。
    """
    try:
        record, switched = await gtPiSessionManager.record_active(
            session_ref=session_ref,
            team_id=team_id,
            agent_id=agent_id,
            scope_type=scope_type,
            scope_id=scope_id,
            session_file=session_file,
            cwd=cwd,
            config_version=config_version,
        )
    except Exception:
        logger.exception(
            "[PI] 会话映射写库失败（不影响本次运行）: agent_id=%s scope=%s/%r session_ref=%s",
            agent_id, scope_type.name, scope_id, session_ref,
        )
        return

    # 只有"曾经有过 ACTIVE、现在换成了另一个 ref"才算换代。首次创建也会返回
    # switched=True，但把它记成换代会让日志里全是正常的初始化，真换代反而被淹没。
    if switched and record.parent_session_id is not None:
        logger.warning(
            "[PI] 会话换代: agent_id=%s scope=%s/%r new_ref=%s generation=%s parent=%s",
            agent_id, scope_type.name, scope_id, session_ref,
            record.generation, record.parent_session_id,
        )


async def get_active(session_ref_or_scope: str | None = None) -> GtPiSession | None:
    """按 `session_ref` 查当前记录；供诊断与后续运行记录关联使用。"""
    if not session_ref_or_scope:
        return None
    return await gtPiSessionManager.get_by_ref(session_ref_or_scope)


async def describe_active(
    team_id: int,
    agent_id: int,
    scope_type: PiSessionScopeType,
    scope_id: str,
) -> dict[str, Any] | None:
    """读取某作用域当前会话的摘要；不返回宿主文件路径之外的敏感字段。"""
    record = await gtPiSessionManager.get_active(team_id, agent_id, scope_type, scope_id)
    if record is None:
        return None
    return {
        "session_ref": record.session_ref,
        "scope_type": record.scope_type.name,
        "scope_id": record.scope_id,
        "generation": record.generation,
        "session_file": record.session_file,
        "cwd": record.cwd,
        "last_used_at": record.last_used_at,
    }
