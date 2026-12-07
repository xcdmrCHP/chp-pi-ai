"""worktree 路径与分支命名的纯逻辑测试（不启数据库、不调 git）。

这些函数决定 worktree 落在哪里、用哪个分支，写错会把目录建到项目外或覆盖用户分支，
因此单独锁住边界；真正的 git 行为在 tests/integration/test_worktree 覆盖。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from exception import TogoException
from service import worktreeService


def _project(name: str = "proj") -> SimpleNamespace:
    """最小项目替身：只有路径拼接需要的 name。"""
    return SimpleNamespace(name=name)


def _repo(name: str = "frontend") -> SimpleNamespace:
    """最小仓库替身：只有 name。"""
    return SimpleNamespace(name=name)


def test_build_branch_uses_task_id():
    """分支名带任务号，避免占用用户常用分支。"""
    assert worktreeService._build_branch(42) == "chp/task-42"


def test_build_worktree_path_layout(tmp_path, monkeypatch):
    """布局为 worktrees/<project>/task-<id>/<repo>，且拼接结果在 worktree 根内。"""
    monkeypatch.setattr(worktreeService, "_worktree_root", lambda: str(tmp_path / "worktrees"))
    path = worktreeService._build_worktree_path(_project("p"), _repo("r"), 7)
    assert path == str(tmp_path / "worktrees" / "p" / "task-7" / "r")


def test_safe_segment_rejects_path_traversal():
    """项目/仓库名含路径分隔符或 .. 时必须拒绝，否则会把目录拼到 worktree 根之外。"""
    for bad in ("../etc", "a/b", ".."):
        with pytest.raises(TogoException):
            worktreeService._safe_segment(bad, error_code="x", what="项目")


def test_safe_segment_accepts_normal_name():
    """正常名字原样返回。"""
    assert worktreeService._safe_segment("frontend", error_code="x", what="仓库") == "frontend"
