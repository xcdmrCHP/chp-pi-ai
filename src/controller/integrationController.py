"""本地集成批次接口（批次 3-C 第 1 步）。

集成会改动仓库分支，接口层只做参数解析与错误透传；是否允许由
`setting.integration.enabled` 决定（默认关闭）。远程 push 不在这里，也没有对应端点。
"""
from __future__ import annotations

from pydantic import BaseModel

from controller.baseController import BaseHandler
from service import integrationService


class IntegrationCreateRequest(BaseModel):
    """创建集成：给一个任务即单任务集成，给多个即批次。"""

    project_id: int
    task_ids: list[int]
    note: str = ""
    created_by: str = ""


class IntegrationRollbackRequest(BaseModel):
    """回滚：只把集成分支退回集成前 baseline，订单分支与用户分支不动。"""

    note: str = ""
    rolled_back_by: str = ""


class IntegrationCreateHandler(BaseHandler):
    """POST /integration/batches/create.json - 执行一次集成（单任务或批次）"""

    async def post(self) -> None:
        request = self.parse_request(IntegrationCreateRequest)
        detail = await integrationService.create_batch(
            project_id=request.project_id,
            task_ids=request.task_ids,
            note=request.note,
            created_by=request.created_by,
        )
        self.return_success(**detail)


class IntegrationBatchDetailHandler(BaseHandler):
    """GET /integration/batches/<id>.json - 批次详情（含条目）"""

    async def get(self, batch_id_str: str) -> None:
        self.return_success(**await integrationService.get_batch_detail(int(batch_id_str)))


class IntegrationBatchListHandler(BaseHandler):
    """GET /projects/<id>/integration/batches.json - 项目最近的集成批次"""

    async def get(self, project_id_str: str) -> None:
        batches = await integrationService.list_batches(int(project_id_str))
        self.return_success(batches=batches)


class IntegrationRollbackHandler(BaseHandler):
    """POST /integration/batches/<id>/rollback.json - 回滚该批次"""

    async def post(self, batch_id_str: str) -> None:
        request = self.parse_request(IntegrationRollbackRequest)
        detail = await integrationService.rollback_batch(
            int(batch_id_str), note=request.note, rolled_back_by=request.rolled_back_by,
        )
        self.return_success(**detail)
