"""项目、仓库与任务绑定的 HTTP 入口（批次 3-A）。

只暴露元数据的增删改查与任务绑定，不涉及 Worktree、执行目录或集成。
所有 handler 复用 `BaseHandler` 的鉴权、来源检查与统一响应。
"""
from __future__ import annotations

from pydantic import BaseModel

from controller.baseController import BaseHandler
from service import projectService


class ProjectCreateRequest(BaseModel):
    """创建项目请求：名称、根目录与可选描述。"""

    name: str
    root_path: str
    description: str = ""


class ProjectUpdateRequest(BaseModel):
    """更新项目请求：字段均可选，未传的保持原值。"""

    name: str | None = None
    root_path: str | None = None
    description: str | None = None


class RepositoryCreateRequest(BaseModel):
    """登记仓库请求：路径必须位于项目根目录内且含 .git。"""

    name: str
    path: str
    default_branch: str | None = None


class RepositoryUpdateRequest(BaseModel):
    """更新仓库请求：字段均可选。"""

    name: str | None = None
    path: str | None = None
    default_branch: str | None = None
    enabled: bool | None = None


class TaskBindingRequest(BaseModel):
    """任务绑定请求：`project_id=None` 表示解绑；给仓库时必须同时给项目。"""

    project_id: int | None = None
    repository_id: int | None = None


class ProjectListHandler(BaseHandler):
    """GET /projects/list.json - 项目列表（含仓库数量）"""

    async def get(self) -> None:
        self.return_success(projects=await projectService.list_projects())


class ProjectCreateHandler(BaseHandler):
    """POST /projects/create.json - 创建项目"""

    async def post(self) -> None:
        request = self.parse_request(ProjectCreateRequest)
        project = await projectService.create_project(
            name=request.name, root_path=request.root_path, description=request.description,
        )
        self.return_success(project=project.to_json())


class ProjectDetailHandler(BaseHandler):
    """GET/PUT/DELETE /projects/<id>.json - 项目详情、更新、删除"""

    async def get(self, project_id_str: str) -> None:
        self.return_success(**await projectService.get_project_detail(int(project_id_str)))

    async def put(self, project_id_str: str) -> None:
        request = self.parse_request(ProjectUpdateRequest)
        project = await projectService.update_project(
            int(project_id_str),
            name=request.name,
            root_path=request.root_path,
            description=request.description,
        )
        self.return_success(project=project.to_json())

    async def delete(self, project_id_str: str) -> None:
        await projectService.delete_project(int(project_id_str))
        self.return_success()


class RepositoryListHandler(BaseHandler):
    """GET /projects/<id>/repositories/list.json - 项目下仓库列表"""

    async def get(self, project_id_str: str) -> None:
        detail = await projectService.get_project_detail(int(project_id_str))
        self.return_success(repositories=detail["repositories"])


class RepositoryCreateHandler(BaseHandler):
    """POST /projects/<id>/repositories/create.json - 在项目下登记仓库"""

    async def post(self, project_id_str: str) -> None:
        request = self.parse_request(RepositoryCreateRequest)
        repository = await projectService.add_repository(
            project_id=int(project_id_str),
            name=request.name,
            path=request.path,
            default_branch=request.default_branch,
        )
        self.return_success(repository=repository.to_json())


class RepositoryDetailHandler(BaseHandler):
    """PUT/DELETE /projects/<id>/repositories/<repo_id>.json - 更新或删除仓库"""

    async def put(self, project_id_str: str, repository_id_str: str) -> None:
        request = self.parse_request(RepositoryUpdateRequest)
        repository = await projectService.update_repository(
            int(project_id_str),
            int(repository_id_str),
            name=request.name,
            path=request.path,
            default_branch=request.default_branch,
            enabled=request.enabled,
        )
        self.return_success(repository=repository.to_json())

    async def delete(self, project_id_str: str, repository_id_str: str) -> None:
        await projectService.delete_repository(int(project_id_str), int(repository_id_str))
        self.return_success()


class TaskBindingHandler(BaseHandler):
    """PUT /tasks/<id>/binding.json - 设置或清除任务的项目/仓库绑定"""

    async def put(self, task_id_str: str) -> None:
        request = self.parse_request(TaskBindingRequest)
        binding = await projectService.bind_task(
            int(task_id_str),
            project_id=request.project_id,
            repository_id=request.repository_id,
        )
        self.return_success(**binding)
