"""执行容器服务：安全边界与失败路径。

这层直接决定"Agent 能不能碰宿主"，因此测试重点不是 docker 调用成功，
而是**越权与不可用时的行为**：

- 未启用时明确拒绝，不静默在宿主执行；
- 路径逃逸（绝对路径 / `..`）必须被拒；
- 配置非法值（如网络模式）在启动期就报错；
- 创建参数必须带上资源配额与网络限制（少一条就等于没有隔离）。
"""

from __future__ import annotations

import pytest

from exception import TogoException
from service import containerExecService


class _FakeCli:
    """记录 docker 调用的假 CLI，不触碰真实 Docker。"""

    def __init__(self, responses: dict[str, str] | None = None) -> None:
        self.calls: list[list[str]] = []
        self._responses = responses or {}

    async def run(self, args, *, timeout_sec, stdin_data=None):
        self.calls.append(list(args))

        class _R:
            def __init__(self, stdout: str) -> None:
                self.stdout = stdout
                self.returncode = 0

        key = args[0] if args else ""
        return _R(self._responses.get(key, ""))


@pytest.fixture(autouse=True)
def _reset(monkeypatch: pytest.MonkeyPatch):
    """每个用例前后清空 CLI 单例，避免互相污染。"""
    containerExecService.reset_cli_for_test(None)
    yield
    containerExecService.reset_cli_for_test(None)


def _enable(monkeypatch: pytest.MonkeyPatch, **overrides) -> None:
    """把配置切成"启用执行容器"。"""
    from util import configUtil
    from util.configUtil.configTypes import AgentContainerConfig, AppConfig

    from util.configUtil import core as config_core

    app_config = AppConfig()
    app_config.setting.agent_container = AgentContainerConfig(enabled=True, **overrides)
    monkeypatch.setattr(config_core, "_cached_app_config", app_config, raising=False)


def test_disabled_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """默认关闭：不能因为代码里加了判断就悄悄给模型开一条执行通道。"""
    from util.configUtil import core as config_core
    from util.configUtil.configTypes import AppConfig

    monkeypatch.setattr(config_core, "_cached_app_config", AppConfig(), raising=False)
    assert containerExecService.is_available() is False


def test_unavailable_without_docker(monkeypatch: pytest.MonkeyPatch) -> None:
    """docker 不可用时 is_available 为 False，工具层据此不暴露。"""
    _enable(monkeypatch)

    def _boom():
        from service.containerService.dockerCli import DockerCliError

        raise DockerCliError("未找到 docker", "docker_cli_not_found")

    monkeypatch.setattr(containerExecService, "get_cli", _boom)
    assert containerExecService.is_available() is False


def test_rejects_absolute_path() -> None:
    """绝对路径直接拒绝：容器里还有 /tmp 与只读共享目录。"""
    with pytest.raises(TogoException):
        containerExecService._safe_rel_path("/etc/passwd")


def test_rejects_parent_escape() -> None:
    """`..` 逃逸拒绝。"""
    with pytest.raises(TogoException):
        containerExecService._safe_rel_path("../other-agent/secret.txt")
    with pytest.raises(TogoException):
        containerExecService._safe_rel_path("a/../../b")


def test_accepts_relative_path() -> None:
    """正常相对路径原样通过（并归一化）。"""
    assert containerExecService._safe_rel_path("src/main.py") == "src/main.py"
    assert containerExecService._safe_rel_path("./a/../b.txt") == "b.txt"


def test_create_args_carry_resource_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    """创建参数必须带网络/CPU/内存/进程数限制与 no-new-privileges。

    少任何一条，"隔离"就只剩挂载目录这一层：一个失控命令能拖垮宿主。
    """
    _enable(monkeypatch, network="none", cpus="0.5", memory="1g", pids_limit=64)
    args = containerExecService._build_create_args(7, "/tmp/agent", "/tmp/shared")
    joined = " ".join(args)

    assert "--network none" in joined
    assert "--cpus 0.5" in joined
    assert "--memory 1g" in joined
    assert "--pids-limit 64" in joined
    assert "no-new-privileges" in joined
    # 挂载：私有目录可写，共享目录只读
    assert "src=/tmp/agent,dst=/workspace/self" in joined
    assert "readonly" in joined
    # 标签用于按 Agent 精确复用
    assert f"{containerExecService.EXEC_LABEL_AGENT}=7" in joined


def test_ensure_container_reuses_existing(monkeypatch: pytest.MonkeyPatch) -> None:
    """已存在同标签容器时直接复用，不重复创建。"""
    import asyncio

    _enable(monkeypatch)
    cli = _FakeCli({"ps": "abc123def456\n"})
    monkeypatch.setattr(containerExecService, "get_cli", lambda: cli)

    container_id = asyncio.run(containerExecService.ensure_container(1))
    assert container_id == "abc123def456"
    assert [c[0] for c in cli.calls] == ["ps"], "不应触发 create/start"


@pytest.mark.asyncio
async def test_run_builds_shell_exec(monkeypatch: pytest.MonkeyPatch) -> None:
    """执行走 `exec -i -w <挂载点> sh -lc`：模型给的多是 shell 片段。"""
    _enable(monkeypatch)
    cli = _FakeCli({"ps": "cid123\n", "exec": "hello\n"})
    monkeypatch.setattr(containerExecService, "get_cli", lambda: cli)

    result = await containerExecService.run_in_container(1, "echo hello")
    assert result.stdout == "hello\n"
    exec_call = [c for c in cli.calls if c[0] == "exec"][0]
    assert exec_call[:3] == ["exec", "-i", "-w"]
    assert exec_call[-3:] == ["sh", "-lc", "echo hello"]


def test_exec_tools_are_resolvable_for_execution(monkeypatch: pytest.MonkeyPatch) -> None:
    """执行容器工具必须能被 `get_func_tool` 找到。

    回归点：工具 schema 下发用的是执行工具表，而执行时按名字查找只查了另外两张表，
    结果模型看到 `container_bash`、调用却返回 "Function not found"（真实验收复现）。
    暴露与执行必须落在同一份注册表上。
    """
    import asyncio

    from service import funcToolService
    from service.funcToolService.core import EXEC_TOOL_NAMES, get_func_tool

    asyncio.run(funcToolService.startup())
    for name in EXEC_TOOL_NAMES:
        assert get_func_tool(name) is not None, f"{name} 应可在执行期解析"
