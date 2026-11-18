"""Pi Runtime 进程生命周期管理。

职责边界（与 `.docs/design/2026-11-16-pi-runtime-integration/step4_contract.md` 一致）：

- 只负责「把 Node 运行时拉起来、等到就绪、按顺序停掉、报告状态」；
- 不关心某一次 run 的业务语义，那是 ``driver.piDriver`` 与工具桥的事；
- token 与端口由本模块生成，只交给 Python 内部使用，绝不下发到前端。

为什么由 Python 管而不是 Rust/Tauri 管：现有所有权链是 Tauri → Python 后端，
桌面壳只知道 Python 的端口与 token。把 Node 挂在 Python 下面，源码 / Docker /
桌面三种形态共用一套启停与回收逻辑，不会出现"某一种形态忘了关子进程"。
"""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
import socket
from dataclasses import dataclass

import appPaths
from model.coreModel.serviceStatus import ServiceStatusInfo
from service import serviceUtil
from util import configUtil

logger = logging.getLogger(__name__)

s_status = ServiceStatusInfo(name="piRuntimeService")

# 就绪超时：Node 冷启动要加载 Pi SDK，20 秒是留足余量的上限；超时即判失败。
_READY_TIMEOUT_SECONDS = 20.0
# 停止时的优雅等待：先关 stdin（运行时收到 EOF 自行退出），超时才强杀。
_STOP_TIMEOUT_SECONDS = 5.0
# Node 运行时要求的最低版本，与 pi-runtime/package.json 的 engines 保持一致。
_MIN_NODE_MAJOR = 22
_MIN_NODE_MINOR_FOR_22 = 19


class PiRuntimeStartupError(RuntimeError):
    """运行时未能启动或未在超时内就绪。"""


@dataclass(frozen=True)
class PiRuntimeEndpoint:
    """运行时访问信息；只在进程内传递。"""

    base_url: str
    token: str


# 模块级状态而不是 dict：字典会退化成 Any，mypy 无法发现端点/进程类型写错。
_process: asyncio.subprocess.Process | None = None
_endpoint: PiRuntimeEndpoint | None = None
# 消费 stderr 的任务；必须持有引用，否则可能被 GC 掉导致管道写满后 Node 阻塞。
_reader_task: asyncio.Task[None] | None = None


def _pick_free_port() -> int:
    """向内核要一个空闲回环端口。

    与直接写死端口相比，这里避免和 Tauri ``devUrl``（8181）等既有用途相撞；
    绑定后立刻释放存在极小的竞争窗口，由运行时绑定失败时的快速失败兜底。
    """
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _node_version_supported(binary: str) -> bool:
    """校验 Node 版本是否满足 SDK 要求（>= 22.19）。

    只解析 ``--version`` 输出，不引第三方依赖；解析失败一律视为不支持，
    避免带着不确定的运行时继续启动。
    """
    import subprocess

    try:
        completed = subprocess.run(  # noqa: S603 - 参数固定，无 shell
            [binary, "--version"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    raw = (completed.stdout or "").strip().lstrip("v")
    parts = raw.split(".")
    if len(parts) < 2 or not parts[0].isdigit() or not parts[1].isdigit():
        return False
    major, minor = int(parts[0]), int(parts[1])
    if major > _MIN_NODE_MAJOR:
        return True
    return major == _MIN_NODE_MAJOR and minor >= _MIN_NODE_MINOR_FOR_22


def _resolve_launch_command() -> tuple[list[str], str]:
    """组装启动命令，返回 ``(命令行, 工作目录)``。

    失败信息直接指出"缺什么、该跑什么命令"，因为这些错误都发生在首次启用 Pi 时，
    使用者大概率是开发者本人，需要能照着修。
    """
    entry = appPaths.get_pi_runtime_entry_path()
    if not os.path.isfile(entry):
        raise PiRuntimeStartupError(
            f"找不到 Pi Runtime 入口: {entry}。请先执行 "
            "`cd pi-runtime && npm install && npm run build`（打包形态请检查 pi-runtime 是否随包分发）。"
        )

    node_binary = appPaths.get_pi_runtime_node_binary()
    if node_binary is None:
        raise PiRuntimeStartupError(
            "找不到 Node 可执行文件。请安装 Node >= 22.19，或设置 CHP_PI_AI_NODE_BIN 指向具体二进制。"
        )
    if not _node_version_supported(node_binary):
        raise PiRuntimeStartupError(
            f"Node 版本不满足要求（需要 >= 22.19）: {node_binary}。请升级 Node 或改用打包自带的运行时。"
        )

    # 入口所在目录的上一级就是 pi-runtime 根：node_modules 的相对解析依赖它。
    runtime_dir = os.path.dirname(os.path.dirname(entry))
    return [node_binary, entry], runtime_dir


async def _consume_stderr(process: asyncio.subprocess.Process) -> None:
    """把运行时 stderr 转进后端日志。

    必须持续读取：管道缓冲区写满会让 Node 侧阻塞在写日志上，表现为"运行中无故卡住"。
    """
    assert process.stderr is not None
    while True:
        line = await process.stderr.readline()
        if not line:
            break
        logger.info("[pi-runtime] %s", line.decode("utf-8", errors="replace").rstrip())


async def _wait_ready(process: asyncio.subprocess.Process, port: int) -> None:
    """阻塞到运行时打印 READY 行为止。

    用 stdout 行协议而不是轮询端口：进程崩溃与"还没启动完"在端口探测里表现一样，
    行协议能立刻区分两者。
    """
    assert process.stdout is not None
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _READY_TIMEOUT_SECONDS
    while True:
        remaining = deadline - loop.time()
        if remaining <= 0:
            raise PiRuntimeStartupError(f"Pi Runtime 未在 {_READY_TIMEOUT_SECONDS:.0f}s 内就绪（port={port}）")
        try:
            line = await asyncio.wait_for(process.stdout.readline(), timeout=remaining)
        except asyncio.TimeoutError:
            raise PiRuntimeStartupError(
                f"Pi Runtime 未在 {_READY_TIMEOUT_SECONDS:.0f}s 内就绪（port={port}）"
            ) from None
        if not line:
            raise PiRuntimeStartupError(f"Pi Runtime 启动后立即退出: exit_code={process.returncode}")
        text = line.decode("utf-8", errors="replace").strip()
        if "[PI-RUNTIME] READY" in text:
            logger.info("[pi-runtime] %s", text)
            return


@serviceUtil.service_start_wrapper(s_status, on_error=lambda: _reset())
async def startup() -> None:
    """按配置启动运行时；未启用时直接跳过。"""
    global _process, _endpoint, _reader_task

    _reset()
    setting = configUtil.get_app_config().setting
    config = setting.pi_runtime
    if not config.enabled:
        logger.info("Pi Runtime 未启用（pi_runtime.enabled=false），跳过启动")
        return

    command, cwd = _resolve_launch_command()
    port = _pick_free_port()
    token = secrets.token_urlsafe(32)
    env = {
        **os.environ,
        "CHP_PI_AI_RUNTIME_HOST": "127.0.0.1",
        "CHP_PI_AI_RUNTIME_PORT": str(port),
        "CHP_PI_AI_RUNTIME_TOKEN": token,
        "CHP_PI_AI_RUNTIME_MODEL_MODE": config.model_mode,
        "CHP_PI_AI_RUNTIME_PROVIDER": config.provider,
        "CHP_PI_AI_RUNTIME_MODEL": config.model,
        # 模型清单方式：密钥留在 models_file 里，只需要把路径与引用传给子进程。
        "CHP_PI_AI_RUNTIME_MODEL_REF": config.model_ref,
        "CHP_PI_AI_RUNTIME_MODELS_FILE": config.models_file,
        # 直连方式：显式给出 base_url/api_key 时使用。
        "CHP_PI_AI_RUNTIME_BASE_URL": config.base_url,
        "CHP_PI_AI_RUNTIME_API_KEY": config.api_key,
        "CHP_PI_AI_RUNTIME_API": config.api,
        "CHP_PI_AI_RUNTIME_DATA_DIR": os.path.join(appPaths.DATA_DIR, "pi-sessions"),
    }

    process = await asyncio.create_subprocess_exec(
        *command,
        cwd=cwd,
        env=env,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    _process = process
    _reader_task = asyncio.create_task(_consume_stderr(process))

    try:
        await _wait_ready(process, port)
    except Exception:
        await _stop_process(process=None)
        raise

    _endpoint = PiRuntimeEndpoint(base_url=f"http://127.0.0.1:{port}", token=token)
    logger.info(
        "Pi Runtime 已就绪: port=%d model_mode=%s provider=%s model=%s",
        port, config.model_mode, config.provider, config.model or "(默认)",
    )


def get_endpoint() -> PiRuntimeEndpoint | None:
    """返回当前可用端点；未启用或未就绪时返回 ``None``。"""
    return _endpoint


def get_internal_token() -> str:
    """返回当前运行时的内部 token；未启用时为空串。

    工具回调的鉴权必须从这里取，而不是读 ``os.environ``：token 只作为**子进程**环境
    传给 Node，后端自身进程环境里并没有它。之前读环境变量导致真实链路 401
    （Node 带对了 token，Python 侧期望值却是空）。
    """
    return _endpoint.token if _endpoint is not None else ""


def is_running() -> bool:
    """运行时进程是否存在且未退出。"""
    return _process is not None and _process.returncode is None


def _reset() -> None:
    """纯资源清理；幂等，正常停机与启动失败回滚共用。"""
    global _process, _endpoint, _reader_task

    _process = None
    _endpoint = None
    reader_task = _reader_task
    _reader_task = None
    if reader_task is not None and not reader_task.done():
        reader_task.cancel()


async def _stop_process(process: asyncio.subprocess.Process | None) -> None:
    """按「先请求退出、再兜底强杀」的顺序停掉运行时。"""
    target = process if process is not None else _process
    if target is None:
        return
    if target.returncode is not None:
        return

    # 关闭 stdin：运行时监听 EOF 并自行收尾，与现有 Python sidecar 语义一致。
    if target.stdin is not None:
        try:
            target.stdin.close()
        except (OSError, RuntimeError):
            logger.debug("关闭 Pi Runtime stdin 失败，继续走超时兜底", exc_info=True)
    try:
        await asyncio.wait_for(target.wait(), timeout=_STOP_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        logger.warning("Pi Runtime 未在 %.0fs 内退出，发送 SIGTERM", _STOP_TIMEOUT_SECONDS)
        target.terminate()
        try:
            await asyncio.wait_for(target.wait(), timeout=2.0)
        except asyncio.TimeoutError:
            logger.error("Pi Runtime 仍未退出，强制 kill")
            target.kill()
            await target.wait()


@serviceUtil.service_stop_wrapper(s_status)
async def shutdown() -> None:
    """停止运行时并清理状态。"""
    await _stop_process(_process)
    _reset()
