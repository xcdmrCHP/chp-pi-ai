"""临时运行容器的 create 参数测试（不启 Docker）。

参数错了不会报错，而是容器起来后挂载到错误目录，模型写文件写进容器内层丢失。
所以单独把参数构造拉出来逐项断言。
"""

from __future__ import annotations

from types import SimpleNamespace

from constants import CONTAINER_SELF_MOUNT_PATH, CONTAINER_SHARED_MOUNT_PATH
from service import containerExecService


def _config() -> SimpleNamespace:
    """最小的容器配置替身，字段与 AgentContainerConfig 对齐。"""
    return SimpleNamespace(
        network="none", cpus="1", memory="2g", pids_limit=256,
        user="1000:1000", image="ubuntu:24.04",
    )


def test_run_container_mounts_worktree_to_self_path():
    """worktree 必须挂到 SELF 路径：工具的相对路径语义依赖它不变。"""
    args = containerExecService._build_run_create_args(
        config=_config(), name="c1", run_id="job-1-a1",
        worktree_host_path="/host/wt/task-1/frontend", shared_workdir="/host/shared",
    )
    joined = " ".join(args)
    assert f"src=/host/wt/task-1/frontend,dst={CONTAINER_SELF_MOUNT_PATH}" in joined
    assert f"src=/host/shared,dst={CONTAINER_SHARED_MOUNT_PATH},readonly" in joined


def test_run_container_tags_run_and_keeps_limits():
    """带 run_id 标签便于清理；资源与网络限制与持久容器一致。"""
    args = containerExecService._build_run_create_args(
        config=_config(), name="c1", run_id="job-1-a1",
        worktree_host_path="/host/wt", shared_workdir="/host/shared",
    )
    joined = " ".join(args)
    assert f"{containerExecService.EXEC_LABEL_RUN}=job-1-a1" in joined
    assert "--network none" in joined
    assert "--cpus 1" in joined
    assert "--memory 2g" in joined
    assert "--pids-limit 256" in joined
    assert "--security-opt no-new-privileges" in joined
    # 工作目录固定 SELF，确保 exec 的相对路径仍以挂载点为根
    assert f"--workdir {CONTAINER_SELF_MOUNT_PATH}" in joined


def test_run_container_omits_user_when_empty():
    """配置留空 user 时不追加 --user（沿用镜像默认，由上层提示）。"""
    cfg = _config()
    cfg.user = ""
    args = containerExecService._build_run_create_args(
        config=cfg, name="c1", run_id="r", worktree_host_path="/w", shared_workdir="/s",
    )
    assert "--user" not in args
