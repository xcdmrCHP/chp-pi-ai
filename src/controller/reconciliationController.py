"""待核查运行的人工解除 HTTP 入口。"""

from pydantic import BaseModel

from constants import ERROR_RECONCILIATION_NOT_RESOLVABLE, ReconciliationResolution
from controller.baseController import BaseHandler
from exception import TogoException
from service import taskRunService


class ReconciliationResolutionRequest(BaseModel):
    """人工解除请求：处置方式、核查备注、操作者标识，以及可选的账本一致性预条件。

    expected_* 字段是前端展示的快照与账本之间的一致性校验：不传则保持旧行为，
    传入后若账本上实际运行已不是这一轮，则拒绝解除，防止误把新的一轮
    运行当成旧的那轮处置。
    """

    resolution: str
    note: str
    resolved_by: str = ""
    # 前端查看详情到提交解除之间可能隔了很久，这段时间 job 可能已被推进到下一轮。
    expected_run_id: str | None = None
    expected_job_attempt_no: int | None = None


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
            expected_run_id=request.expected_run_id,
            expected_job_attempt_no=request.expected_job_attempt_no,
        )
        self.return_success(run_id=run_id, resolution=resolution.name)
