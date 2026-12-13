import datetime
import os

import tornado.web

import appPaths
from controller import roleTemplateController, agentController, roomController, wsController, teamController, deptController, configController, activityController, settingController, systemController, initController, superviseController, thirdPartyController, taskController, piInternalToolsController, reconciliationController, runDiagnosticsController, taskEffectController, projectController, integrationController, documentController

_FRONTEND_DIST = os.path.join(appPaths.ASSETS_DIR, "frontend")


class _SPAHandler(tornado.web.StaticFileHandler):
    """Vue SPA fallback：文件不存在时回退到 index.html。"""

    @staticmethod
    def _is_shell_path(path: str) -> bool:
        return path in ("", "/", "index.html")

    async def get(self, path: str, include_body: bool = True) -> None:
        try:
            await super().get(path, include_body)
        except tornado.web.HTTPError as e:
            if e.status_code == 404:
                await super().get("index.html", include_body)
            else:
                raise

    def get_cache_time(self, path: str, modified: datetime.datetime | None, mime_type: str) -> int:
        # SPA 壳文件不缓存，保证每次都拿到最新页面（避免浏览器继续引用旧 bundle）
        if self._is_shell_path(path):
            return 0
        return super().get_cache_time(path, modified, mime_type)

    def set_extra_headers(self, path: str) -> None:
        if self._is_shell_path(path):
            # 对 SPA 壳文件使用强 no-store，避免浏览器继续复用旧页面。
            self.set_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
            self.set_header("Pragma", "no-cache")
            self.set_header("Expires", "0")
            self.clear_header("Etag")
            self.clear_header("Last-Modified")


tornado_settings = {
    'debug': False,
    'compress_response': True,
    # WebSocket 心跳配置（Tornado 内置）
    'websocket_ping_interval': 30,   # 每 30 秒发送一次 ping
    'websocket_ping_timeout': 30,     # 30 秒未收到 pong 则关闭连接（不能超过 ping_interval）
}

application = tornado.web.Application([
    # Global config
    (r"/config/frontend.json",                       configController.ConfigHandler),
    (r"/config/directories.json",                    configController.DirectoriesHandler),

    # LLM Config (V24)
    (r"/config/llm.json",                            settingController.LlmConfigHandler),
    (r"/config/provider_types.json",                 settingController.ProviderTypesHandler),
    (r"/config/llm_test.json",                       settingController.LlmTestHandler),
    (r"/config/language.json",                       settingController.LanguageHandler),
    (r"/config/skills/list.json",                   settingController.SkillListHandler),
    (r"/config/tools/list.json",                    settingController.ToolListHandler),
    (r"/config/third_party_services.json",           thirdPartyController.ThirdPartyServicesConfigHandler),
    (r"/config/third_party_services/deepseek/test.json", thirdPartyController.DeepSeekSearchTestHandler),
    (r"/config/third_party_services/xiaomi_mimo/test.json", thirdPartyController.XiaomiMiMoSearchTestHandler),

    # System Status & Quick Init (V13)
    (r"/system/status.json",                         systemController.SystemStatusHandler),
    (r"/system/check_update.json",                   systemController.CheckUpdateHandler),
    (r"/system/update_config.json",                  systemController.UpdateConfigHandler),
    (r"/system/schedule/resume.json",                systemController.SystemScheduleResumeHandler),
    (r"/system/database/backup.json",                systemController.SystemDatabaseBackupHandler),
    (r"/config/quick_init.json",                     initController.QuickInitHandler),

    # Role templates
    (r"/role_templates/list.json",                   roleTemplateController.RoleTemplateListHandler),
    (r"/role_templates/create.json",                 roleTemplateController.RoleTemplateCreateHandler),
    (r"/role_templates/([^/]+).json",               roleTemplateController.RoleTemplateDetailHandler),
    (r"/role_templates/([^/]+)/modify.json",         roleTemplateController.RoleTemplateModifyHandler),
    (r"/role_templates/([^/]+)/delete.json",         roleTemplateController.RoleTemplateDeleteHandler),

    # Agents (运行时成员)
    (r"/agents/list.json",                          agentController.AgentListHandler),
    (r"/agents/(\d+).json",                         agentController.AgentDetailByIdHandler),
    (r"/agents/(\d+)/tasks.json",                   agentController.AgentTasksHandler),
    (r"/agents/(\d+)/containers.json",              agentController.AgentContainersHandler),
    (r"/agents/(\d+)/memories.json",                agentController.AgentMemoriesHandler),
    (r"/agents/(\d+)/error_message.json",           agentController.AgentErrorMessageHandler),
    (r"/tasks/(\d+).json",                          taskController.TaskDetailHandler),
    (r"/tasks/(\d+)/events.json",                   taskController.TaskEventsHandler),
    (r"/tasks/(\d+)/effects.json",                  taskEffectController.TaskEffectsHandler),
    (r"/task_effects/(\d+)/resolution.json",        taskEffectController.EffectResolutionHandler),
    (r"/schedule_jobs/(\d+)/reconciliation.json",   reconciliationController.ReconciliationResolutionHandler),
    # 项目与仓库：仓库详情路由必须写在项目详情之前，否则 /projects/1/repositories/2.json 会被
    # 项目详情正则吞掉（先匹配到的先注册）。任务绑定挂在 task 资源下，用 PUT 表达覆盖语义。
    (r"/projects/list.json",                        projectController.ProjectListHandler),
    (r"/projects/create.json",                      projectController.ProjectCreateHandler),
    (r"/projects/(\d+)/repositories/list.json",      projectController.RepositoryListHandler),
    (r"/projects/(\d+)/repositories/create.json",    projectController.RepositoryCreateHandler),
    (r"/projects/(\d+)/repositories/(\d+).json",     projectController.RepositoryDetailHandler),
    (r"/projects/(\d+).json",                       projectController.ProjectDetailHandler),
    (r"/tasks/(\d+)/binding.json",                   projectController.TaskBindingHandler),
    (r"/tasks/(\d+)/worktree.json",                  taskController.TaskWorktreeHandler),
    (r"/tasks/(\d+)/diff.json",                      taskController.TaskDiffHandler),
    # 人类操作者审批：只允许 REVIEWING 的通过/打回，避免借 Web 操作者身份改任意状态。
    (r"/tasks/(\d+)/review.json",                    taskController.TaskReviewHandler),
    # 集成批次：创建/详情/回滚挂在 integration 前缀，列表挂在项目下便于按项目翻页。
    (r"/integration/batches/create.json",             integrationController.IntegrationCreateHandler),
    (r"/integration/batches/(\d+).json",              integrationController.IntegrationBatchDetailHandler),
    (r"/integration/batches/(\d+)/rollback.json",     integrationController.IntegrationRollbackHandler),
    (r"/projects/(\d+)/integration/batches.json",     integrationController.IntegrationBatchListHandler),
    # 项目文档知识：版本只增不改，读取可指定 version 查历史快照。
    (r"/projects/(\d+)/documents.json",               documentController.DocumentListHandler),
    (r"/projects/(\d+)/documents/create.json",        documentController.DocumentCreateHandler),
    (r"/documents/(\d+).json",                        documentController.DocumentDetailHandler),
    (r"/documents/(\d+)/versions/create.json",        documentController.DocumentVersionCreateHandler),
    (r"/runs/list.json",                            runDiagnosticsController.RunListHandler),
    (r"/runs/([^/]+)/events.json",                  runDiagnosticsController.RunEventsHandler),
    (r"/runs/([^/]+).json",                         runDiagnosticsController.RunDetailHandler),
    (r"/agents/(\d+)/resume.json",                  agentController.AgentResumeHandler),
    (r"/agents/(\d+)/stop.json",                    agentController.AgentStopHandler),
    (r"/agents/(\d+)/compact.json",                 agentController.AgentCompactHandler),
    (r"/agents/(\d+)/clear_data.json",              agentController.AgentClearDataHandler),
    (r"/agents/(\d+)/modify_properties.json",       agentController.AgentModifyPropertiesHandler),
    (r"/agents/(\d+)/control_room.json",            agentController.AgentControlRoomHandler),
    (r"/agents/(\d+)/supervise.json",               superviseController.AgentSuperviseHandler),
    (r"/teams/(\d+)/agents/save.json",              agentController.TeamAgentsSaveHandler),
    (r"/teams/(\d+)/agents/([^/]+).json",           agentController.AgentDetailHandler),

    # Room (运行时)
    (r"/rooms/list.json",                           roomController.RoomListHandler),
    (r"/rooms/last_messages.json",                  roomController.RoomLastMessagesHandler),
    (r"/rooms/(\d+)/messages/list.json",            roomController.RoomMessagesHandler),
    (r"/rooms/(\d+)/messages/send.json",            roomController.RoomMessagesHandler),
    (r"/rooms/(\d+)/messages/(\d+)/escalate_to_immediate.json", roomController.EscalateMessageToImmediateHandler),

    # WebSocket
    (r"/ws/events.json",                            wsController.EventsWsHandler),

    # Pi Runtime 内部工具回调：只服务本机 Node 进程，token + 回环双重校验，浏览器不可用
    (r"/internal/v1/tools/execute",                 piInternalToolsController.PiInternalToolsHandler),
    (r"/internal/v1/tools/schema",                  piInternalToolsController.PiInternalToolSchemaHandler),

    # Team (配置管理)
    (r"/teams/list.json",                           teamController.TeamListHandler),
    (r"/teams/create.json",                         teamController.TeamCreateHandler),
    (r"/teams/(\d+).json",                          teamController.TeamDetailHandler),
    (r"/teams/(\d+)/tasks.json",                    agentController.TeamTasksHandler),
    (r"/teams/(\d+)/export_preset.json",            teamController.TeamPresetExportHandler),
    (r"/teams/(\d+)/modify.json",                   teamController.TeamModifyHandler),
    (r"/teams/(\d+)/delete.json",                   teamController.TeamDeleteHandler),
    (r"/teams/(\d+)/set_enabled.json",              teamController.TeamSetEnabledHandler),
    (r"/teams/(\d+)/clear_data.json",               teamController.TeamClearDataHandler),

    # Team Rooms (配置管理)
    (r"/teams/(\d+)/rooms/list.json",               roomController.TeamRoomsHandler),
    (r"/teams/(\d+)/rooms/create.json",             roomController.TeamRoomCreateHandler),
    (r"/teams/(\d+)/rooms/(\d+).json",              roomController.TeamRoomDetailHandler),
    (r"/teams/(\d+)/rooms/(\d+)/modify.json",       roomController.TeamRoomModifyHandler),
    (r"/teams/(\d+)/rooms/(\d+)/delete.json",       roomController.TeamRoomDeleteHandler),
    (r"/teams/(\d+)/rooms/(\d+)/agents/list.json",  roomController.TeamRoomAgentsHandler),
    (r"/teams/(\d+)/rooms/(\d+)/agents/modify.json",roomController.TeamRoomAgentsModifyHandler),

    # Dept Tree (V10)
    (r"/teams/(\d+)/dept_tree.json",                deptController.DeptTreeDetailHandler),
    (r"/teams/(\d+)/dept_tree/update.json",         deptController.DeptTreeUpdateHandler),

    # Activities (V11)
    (r"/activities.json",                            activityController.ActivitiesHandler),
    (r"/agents/(\d+)/activities.json",               activityController.AgentActivitiesHandler),
    (r"/teams/(\d+)/activities.json",                activityController.TeamActivitiesHandler),

    # 前端静态文件（必须放最后，SPA fallback）
    (r"/(.*)", _SPAHandler, {"path": _FRONTEND_DIST, "default_filename": "index.html"}),

], **tornado_settings)  # type: ignore [arg-type]
