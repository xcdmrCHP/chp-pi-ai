"""Git 命令的薄封装。

只做三件事：以参数列表调用（不经过 shell，避免拼接注入）、带超时、把非零退出
转成带 stderr 的结构化异常。业务语义（什么时候建 worktree）不在这里。
"""

from __future__ import annotations

import asyncio
import logging
import os

logger = logging.getLogger(__name__)

#: git 命令默认超时。创建 worktree 在大仓库上可能需要拉对象，给足时间但仍必须有上限。
DEFAULT_TIMEOUT_SECONDS = 120.0


class GitError(Exception):
    """git 命令失败：携带命令、退出码与 stderr，便于上层给出可操作的错误信息。"""

    def __init__(self, args: list[str], returncode: int, stderr: str) -> None:
        # 不用 `self.args`：`Exception.args` 是 tuple 类型，存 list 会与基类冲突（mypy 报错，
        # 且异常序列化时行为不同）。用独立属性名保存原始命令参数。
        self.git_args = args
        self.returncode = returncode
        self.stderr = stderr
        # 命令本身可能含用户路径，日志里只截尾，避免把整段 stderr 抛给前端。
        super().__init__(f"git {' '.join(args)} 失败(exit={returncode}): {stderr.strip()[:500]}")


async def run_git(
    args: list[str],
    *,
    cwd: str,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> str:
    """在 `cwd` 下执行 `git <args>`，返回 stdout。

    用 `asyncio.create_subprocess_exec`（参数列表）而不是 shell 字符串：
    分支名、路径里可能含空格或特殊字符，走 shell 会有拼接风险。
    `GIT_TERMINAL_PROMPT=0` 防止认证交互把命令挂住。
    """
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    try:
        process = await asyncio.create_subprocess_exec(
            "git", *args,
            cwd=cwd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
    except FileNotFoundError as exc:
        # git 未安装时给出明确提示，而不是让调用方看到裸的 FileNotFoundError。
        raise GitError(args, -1, "git 未安装或不在 PATH 中") from exc

    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout)
    except asyncio.TimeoutError as exc:
        # 超时后必须杀掉进程，否则它会继续占用仓库锁。
        process.kill()
        await process.wait()
        raise GitError(args, -1, f"git 命令超时({timeout}s)") from exc

    if process.returncode != 0:
        raise GitError(args, int(process.returncode or -1), stderr.decode("utf-8", errors="replace"))
    return stdout.decode("utf-8", errors="replace").strip()
