"""集成配置的默认值与校验（所有策略都要可设置，且默认安全）。"""

from __future__ import annotations

import pytest

from util.configUtil.configTypes import IntegrationConfig


def test_defaults_are_safe():
    """默认关闭集成与 AI 解冲突；失败回退人工、打备份分支。"""
    cfg = IntegrationConfig()
    assert cfg.enabled is False
    assert cfg.conflict.enabled is False
    assert cfg.conflict.fallback_to_manual is True
    assert cfg.create_backup_branch is True
    assert cfg.cleanup_worktree_after_success is True


def test_template_must_contain_timestamp():
    """目标分支模板必须带 {timestamp}，否则多次集成会写进同一分支互相覆盖。"""
    with pytest.raises(ValueError):
        IntegrationConfig(target_branch_template="integration/{project}")


def test_conflict_attempts_non_negative():
    """重试次数不能为负。"""
    with pytest.raises(ValueError):
        IntegrationConfig(conflict={"max_attempts": -1})


def test_all_switches_configurable():
    """每个开关都可以被显式设置，不是硬编码。"""
    cfg = IntegrationConfig(
        enabled=True,
        target_branch_template="integration/{repo}/{timestamp}",
        base_branch="develop",
        cleanup_worktree_after_success=False,
        create_backup_branch=False,
        conflict={"enabled": True, "model": "p/m", "max_attempts": 3, "fallback_to_manual": False},
    )
    assert cfg.enabled and cfg.base_branch == "develop"
    assert cfg.conflict.model == "p/m" and cfg.conflict.max_attempts == 3
