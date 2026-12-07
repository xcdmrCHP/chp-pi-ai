"""Agent 执行容器：让 Pi 能在一个受控 Docker 环境里跑命令、读写文件。

## 为什么需要独立服务

Pi 的循环在 Node 进程里，模型本身没有任何文件/命令能力（内置工具已禁用）。
要在“能干活”和“不碰宿主”之间取平衡，执行必须落在一个隔离容器里。

历史实现（`containerService.create_container`）是**为 TSP 协议设计的**：它的 entrypoint
直接指向容器内的 gtsp 二进制，执行环境切换靠 gtsp 握手。gtsp 随 TSP 驱动一并删除，
那套创建参数对 Pi 没有意义。

因此这里另起一条更窄的路径：一个“保活即用”的工作容器 + `docker exec` 执行，
不改动 `containerService`（它仍承载容器列表/删除等既有 API）。

## 安全边界（都是显式选择，不依赖镜像默认值）

| 维度 | 默认 | 理由 |
|------|------|------|
| 网络 | `none` | 执行容器默认不需要出网；需要时由配置显式打开 |
| CPU / 内存 / 进程数 | 1 核 / 2G / 256 | 没有配额时一个失控命令能把宿主拖垮 |
| 提权 | `no-new-privileges` | 防止容器内提权后再影响宿主 |
| 挂载 | Agent 私有目录可写；团队共享目录只读 | 与既有工作目录布局一致 |
| 超时 | 每次 exec 独立超时 | 命令可能挂住，必须有硬上限 |

**未做**（后续工单）：非 root 用户运行、出网白名单、镜像白名单校验。
这些需要与镜像实际内容一起决定，强行默认值会做出跑不起来的配置。
"""

from __future__ import annotations

import asyncio
import logging
import os
import posixpath
from dataclasses import dataclass

import appPaths
from constants import CONTAINER_SELF_MOUNT_PATH, CONTAINER_SHARED_MOUNT_PATH
from exception import TogoException
from model.coreModel.serviceStatus import ServiceStatusInfo
from service import serviceUtil
from service.containerService.dockerCli import DockerCli, DockerCliError
from util import configUtil, workspaceUtil

logger = logging.getLogger(__name__)

s_status = ServiceStatusInfo(name="containerExecService")

#: 执行容器的标签键：按 Agent 精确查找，避免误用其它容器。
EXEC_LABEL_AGENT = "com.chp-pi-ai.exec_agent_id"
#: 容器名前缀：与 gtsp 容器（`agent-t{team}-a{id}-{record}`）明确区分开。
EXEC_CONTAINER_PREFIX = "chp-pi-ai-exec-"
#: 临时运行容器的标签键：值为 run_id，供按运行清理残留容器。
EXEC_LABEL_RUN = "com.chp-pi-ai.exec_run_id"
#: 保活命令：容器主进程必须常驻，否则 `docker exec` 无处可进。
_EXEC_KEEPALIVE = ["sleep", "infinity"]

ERROR_CONTAINER_EXEC_DISABLED = "container_exec_disabled"
ERROR_CONTAINER_EXEC_UNAVAILABLE = "container_exec_unavailable"
ERROR_CONTAINER_EXEC_FAILED = "container_exec_failed"


@dataclass(frozen=True)
class ExecResult:
    """一次容器内命令的结果。"""

    stdout: str
    stderr: str
    exit_code: int
    container_id: str

    @property
    def ok(self) -> bool:
        """退出码为 0 才算成功；非 0 由调用方决定是否当错误处理。"""
        return self.exit_code == 0


_cli: DockerCli | None = None

# 按 Agent 串行化"查找 + 创建"：同一批工具调用可能并发进来，
# 两个请求同时走到 create 会撞容器名（实测报 "name already in use"，模型重试一次才成功）。
_ensure_locks: dict[int, asyncio.Lock] = {}


def _lock_for(agent_id: int) -> asyncio.Lock:
    """取该 Agent 的创建锁（懒建，避免模块导入时就依赖事件循环）。"""
    lock = _ensure_locks.get(agent_id)
    if lock is None:
        lock = asyncio.Lock()
        _ensure_locks[agent_id] = lock
    return lock


def get_cli() -> DockerCli:
    """懒创建 DockerCli 单例；找不到 docker 时抛错（调用方据此降级）。"""
    global _cli
    if _cli is None:
        _cli = DockerCli()
    return _cli


def reset_cli_for_test(cli: DockerCli | None = None) -> None:
    """测试用：替换/清空 CLI 单例与创建锁，避免真实调用 docker。"""
    global _cli
    _cli = cli
    _ensure_locks.clear()


def _config():
    """读取执行容器配置；未加载或未启用时返回 None。

    配置未加载时返回 None 而不是抛错：这个函数会被驱动构造、工具清单生成等
    早期路径调用，抛异常会让"还没读完配置"变成"启动失败"。
    """
    try:
        setting = configUtil.get_app_config().setting
    except RuntimeError:
        # AppConfig 尚未加载（启动早期 / 单元测试）：按不可用处理。
        return None
    return setting.agent_container if setting.agent_container.enabled else None


def is_available() -> bool:
    """执行容器是否可用：配置开启且 docker 可调用。

    工具暴露前必须走这个判断 —— 不可用时不要把工具列给模型，
    否则模型会去调一个注定失败的工具，把失败原因误判成“自己用错了”。
    """
    if _config() is None:
        return False
    try:
        get_cli()
    except DockerCliError:
        return False
    return True


async def _agent_workdirs(agent_id: int) -> tuple[str, str]:
    """解析该 Agent 的私有目录与团队共享目录（宿主机侧绝对路径）。"""
    from dal.db import gtAgentManager, gtTeamManager

    agent = await gtAgentManager.get_agent_by_id(agent_id)
    if agent is None:
        raise TogoException(f"agent_id={agent_id} 不存在", ERROR_CONTAINER_EXEC_FAILED)
    team = await gtTeamManager.get_team_by_id(agent.team_id)
    if team is None:
        raise TogoException(f"agent_id={agent_id} 的团队不存在", ERROR_CONTAINER_EXEC_FAILED)

    setting = configUtil.get_app_config().setting
    team_workdir = workspaceUtil.resolve_team_workdir(
        team.name, team.config, setting.workspace_root
    )
    agent_workdir = workspaceUtil.resolve_agent_workdir(team_workdir, agent.name)
    shared_workdir = workspaceUtil.resolve_shared_workdir(team_workdir)
    os.makedirs(agent_workdir, exist_ok=True)
    return agent_workdir, shared_workdir


def _build_create_args(agent_id: int, agent_workdir: str, shared_workdir: str) -> list[str]:
    """构造 `docker create` 参数。

    每条限制都显式写出来而不是依赖镜像/守护进程默认：默认值会随环境变化，
    而“这个容器能不能出网、能不能吃光内存”必须是可预期的。
    """
    config = _config()
    assert config is not None, "未启用时不应构造创建参数"
    return [
        "create",
        "--name", f"{EXEC_CONTAINER_PREFIX}{agent_id}",
        "--label", f"{EXEC_LABEL_AGENT}={agent_id}",
        "--init",
        # 工作目录固定在挂载点：模型给的相对路径都在 Agent 私有目录内解析。
        "--workdir", CONTAINER_SELF_MOUNT_PATH,
        "--mount", f"type=bind,src={agent_workdir},dst={CONTAINER_SELF_MOUNT_PATH}",
        "--mount", f"type=bind,src={shared_workdir},dst={CONTAINER_SHARED_MOUNT_PATH},readonly",
        "--network", config.network,
        "--cpus", str(config.cpus),
        "--memory", str(config.memory),
        "--pids-limit", str(config.pids_limit),
        "--security-opt", "no-new-privileges",
        "--env", "HOME=/tmp",
        # 以非 root 运行能显著缩小容器内失陷的影响面；留空则沿用镜像默认。
        *(["--user", config.user] if config.user else []),
        config.image,
        *_EXEC_KEEPALIVE,
    ]


def _build_run_create_args(
    *, config, name: str, run_id: str, worktree_host_path: str, shared_workdir: str,
) -> list[str]:
    """构造临时运行容器的 `docker create` 参数。

    与持久 Agent 容器的区别只有两点：把 **worktree** 挂到 `CONTAINER_SELF_MOUNT_PATH`
    （而不是 Agent 私有目录），以及打上 run_id 标签便于按运行清理。
    其余网络/资源/用户限制与持久容器完全一致 —— 隔离边界不因临时而放松。
    """
    return [
        "create",
        "--name", name,
        "--label", f"{EXEC_LABEL_RUN}={run_id}",
        "--init",
        # 工作目录仍是 SELF 挂载点：工具的相对路径语义不变，模型无需知道目录已换成 worktree。
        "--workdir", CONTAINER_SELF_MOUNT_PATH,
        "--mount", f"type=bind,src={worktree_host_path},dst={CONTAINER_SELF_MOUNT_PATH}",
        "--mount", f"type=bind,src={shared_workdir},dst={CONTAINER_SHARED_MOUNT_PATH},readonly",
        "--network", config.network,
        "--cpus", str(config.cpus),
        "--memory", str(config.memory),
        "--pids-limit", str(config.pids_limit),
        "--security-opt", "no-new-privileges",
        "--env", "HOME=/tmp",
        *(["--user", config.user] if config.user else []),
        config.image,
        *_EXEC_KEEPALIVE,
    ]


async def create_run_container(agent_id: int, run_id: str, worktree_host_path: str) -> str:
    """为一次运行创建临时容器（挂 worktree），返回容器 ID。

    为什么按 run 新建而不是复用 Agent 持久容器：持久容器的挂载在创建时固化，
    要让它看到 worktree 只能删了重建，而容器里可能有用户未提交的产物。
    临时容器跑完即删，既不碰持久容器，也保证任务只在 worktree 上改文件。
    """
    config = _config()
    if config is None:
        raise TogoException("执行容器未启用", ERROR_CONTAINER_EXEC_DISABLED)
    _agent_workdir, shared_workdir = await _agent_workdirs(agent_id)
    os.makedirs(shared_workdir, exist_ok=True)
    # 名称带 run_id 与随机后缀：同一 run 重试时旧临时容器可能尚未清理，避免重名冲突。
    import uuid

    name = f"{EXEC_CONTAINER_PREFIX}run-{run_id}-{uuid.uuid4().hex[:6]}"
    cli = get_cli()
    created = await cli.run(
        _build_run_create_args(
            config=config, name=name, run_id=run_id,
            worktree_host_path=worktree_host_path, shared_workdir=shared_workdir,
        ),
        timeout_sec=60,
    )
    container_id = created.stdout.strip()
    if not container_id:
        raise TogoException("临时运行容器创建返回空 ID", ERROR_CONTAINER_EXEC_FAILED)
    await cli.run(["start", container_id], timeout_sec=60)
    logger.info("临时运行容器已创建: run=%s container=%s", run_id, container_id[:12])
    return container_id


async def remove_run_container(container_id: str) -> None:
    """删除临时运行容器；失败只告警，不覆盖业务结果（残留由 run_id 标签兜底清理）。"""
    try:
        await get_cli().run(["rm", "-f", container_id], timeout_sec=60)
    except Exception:
        logger.warning("删除临时运行容器失败: container=%s", container_id[:12], exc_info=True)


async def _find_container(cli: DockerCli, agent_id: int) -> str | None:
    """按标签查找该 Agent 已在运行的执行容器；不存在返回 None。"""
    result = await cli.run(
        ["ps", "--quiet", "--filter", f"label={EXEC_LABEL_AGENT}={agent_id}"],
        timeout_sec=20,
    )
    container_id = result.stdout.strip().splitlines()
    return container_id[0].strip() if container_id else None


async def ensure_container(agent_id: int) -> str:
    """取得（必要时创建并启动）该 Agent 的执行容器，返回容器 ID。

    幂等：已存在则直接返回，不会重复创建。容器内文件因此可以跨轮保留。
    并发安全：按 Agent 加锁，"查找 + 创建"整体串行，避免撞容器名。
    """
    if _config() is None:
        raise TogoException("执行容器未启用", ERROR_CONTAINER_EXEC_DISABLED)
    cli = get_cli()

    async with _lock_for(agent_id):
        existing = await _find_container(cli, agent_id)
        if existing:
            return existing

        agent_workdir, shared_workdir = await _agent_workdirs(agent_id)
        create_args = _build_create_args(agent_id, agent_workdir, shared_workdir)
        try:
            created = await cli.run(create_args, timeout_sec=120)
        except DockerCliError as exc:
            # 名称冲突：另一个进程（或多个后端实例）已经建好了，复用它而不是报错。
            # 锁只能拦住本进程，跨进程仍可能撞上。
            if "already in use" in (exc.error_message or ""):
                reused = await _find_container(cli, agent_id)
                if reused:
                    return reused
            # 其余情况多为镜像未拉取；把 docker 的原始信息带上，否则只能看到"创建失败"。
            raise TogoException(
                f"创建执行容器失败: {exc.error_message}", ERROR_CONTAINER_EXEC_FAILED
            ) from exc

        container_id = created.stdout.strip()
        if not container_id:
            raise TogoException("创建执行容器失败：docker 未返回容器 ID", ERROR_CONTAINER_EXEC_FAILED)

        await cli.run(["start", container_id], timeout_sec=60)
    config = _config()
    logger.info(
        "执行容器已就绪: agent_id=%s, container=%s, network=%s, cpus=%s, memory=%s, user=%s",
        agent_id, container_id[:12], config.network, config.cpus, config.memory,
        config.user or "(镜像默认，通常是 root)",
    )
    if not config.user:
        # 显式留空 = 明确选择镜像默认用户；让运维知道这通常是 root。
        logger.warning(
            "执行容器以镜像默认用户运行（通常是 root）：容器写入挂载目录会让宿主文件属主变成 root。"
            "如需避免，配置 agent_container.user=1000:1000"
        )
    return container_id


async def run_in_container(
    agent_id: int,
    command: str,
    *,
    timeout_sec: float | None = None,
    stdin_data: bytes | None = None,
    container_id: str | None = None,
) -> ExecResult:
    """在 Agent 的执行容器里跑一条命令。

    `sh -lc` 而不是直接执行：模型给的多是带管道/重定向的 shell 片段，
    逐个拆分 argv 既不可行也不必要 —— 容器本身就是隔离边界。
    """
    config = _config()
    if config is None:
        raise TogoException("执行容器未启用", ERROR_CONTAINER_EXEC_DISABLED)
    # 有显式容器（任务级临时容器）就用它，否则用 Agent 持久容器。
    if container_id is None:
        container_id = await ensure_container(agent_id)
    cli = get_cli()
    timeout = timeout_sec if timeout_sec is not None else float(config.exec_timeout_seconds)

    args = ["exec", "-i", "-w", CONTAINER_SELF_MOUNT_PATH, container_id, "sh", "-lc", command]
    try:
        result = await cli.run(args, timeout_sec=timeout, stdin_data=stdin_data)
    except DockerCliError as exc:
        # 超时与"命令返回非 0"是两件事：前者要明确告诉模型"被打断了"，
        # 否则它会以为命令只是输出为空。
        raise TogoException(
            f"容器内命令执行失败（{timeout:.0f}s 上限）: {exc.error_message}",
            ERROR_CONTAINER_EXEC_FAILED,
        ) from exc
    return ExecResult(
        stdout=result.stdout,
        stderr="",
        exit_code=result.returncode,
        container_id=container_id,
    )


def _safe_rel_path(path: str) -> str:
    """把模型给的路径限制在容器内的工作目录下。

    绝对路径与 `..` 逃逸都直接拒绝：容器里还有 `/tmp`、挂载的团队共享目录等，
    放任绝对路径等于把"只能在私有目录内操作"这条约束作废。

    **必须用 POSIX 语义归一化**，不能用 `os.path.normpath`：后者在 win32 上把
    `/` 换成反斜杠，而下面的越界判断是按 `../` 前缀写的，于是 Windows 上
    `../other-agent/x` 会变成以反斜杠分隔的形式、判断恒为假，**逃逸检查整体失效**。
    容器内路径本来就是 POSIX 语义（Linux 容器），用 `posixpath` 才是同一套规则。
    """
    cleaned = (path or "").strip()
    if not cleaned:
        raise TogoException("路径不能为空", ERROR_CONTAINER_EXEC_FAILED)
    if cleaned.startswith("/") or cleaned.startswith("~"):
        raise TogoException(
            f"只允许 Agent 私有目录内的相对路径: {cleaned}", ERROR_CONTAINER_EXEC_FAILED
        )
    # 容器里反斜杠不是分隔符：出现它既可能是 Windows 习惯笔误，也可能是绕过
    # 前缀检查的尝试。两种都直接拒绝，比"归一化后放行"更可预测。
    if "\\" in cleaned:
        raise TogoException(
            f"路径请使用 POSIX 分隔符 `/`，不接受反斜杠: {cleaned}", ERROR_CONTAINER_EXEC_FAILED
        )
    normalized = posixpath.normpath(cleaned)
    if normalized == ".." or normalized.startswith("../"):
        raise TogoException(
            f"路径不允许跳出 Agent 私有目录: {cleaned}", ERROR_CONTAINER_EXEC_FAILED
        )
    return normalized


async def read_file(agent_id: int, path: str, *, container_id: str | None = None) -> ExecResult:
    """读取容器内文件（相对 Agent 私有目录）。"""
    rel = _safe_rel_path(path)
    return await run_in_container(agent_id, f"cat -- {_shell_quote(rel)}", container_id=container_id)


async def write_file(agent_id: int, path: str, content: str, *, container_id: str | None = None) -> ExecResult:
    """写入容器内文件。

    内容走 stdin 而不是拼进命令行：命令行长度有上限，且内容里的引号/换行会破坏转义。
    """
    rel = _safe_rel_path(path)
    parent = os.path.dirname(rel)
    prefix = f"mkdir -p -- {_shell_quote(parent)} && " if parent else ""
    return await run_in_container(
        agent_id,
        f"{prefix}cat > {_shell_quote(rel)}",
        stdin_data=content.encode("utf-8"),
        container_id=container_id,
    )


async def list_dir(agent_id: int, path: str = ".", *, container_id: str | None = None) -> ExecResult:
    """列出容器内目录（相对 Agent 私有目录）。"""
    rel = _safe_rel_path(path or ".")
    return await run_in_container(agent_id, f"ls -la -- {_shell_quote(rel)}", container_id=container_id)


def _shell_quote(value: str) -> str:
    """POSIX shell 单引号转义。

    只用于拼进 `sh -lc` 的路径部分；命令本身是模型给的、有意保留 shell 语义。
    """
    return "'" + value.replace("'", "'\\''") + "'"


@serviceUtil.service_start_wrapper(s_status)
async def startup() -> None:
    """启动时清空 CLI 单例；容器按需创建，这里不做任何 docker 调用。"""
    reset_cli_for_test(None)


@serviceUtil.service_stop_wrapper(s_status)
async def shutdown() -> None:
    """停机只清空单例。

    不主动删除容器：容器内可能有 Agent 未提交的产物，删除应由用户或后续清理策略决定。
    """
    reset_cli_for_test(None)


# ---------------------------------------------------------------------------
# 供工具层调用
# ---------------------------------------------------------------------------


async def tool_bash(agent_id: int, command: str, *, container_id: str | None = None) -> dict:
    """工具实现：在容器内执行命令，返回结构化结果。"""
    result = await run_in_container(agent_id, command, container_id=container_id)
    return {
        "success": result.ok,
        "exit_code": result.exit_code,
        "stdout": result.stdout[-8000:],
        "message": "命令执行完成" if result.ok else f"命令退出码 {result.exit_code}",
    }


async def tool_read_file(agent_id: int, path: str, *, container_id: str | None = None) -> dict:
    """工具实现：读取文件。"""
    result = await read_file(agent_id, path, container_id=container_id)
    if not result.ok:
        return {"success": False, "message": f"读取失败（退出码 {result.exit_code}）: {result.stdout[-2000:]}"}
    return {"success": True, "content": result.stdout}


async def tool_write_file(agent_id: int, path: str, content: str, *, container_id: str | None = None) -> dict:
    """工具实现：写入文件。"""
    result = await write_file(agent_id, path, content, container_id=container_id)
    if not result.ok:
        return {"success": False, "message": f"写入失败（退出码 {result.exit_code}）: {result.stdout[-2000:]}"}
    return {"success": True, "message": f"已写入 {path}"}


async def tool_list_dir(agent_id: int, path: str = ".", *, container_id: str | None = None) -> dict:
    """工具实现：列出目录。"""
    result = await list_dir(agent_id, path, container_id=container_id)
    if not result.ok:
        return {"success": False, "message": f"列目录失败（退出码 {result.exit_code}）: {result.stdout[-2000:]}"}
    return {"success": True, "content": result.stdout}


def workspace_paths_note() -> str:
    """给系统提示用的一句话说明路径约定（容器挂载点）。"""
    return (
        f"文件工具的相对路径基于 {CONTAINER_SELF_MOUNT_PATH}（你的私有目录，可写）；"
        f"团队共享目录是 {CONTAINER_SHARED_MOUNT_PATH}（只读）。"
    )


__all__ = [
    "EXEC_CONTAINER_PREFIX",
    "EXEC_LABEL_AGENT",
    "ExecResult",
    "ensure_container",
    "get_cli",
    "is_available",
    "list_dir",
    "read_file",
    "reset_cli_for_test",
    "run_in_container",
    "shutdown",
    "startup",
    "tool_bash",
    "tool_list_dir",
    "tool_read_file",
    "tool_write_file",
    "workspace_paths_note",
    "write_file",
]

# appPaths 仅用于让本模块与运行时目录约定保持一致（导入即校验路径存在性）。
_ = appPaths
