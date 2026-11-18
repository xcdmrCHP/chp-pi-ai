"""
运行时路径模块。

引入 STORAGE_ROOT 统一管理所有可写目录：
- 打包模式：~/.chp-pi-ai
- 开发模式：仓库根目录下的 dev_storage_root/

静态资源（只读）在打包时指向 _MEIPASS，开发时指向仓库 assets/。
"""
import os
import platform
import shutil
import sys

_SRC = os.path.dirname(os.path.abspath(__file__))   # = repo/src/
_ROOT = os.path.join(_SRC, "..")                     # = repo/
_IS_FROZEN = bool(getattr(sys, "frozen", False))
_MEIPASS = str(getattr(sys, "_MEIPASS", ""))
IS_DEV_MODE = not _IS_FROZEN
# 由 Tauri 外壳拉起的后端进程：强制只监听 127.0.0.1 并开启 token 鉴权。
# 旧版外壳用 TOGOSPACE_DESKTOP，一并认，避免降级/混合版本时静默失去桌面安全约束。
IS_DESKTOP_MODE = (
    os.environ.get("CHP_PI_AI_DESKTOP") == "1"
    or os.environ.get("TOGOSPACE_DESKTOP") == "1"
)

# 改名前的数据目录。新目录不存在时回退到旧目录，
# 避免升级后看起来「数据全没了」（不做自动搬迁，搬错了更难恢复）。
_LEGACY_HOME = os.path.expanduser("~/.togospace")
_NEW_HOME = os.path.expanduser("~/.chp-pi-ai")


def _resolve_packaged_home() -> str:
    """选择打包模式下的用户数据目录：新目录优先，否则兼容旧目录。"""
    if os.path.isdir(_NEW_HOME) or not os.path.isdir(_LEGACY_HOME):
        return _NEW_HOME
    return _LEGACY_HOME


def _resolve_assets_dir() -> str:
    """定位静态资源目录。

    PyInstaller 6 onedir 下 ``_MEIPASS`` 指向 ``_internal``，datas 声明的 ``assets/``
    会落在 ``_internal/assets``；部分打包形态会把资源放在可执行文件同级。这里按优先级
    依次探测，避免打包结构差异导致后端启动即找不到 preset / migrate。
    """
    if not _IS_FROZEN:
        return os.path.abspath(os.path.join(_ROOT, "assets"))

    exe_dir = os.path.dirname(os.path.abspath(sys.executable))
    candidates = [
        os.path.join(_MEIPASS, "assets"),
        os.path.join(exe_dir, "assets"),
        os.path.join(exe_dir, "_internal", "assets"),
    ]
    for candidate in candidates:
        if os.path.isdir(candidate):
            return candidate
    return candidates[0]

STORAGE_ROOT: str
ASSETS_DIR: str
DATA_DIR: str
LOGS_DIR: str
WORKSPACE_ROOT: str
CONFIG_DIR: str
PRESET_DIR: str

if _IS_FROZEN:
    STORAGE_ROOT = _resolve_packaged_home()
else:
    STORAGE_ROOT = os.path.abspath(os.path.join(_ROOT, "dev_storage_root"))
ASSETS_DIR = _resolve_assets_dir()

# 环境变量优先级最高（用于 Docker 等场景）
_ENV_STORAGE_ROOT = os.environ.get("STORAGE_ROOT")
if _ENV_STORAGE_ROOT:
    STORAGE_ROOT = _ENV_STORAGE_ROOT
DATA_DIR = os.path.join(STORAGE_ROOT, "data")
LOGS_DIR = os.path.join(STORAGE_ROOT, "logs", "backend")
WORKSPACE_ROOT = os.path.join(STORAGE_ROOT, "workspace")
BUILTIN_SKILLS_DIR = os.path.join(ASSETS_DIR, "skills")
USER_SKILLS_DIR = os.path.join(STORAGE_ROOT, "skills")
CONFIG_DIR = STORAGE_ROOT
PRESET_DIR = os.path.abspath(os.environ.get("TEAMAGENT_PRESET_DIR") or os.path.join(ASSETS_DIR, "preset"))


# Pi Runtime 在打包产物中的相对位置：与 assets 同级，便于桌面与 Docker 复用同一套布局。
_PI_RUNTIME_DIR_NAME = "pi-runtime"


def _resolve_pi_runtime_dir() -> str:
    """定位 pi-runtime 产物目录（含 dist/ 与生产 node_modules）。

    源码模式直接用仓库里的 ``pi-runtime/``；打包模式按与 ``assets`` 相同的探测
    策略，先 ``_MEIPASS`` 再可执行文件同级，避开不同 PyInstaller/Tauri 布局差异。
    """
    if not _IS_FROZEN:
        return os.path.abspath(os.path.join(_ROOT, _PI_RUNTIME_DIR_NAME))

    exe_dir = os.path.dirname(os.path.abspath(sys.executable))
    candidates = [
        os.path.join(_MEIPASS, _PI_RUNTIME_DIR_NAME),
        os.path.join(exe_dir, _PI_RUNTIME_DIR_NAME),
        os.path.join(exe_dir, "_internal", _PI_RUNTIME_DIR_NAME),
    ]
    for candidate in candidates:
        if os.path.isdir(candidate):
            return candidate
    return candidates[0]


def get_pi_runtime_entry_path() -> str:
    """返回运行时 Node 入口（``dist/server.js``）。

    只报路径不查存在性：存在性由启动阶段统一校验并给出可操作错误信息。
    """
    return os.path.join(_resolve_pi_runtime_dir(), "dist", "server.js")


def get_pi_runtime_node_binary() -> str | None:
    """解析 Node 可执行文件路径，找不到返回 ``None``。

    优先级：显式配置的环境变量 → 打包内自带 runtime → PATH。打包自带排在前，
    是为了不让用户机器上碰巧存在的旧 Node 改变产品行为（SDK 要求 >= 22.19）。
    """
    explicit = os.environ.get("CHP_PI_AI_NODE_BIN", "").strip()
    if explicit:
        return explicit if os.path.isfile(explicit) else None

    if _IS_FROZEN:
        bundled = os.path.join(_resolve_pi_runtime_dir(), "bin", "node")
        if os.path.isfile(bundled):
            return bundled

    return shutil.which("node")


def get_gtsp_binary_path() -> str:
    """
    根据当前平台返回 gtsp 可执行文件路径。

    支持的平台：
    - macOS (darwin): amd64 / arm64
    """
    system = platform.system().lower()
    machine = platform.machine().lower()

    # 映射架构名称
    arch_map = {
        "x86_64": "amd64",
        "amd64": "amd64",
        "arm64": "arm64",
        "aarch64": "arm64",
    }
    arch = arch_map.get(machine, machine)

    # 构建二进制文件名，Windows 使用 .exe 后缀，其他平台不加后缀
    suffix = ".exe" if system == "windows" else ""
    binary_name = f"gtsp-{system}-{arch}{suffix}"
    binary_path = os.path.join(ASSETS_DIR, "execute", "gtsp", binary_name)

    if not os.path.exists(binary_path):
        raise FileNotFoundError(
            f"gtsp binary not found for current platform: {binary_path}"
        )

    return binary_path


# 容器内使用的 Linux 产物架构名（Docker image inspect 的 .Architecture 取值）
_CONTAINER_ARCH_ALIASES = {
    "x86_64": "amd64",
    "amd64": "amd64",
    "arm64": "arm64",
    "aarch64": "arm64",
}


def normalize_container_arch(arch: str) -> str | None:
    """把 Docker 侧返回的架构名归一到 amd64 / arm64；不支持的架构返回 None。"""
    return _CONTAINER_ARCH_ALIASES.get((arch or "").strip().lower())


def get_gtsp_linux_binary_path(arch: str) -> str:
    """按目标容器架构返回容器内使用的 Linux gtsp 产物路径。

    与 `get_gtsp_binary_path`（宿主自身平台）分开：容器内跑的永远是 Linux 产物，
    与宿主系统无关。产物入库即为 0755，`docker cp` 原样保留权限位，
    因此容器内不需要（也不允许）再做 chmod。

    Args:
        arch: `amd64` / `arm64`（也接受 x86_64 / aarch64 别名）

    Raises:
        ValueError: 架构不受支持
        FileNotFoundError: 对应产物缺失
    """
    normalized = normalize_container_arch(arch)
    if normalized is None:
        raise ValueError(f"unsupported container arch: {arch!r}")

    binary_path = os.path.join(ASSETS_DIR, "execute", "gtsp", f"gtsp-linux-{normalized}")
    if not os.path.exists(binary_path):
        raise FileNotFoundError(
            f"gtsp linux binary not found for arch {normalized}: {binary_path}"
        )

    return binary_path
