"""任务（协作任务）只读接口。

面向 Web 前端：任务详情 + 事件时间线。

**与工具层的区别**：`content` 一律**不截断**（`truncate_content=False`）。
100 字符截断是面向 Agent 的摘要口径（Agent 可用 `get_task_event` 取全文），
而 UI 时间线需要完整原文，且必须与 `TASK_EVENT_APPENDED` 推送内容保持一致。
"""
from pydantic import BaseModel

from controller.baseController import BaseHandler
from dal.db import gtAgentTaskManager
from service import taskService, worktreeService
from util import assertUtil


class TaskDetailHandler(BaseHandler):
    """GET /tasks/<task_id>.json - 任务详情（含依赖摘要与时间线首屏）"""

    async def get(self, task_id_str: str) -> None:
        task_id = int(task_id_str)
        task = await gtAgentTaskManager.get_task(task_id)
        assertUtil.assertNotNull(
            task,
            error_message=f"Task ID '{task_id}' not found",
            error_code="task_not_found",
        )

        self.return_json(
            await taskService.get_task(
                team_id=task.team_id,
                task_id=task_id,
                truncate_content=False,
            )
        )


class TaskEventsHandler(BaseHandler):
    """GET /tasks/<task_id>/events.json - 任务事件时间线（游标分页，最新在前）"""

    async def get(self, task_id_str: str) -> None:
        task_id = int(task_id_str)
        task = await gtAgentTaskManager.get_task(task_id)
        assertUtil.assertNotNull(
            task,
            error_message=f"Task ID '{task_id}' not found",
            error_code="task_not_found",
        )

        limit = max(1, min(int(self.get_query_argument("limit", "20")), 200))
        before_id_raw = self.get_query_argument("before_id", None)
        before_id = int(before_id_raw) if before_id_raw not in (None, "") else None

        self.return_json(
            await taskService.list_task_events(
                team_id=task.team_id,
                task_id=task_id,
                limit=limit,
                before_id=before_id,
                truncate_content=False,
            )
        )


class TaskWorktreeHandler(BaseHandler):
    """GET/DELETE /tasks/<task_id>/worktree.json - 查看或清理任务的 worktree。

    DELETE 只允许任务已结束（DONE/CANCELLED）：运行中清理会让正在跑的进程失去工作目录。
    日常不自动清理，worktree 是审查与集成的证据，需显式操作。
    """

    async def get(self, task_id_str: str) -> None:
        task = await gtAgentTaskManager.get_task(int(task_id_str))
        assertUtil.assertNotNull(
            task, error_message=f"Task ID '{task_id_str}' not found", error_code="task_not_found",
        )
        self.return_success(worktrees=await worktreeService.list_for_task(task.id))

    async def delete(self, task_id_str: str) -> None:
        task = await gtAgentTaskManager.get_task(int(task_id_str))
        assertUtil.assertNotNull(
            task, error_message=f"Task ID '{task_id_str}' not found", error_code="task_not_found",
        )
        removed = await worktreeService.remove_for_task(task)
        self.return_success(removed=removed)


class TaskDiffHandler(BaseHandler):
    """GET /tasks/<task_id>/diff.json - 任务分支相对集成基线的 diff（审查用）。"""

    async def get(self, task_id_str: str) -> None:
        task = await gtAgentTaskManager.get_task(int(task_id_str))
        assertUtil.assertNotNull(
            task, error_message=f"Task ID '{task_id_str}' not found", error_code="task_not_found",
        )
        self.return_success(diff=await worktreeService.task_diff(task))


class TaskReviewRequest(BaseModel):
    """审查结论：approve=True 通过（→DONE），False 打回（→IN_PROGRESS）。"""

    approve: bool
    note: str = ""


class TaskReviewHandler(BaseHandler):
    """POST /tasks/<task_id>/review.json - 人类操作者审批 REVIEWING 任务。"""

    async def post(self, task_id_str: str) -> None:
        task_id = int(task_id_str)
        task = await gtAgentTaskManager.get_task(task_id)
        assertUtil.assertNotNull(
            task, error_message=f"Task ID '{task_id}' not found", error_code="task_not_found",
        )
        request = self.parse_request(TaskReviewRequest)
        result = await taskService.operator_review(
            task.team_id, task_id, approve=request.approve, note=request.note,
        )
        self.return_json(result)
