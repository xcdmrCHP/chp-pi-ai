"""项目服务的纯路径逻辑测试（不启数据库）。

业务规则（重名、删除保护、绑定归属）需要真实库，放在
`tests/integration/test_project_repository`；这里只测与文件系统相关的纯函数，
因为它们是安全边界：路径逃逸判断写错就等于把仓库校验放空。
"""

from __future__ import annotations

import os

import pytest

from exception import TogoException
from service import projectService


def test_is_within_accepts_child_and_self(tmp_path):
    """子路径与自身都算在范围内。"""
    root = tmp_path / "root"
    child = root / "repo"
    child.mkdir(parents=True)
    assert projectService._is_within(str(child), str(root)) is True
    assert projectService._is_within(str(root), str(root)) is True


def test_is_within_rejects_sibling_with_shared_prefix(tmp_path):
    """`/a/bc` 不能被当成在 `/a/b` 之内（前缀比较的经典错误）。"""
    root = tmp_path / "b"
    sibling = tmp_path / "bc"
    root.mkdir()
    sibling.mkdir()
    assert projectService._is_within(str(sibling), str(root)) is False


def test_is_within_rejects_parent_escape(tmp_path):
    """`root/../outside` 解析后不在根目录内，必须拒绝。"""
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    escaped = os.path.join(str(root), "..", "outside")
    assert projectService._is_within(os.path.realpath(escaped), str(root)) is False


def test_require_dir_returns_realpath(tmp_path):
    """合法目录返回 realpath，供后续包含关系比较统一基准。"""
    target = tmp_path / "repo"
    target.mkdir()
    assert projectService._require_dir(str(target), error_code="x", what="仓库") == os.path.realpath(str(target))


def test_require_dir_rejects_missing_path(tmp_path):
    """不存在的路径直接拒绝，不留给后续 .git 检查去报一个更模糊的错误。"""
    with pytest.raises(TogoException):
        projectService._require_dir(str(tmp_path / "nope"), error_code="x", what="仓库")


def test_require_dir_rejects_file(tmp_path):
    """文件不是目录，同样拒绝。"""
    file_path = tmp_path / "file.txt"
    file_path.write_text("x", encoding="utf-8")
    with pytest.raises(TogoException):
        projectService._require_dir(str(file_path), error_code="x", what="仓库")


def test_is_git_repository_accepts_dir_and_file(tmp_path):
    """`.git` 目录（普通仓库）与 `.git` 文件（worktree/submodule）都算 git 仓库。"""
    as_dir = tmp_path / "dir_repo"
    (as_dir / ".git").mkdir(parents=True)
    assert projectService._is_git_repository(str(as_dir)) is True

    as_file = tmp_path / "file_repo"
    as_file.mkdir()
    (as_file / ".git").write_text("gitdir: /elsewhere\n", encoding="utf-8")
    assert projectService._is_git_repository(str(as_file)) is True


def test_is_git_repository_rejects_plain_dir(tmp_path):
    """没有 `.git` 的普通目录不算仓库。"""
    plain = tmp_path / "plain"
    plain.mkdir()
    assert projectService._is_git_repository(str(plain)) is False
