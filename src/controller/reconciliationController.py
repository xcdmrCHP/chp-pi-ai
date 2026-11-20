"""待核查运行的人工解除 HTTP 入口。"""

from pydantic import BaseModel

from constants import ERROR_RECONCILIATION_NOT_RESOLVABLE, ReconciliationResolution
from controller.baseController import BaseHandler
from exception import TogoException
from service import taskRunService


class ReconciliationResolutionRequest(BaseModel):
    """人工解除请求：处置方式、核查备注与操作者标识。"""

    resolution: str
    note: str
    resolved_by: str = ""


class ReconciliationResolutionHandler(BaseHandler):
    """POST /schedule_jobs/<job_id>/reconciliation.json：人工解除待核查闸门。"""

    async def post(self, job_id_str: str) -> None:
        """执行人工核查结果落库，并按处置方式推进 job。"""
        request = self.parse_request(ReconciliationResolutionRequest)
        resolution = ReconciliationResolution.value_of(request.resolution)
        if resolution is None:
            raise TogoException(
                f"无效的待核查解除方式: {request.resolution}",
                ERROR_RECONCILIATION_NOT_RESOLVABLE,
            )

        run_id = await taskRunService.resolve_reconciliation(
            int(job_id_str),
            resolution=resolution,
            note=request.note,
            resolved_by=request.resolved_by,
        )
        self.return_success(run_id=run_id, resolution=resolution.name)
