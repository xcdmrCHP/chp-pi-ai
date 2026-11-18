#!/usr/bin/env python3
"""构建桌面形态的 Python 后端并放入 Tauri 资源目录。

流程：
1. PyInstaller onedir 打包 `scripts/chp_pi_ai_desktop.spec` → `build/chp-pi-ai-backend/`
2. 整棵目录树复制到 `tauri/build/backend/`，供 tauri.conf.json 的 bundle.resources 引用

用法：
    python3 tauri/scripts/build_backend.py
    python3 tauri/scripts/build_backend.py --arch x86_64
    python3 tauri/scripts/build_backend.py --python /path/to/python
"""

from __future__ import annotations

import argparse
import os
import platform
import shutil
import subprocess
import sys

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
TAURI_DIR = os.path.dirname(SCRIPT_DIR)
REPO_ROOT = os.path.dirname(TAURI_DIR)

SPEC_FILE = os.path.join(REPO_ROOT, "scripts", "chp_pi_ai_desktop.spec")
# 本地构建产物统一放根目录 build/（PyInstaller 中间文件与 onedir 产物同处）
BUILD_DIR = os.path.join(REPO_ROOT, "build")
DIST_BACKEND = os.path.join(BUILD_DIR, "chp-pi-ai-backend")
TARGET_DIR = os.path.join(TAURI_DIR, "build", "backend")


def _default_python() -> str:
    venv_python = os.path.join(REPO_ROOT, ".venv", "bin", "python3")
    if os.path.exists(venv_python):
        return venv_python
    return sys.executable


def _default_arch() -> str:
    return "arm64" if platform.machine() == "arm64" else "x86_64"


def _run(command: list[str], env: dict[str, str]) -> None:
    print(f"🏗️  {' '.join(command)}")
    subprocess.run(command, cwd=REPO_ROOT, env=env, check=True)


def _backend_executable() -> str:
    suffix = ".exe" if os.name == "nt" else ""
    return os.path.join(TARGET_DIR, f"chp-pi-ai-backend{suffix}")


def _pi_runtime_source_dir() -> str:
    """返回仓库内 pi-runtime 产物目录。"""
    return os.path.join(REPO_ROOT, "pi-runtime")


def _verify_pi_runtime_artifacts() -> None:
    """校验 Pi Runtime 产物存在，缺失即失败。

    必须在打包前失败：带一个缺 dist 或 node_modules 的目录进安装包，
    用户要到首次启用 Pi 时才会遇到错误，届时已无法从界面自救。
    """
    runtime_dir = _pi_runtime_source_dir()
    entry = os.path.join(runtime_dir, "dist", "server.js")
    modules = os.path.join(runtime_dir, "node_modules")
    if not os.path.isfile(entry):
        raise SystemExit(
            f"❌ 缺少 Pi Runtime 入口: {entry}\n"
            "   请先执行: cd pi-runtime && npm install && npm run build"
        )
    if not os.path.isdir(modules):
        raise SystemExit(
            f"❌ 缺少 Pi Runtime 依赖: {modules}\n"
            "   请先执行: cd pi-runtime && npm install"
        )


def _copy_pi_runtime_node() -> None:
    """把目标架构的 Node 二进制放进后端产物。

    桌面包不能假设用户机器上的 Node 满足 >= 22.19，所以随包分发；
    位置与 `appPaths.get_pi_runtime_node_binary()` 的打包分支一致。
    """
    source = os.environ.get("CHP_PI_AI_BUNDLED_NODE", "").strip()
    if not source:
        source = shutil.which("node") or ""
    if not source or not os.path.isfile(source):
        raise SystemExit(
            "❌ 找不到可随包分发的 Node 二进制。请安装 Node >= 22.19，"
            "或用 CHP_PI_AI_BUNDLED_NODE 指向具体文件。"
        )

    target_dir = os.path.join(TARGET_DIR, "pi-runtime", "bin")
    os.makedirs(target_dir, exist_ok=True)
    target = os.path.join(target_dir, "node")
    shutil.copy2(source, target)
    os.chmod(target, 0o755)
    print(f"✅ 已随包复制 Node: {target}")


def build_backend(python: str, arch: str) -> None:
    # build_desktop.py 已构建过时由 Tauri 的 beforeBuildCommand 跳过，避免重复打包
    if os.environ.get("CHP_PI_AI_SKIP_BACKEND_BUILD") == "1" and os.path.isfile(_backend_executable()):
        # 跳过构建也必须校验 Pi Runtime 产物：复用旧目录时最容易漏掉新加的运行时。
        _verify_pi_runtime_artifacts()
        print(f"⏭️  跳过后端构建（已存在）: {_backend_executable()}")
        _copy_pi_runtime_node()
        return

    _verify_pi_runtime_artifacts()

    env = dict(os.environ)
    env["TARGET_ARCH"] = arch

    _run([
        python, "-m", "PyInstaller", "--noconfirm", "--clean",
        "--workpath", BUILD_DIR, "--distpath", BUILD_DIR, SPEC_FILE,
    ], env)

    if not os.path.isdir(DIST_BACKEND):
        raise SystemExit(f"❌ PyInstaller 产物不存在: {DIST_BACKEND}")

    if os.path.isdir(TARGET_DIR):
        shutil.rmtree(TARGET_DIR)
    os.makedirs(os.path.dirname(TARGET_DIR), exist_ok=True)
    shutil.copytree(DIST_BACKEND, TARGET_DIR, symlinks=True)
    _copy_pi_runtime_node()

    print(f"✅ 后端已就绪: {TARGET_DIR}")


def main() -> int:
    parser = argparse.ArgumentParser(description="构建 Tauri 桌面形态的 Python 后端")
    parser.add_argument("--arch", choices=["arm64", "x86_64"], default=_default_arch())
    parser.add_argument("--python", default=_default_python(), help="用于运行 PyInstaller 的 Python")
    args = parser.parse_args()

    build_backend(args.python, args.arch)
    return 0


if __name__ == "__main__":
    sys.exit(main())
