import logging
import os

from controller.baseController import BaseHandler
from constants import ScheduleState
from service import ormService, piRuntimeService, schedulerService, updateService
from util import configUtil
from version import __version__

logger = logging.getLogger(__name__)


class SystemStatusHandler(BaseHandler):
    """GET /system/status.json — 返回系统运行状态（含初始化状态）。"""

    async def get(self):
        # 两条通路都算"已初始化"：配了项目 LLM，或 Pi Runtime 在跑且成员全是 Pi 驱动。
        # 只报 configUtil.is_initialized() 会让只用 Pi 的部署在界面上显示"未配置大模型服务"，
        # 与实际能正常调度矛盾。
        llm_ready = configUtil.is_initialized()
        pi_ready = await schedulerService.pi_only_scheduling_ready()
        initialized = llm_ready or pi_ready
        schedule_state = schedulerService.get_schedule_state()
        not_running_reason = schedulerService.get_schedule_not_running_reason()
        setting = configUtil.get_app_config().setting
        demo_mode = setting.demo_mode

        response = {
            "initialized": initialized,
            "auth_enabled": setting.auth.enabled,
            "schedule_state": schedule_state,
            "not_running_reason": not_running_reason,
            "language": configUtil.get_language(),
            "demo_mode": demo_mode.enabled,
            "freeze_data": demo_mode.read_only,
            "read_only": demo_mode.read_only,
            "hide_sensitive_info": demo_mode.hide_sensitive,
            "development_mode": setting.development_mode,
            "version": __version__,
            "auto_check_update": setting.auto_check_update,
        }
        if llm_ready:
            response["default_llm_server"] = setting.default_models.primary
        elif pi_ready:
            # 不谎报模型：Pi 的模型由运行时决定，前端据此显示"Pi Runtime"。
            response["inference_source"] = "pi_runtime"
            response["pi_runtime_ready"] = piRuntimeService.is_running()
        else:
            response["message"] = "当前未配置大模型服务，Pi Runtime 也不可用"

        self.return_json(response)


class SystemScheduleResumeHandler(BaseHandler):
    """POST /system/schedule/resume.json — 尝试恢复调度。"""

    async def post(self):
        await schedulerService.start_schedule()
        schedule_state = schedulerService.get_schedule_state()
        not_running_reason = schedulerService.get_schedule_not_running_reason()
        if schedule_state != ScheduleState.RUNNING:
            self.return_with_error(
                error_code="schedule_not_running",
                error_desc=not_running_reason or "调度未恢复",
            )
        self.return_success(
            schedule_state=schedule_state,
            not_running_reason=not_running_reason,
        )


class SystemDatabaseBackupHandler(BaseHandler):
    """POST /system/database/backup.json — 备份当前数据库文件。"""

    async def post(self):
        backup_path = ormService.backup_database()
        self.return_success(
            backup_path=backup_path,
            backup_file_name=os.path.basename(backup_path),
        )


class CheckUpdateHandler(BaseHandler):
    """GET /system/check_update.json — 检查 GitHub 最新版本。"""

    async def get(self):
        force = self.get_argument("force", "false").lower() == "true"
        result = await updateService.check_for_update(force=force)
        self.return_json(result)


class UpdateConfigHandler(BaseHandler):
    """POST /system/update_config.json — 修改自动检查更新等设置。"""

    async def post(self):
        import json
        body = json.loads(self.request.body)
        auto_check = body.get("auto_check_update")
        if auto_check is not None:
            configUtil.update_setting(lambda s: setattr(s, "auto_check_update", bool(auto_check)))
        setting = configUtil.get_app_config().setting
        self.return_success(auto_check_update=setting.auto_check_update)
