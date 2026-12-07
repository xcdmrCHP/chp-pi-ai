import os
from typing import Any, List, Literal, Optional

import appPaths
from constants import DriverType, LlmProtocol, LlmProviderType, ModelInput, ThirdPartyServiceName
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_serializer

# 多语言字段类型
I18nText = dict[str, str]   # e.g. {"zh-CN": "研究员", "en": "Researcher"}
I18nData = dict[str, I18nText]  # e.g. {"display_name": {"zh-CN": "研究员", "en": "Researcher"}}


class DeptNodePreset(BaseModel):
    """递归的部门树节点，对应 config 中 dept_tree 的每个节点（配置文件用）。"""
    dept_name: str = ""
    i18n: "I18nData | None" = None  # 含 dept_name, responsibility 等多语言字段
    responsibility: str = ""
    manager: str
    agents: List[str] = Field(default_factory=list)
    children: List["DeptNodePreset"] = Field(default_factory=list)


DeptNodePreset.model_rebuild()


def _default_workspace_root() -> str:
    if _is_test_env():
        return os.path.abspath(os.path.join(appPaths._ROOT, "test_data", "workspace"))
    return appPaths.WORKSPACE_ROOT


def _is_test_env() -> bool:
    if os.environ.get("TEAMAGENT_ENV") == "test":
        return True
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return True
    return False


def _default_db_path() -> str:
    env_override = os.environ.get("TEAMAGENT_DB_PATH")
    if env_override and env_override.strip():
        return env_override.strip()
    if _is_test_env():
        return "../test_data/data.db"  # 相对路径，由 db.resolve_db_path 解析为 repo/test_data/
    return os.path.join(appPaths.DATA_DIR, "data.db")


def _default_llm_extra_headers() -> dict[str, str]:
    return {"User-Agent": "opencode"}


_LLM_PROVIDER_PARAM_RESERVED_KEYS = {
    "api_key",
    "base_url",
    "cache_control_injection_points",
    "custom_llm_provider",
    "extra_headers",
    "max_tokens",
    "messages",
    "model",
    "stream",
    "temperature",
    "tool_choice",
    "tools",
}


def _validate_llm_extra_params(value: dict[str, Any]) -> dict[str, Any]:
    reserved_keys = sorted(_LLM_PROVIDER_PARAM_RESERVED_KEYS.intersection(value.keys()))
    if reserved_keys:
        raise ValueError(
            "extra_params 包含保留字段，不能覆盖系统请求参数："
            + ", ".join(reserved_keys)
        )
    return value


class AgentPreset(BaseModel):
    """Configuration for an agent in a team, referencing a role template."""
    name: str  # Nickname of the agent in the team
    i18n: I18nData | None = None  # 多语言数据，含 display_name
    role_template: str  # Name of the RoleTemplate to use in config import/export
    model: Optional[str] = None  # 覆盖 RoleTemplate.model
    # Pi-only：配置未显式给 driver 时用 PI；旧值（native/tsp/claude_sdk）由 factory 明确拒绝。
    driver: DriverType = DriverType.PI
    allow_tools: List[str] | None = None
    allow_skills: List[str] | None = None


class TeamRoomPreset(BaseModel):
    """Single room item in team config."""
    id: Optional[int] = None
    name: str = ""
    i18n: I18nData | None = None  # 含 display_name, initial_topic 等多语言字段
    agents: List[str]
    initial_topic: str = ""  # 保留旧格式兼容
    max_rounds: int | None = None
    biz_id: str | None = None
    tags: List[str] = Field(default_factory=list)


class TeamPreset(BaseModel):
    """Canonical team config shape loaded from JSON/DB."""
    uuid: str | None = None  # 团队唯一标识，用于 UUID 去重
    name: str
    i18n: I18nData | None = None  # 多语言数据，含 display_name
    config: dict[str, Any] = Field(default_factory=dict)
    agents: List[AgentPreset] = Field(default_factory=list)
    dept_tree: Optional[DeptNodePreset] = None
    preset_rooms: List[TeamRoomPreset] = Field(default_factory=list)
    auto_start: bool = True  # 导入后是否自动启动（enabled）；False 则以停用状态导入
    is_default: bool = False  # 是否为默认团队（首次访问时优先展示）


class RoleTemplatePreset(BaseModel):
    """Role template definition loaded from config/role_templates/*.json."""
    name: str
    i18n: I18nData | None = None  # 多语言数据，含 display_name
    soul: str = ""
    prompt_file: str = ""


class LlmContextConfig(BaseModel):
    """上下文与压缩策略配置"""
    context_window_tokens: int = 262144
    reserve_output_tokens: int = 16384
    compact_trigger_ratio: float = Field(default=0.85, ge=0.0, le=1.0)
    compact_summary_max_tokens: int = 6144

    def resolve_with_global(self, global_config: "LlmContextConfig") -> "LlmContextConfig":
        """逐字段合并：self（模型级） > global_config（全局） > 默认值。

        判断逻辑：如果 self 的某字段值与默认值不同，说明模型显式设置了该字段，优先使用；
        否则使用全局配置的值。
        """
        default = LlmContextConfig()
        merged = {}
        for field_name in LlmContextConfig.model_fields:
            self_val = getattr(self, field_name)
            global_val = getattr(global_config, field_name)
            default_val = getattr(default, field_name)
            merged[field_name] = self_val if self_val != default_val else global_val
        return LlmContextConfig(**merged)


class LlmModelConfig(BaseModel):
    """单个模型的配置 — 归属于某个提供商。"""
    name: str
    protocol: LlmProtocol
    enabled: bool = True
    input: list[ModelInput] = [ModelInput.TEXT]   # 支持的输入类型（缺省即纯文本）
    temperature: Optional[float] = None
    extra_params: dict[str, Any] = Field(default_factory=dict)
    extra_headers: dict[str, str] = Field(default_factory=dict)
    context_config: Optional[LlmContextConfig] = None

    @model_serializer(mode="wrap")
    def _serialize(self, handler: Any) -> dict[str, Any]:
        data = handler(self)
        # 纯文本模型（input == 默认 ["text"]）不落盘 input key
        if data.get("input") in (None, [ModelInput.TEXT.value]):
            data.pop("input", None)
        cc = data.get("context_config")
        if cc is None or cc == {} or cc == LlmContextConfig().model_dump(mode="json"):
            data.pop("context_config", None)
        return data

    @field_validator("extra_params")
    @classmethod
    def validate_extra_params(cls, value: dict[str, Any] | None) -> dict[str, Any]:
        if value is None:
            return {}
        return _validate_llm_extra_params(value)


class LlmProviderConfig(BaseModel):
    """LLM 提供商配置 — 对应一个 API 服务提供商。"""
    name: str
    type: LlmProviderType
    api_key: str
    enable: bool = True
    urls: dict[str, str] = Field(default_factory=dict)
    models: List[LlmModelConfig] = Field(default_factory=list)

    def find_model(self, model_name: str) -> LlmModelConfig | None:
        """按名称查找模型，未找到返回 None。"""
        return next((m for m in self.models if m.name == model_name), None)


class DefaultModelSlots(BaseModel):
    """全局默认模型槽位。"""
    primary: str = ""
    lite: str = ""
    vision: str = ""
    advanced: str = ""


class AgentContainerConfig(BaseModel):
    """Agent 执行容器：Pi 跑命令与读写文件所在的受控 Docker 环境。

    默认关闭。安全边界全部显式配置，不依赖镜像/守护进程默认值 ——
    默认值随环境变化，而"能不能出网、会不会吃光内存"必须可预期。
    """
    model_config = ConfigDict(extra="ignore")

    enabled: bool = False
    image: str = "ubuntu:24.04"
    # 默认不出网：执行容器通常不需要联网，需要时由使用者显式打开。
    network: str = "none"
    cpus: str = "1"
    memory: str = "2g"
    # 进程数上限：防止 fork 炸弹类命令拖垮宿主。
    pids_limit: int = 256
    # 单条命令的执行上限；命令可能挂住，必须有硬上限。
    exec_timeout_seconds: int = 120
    # 容器内运行用户（`uid:gid`）。
    #
    # 默认 1000:1000（主流镜像都有这个普通用户）。留空 = 镜像默认，实测 ubuntu 镜像就是
    # root，而 root 往挂载目录写文件会让宿主上的文件属主变成 root —— 用户随后连自己
    # 的产物都删不掉（真实踩到）。若所用镜像没有该 uid，改为镜像内的实际用户或留空。
    user: str = "1000:1000"

    def model_post_init(self, __context: Any) -> None:
        # 网络模式是安全边界的一部分，非法值必须在启动期暴露而不是运行时才失败。
        if self.network not in ("none", "bridge", "host"):
            raise ValueError(f"agent_container.network 只支持 none/bridge/host，当前为 {self.network}")


class PiRuntimeConfig(BaseModel):
    """Pi Runtime（Node 进程）的启用开关与模型选择。

    默认关闭：开启前需要 pi-runtime 已构建（源码模式）或随包分发（打包模式）。
    模型模式默认 fake，避免未配置凭据时把"启动成功"误认为"已能真实调用模型"。
    """
    model_config = ConfigDict(extra="ignore")

    enabled: bool = False
    model_mode: Literal["fake", "real"] = "fake"
    provider: str = "anthropic"
    model: str = ""
    # 形如 "ae-commandcode/deepseek-v4.1-flash"：给出时从 models_file 解析 Provider 与模型，
    # 密钥保存在 models_file 里，不用复制进 setting.json。
    model_ref: str = ""
    # Pi 的模型清单路径；为空表示用 ~/.pi/agent/models.json。
    models_file: str = ""
    # 直连配置：不使用 model_ref 时可用，适合临时验证。
    base_url: str = ""
    api_key: str = ""
    api: str = "openai-completions"

    def model_post_init(self, __context: Any) -> None:
        # real 模式必须能定位到具体模型：model_ref 与 model 至少给一个，
        # 否则运行记录与实际使用的模型会不一致（"默认模型"是最难排查的一类失真）。
        if self.model_mode != "real":
            return
        if not self.model_ref.strip() and not self.model.strip():
            raise ValueError(
                "pi_runtime.model_mode=real 时必须指定 pi_runtime.model_ref（provider/model）或 pi_runtime.model"
            )


class DemoModeConfig(BaseModel):
    enabled: bool = False
    freeze_data: bool = True
    hide_sensitive_info: bool = True

    @property
    def read_only(self) -> bool:
        return self.enabled and self.freeze_data

    @property
    def hide_sensitive(self) -> bool:
        return self.enabled and self.hide_sensitive_info


class AuthConfig(BaseModel):
    """鉴权配置。"""
    enabled: bool = False
    token: str = ""


class DeepSeekThirdPartyServiceConfig(BaseModel):
    """DeepSeek 三方服务配置。"""
    enabled: bool = False
    api_key: str = ""


class XiaomiMiMoThirdPartyServiceConfig(BaseModel):
    """Xiaomi MiMo 三方服务配置。"""
    enabled: bool = False
    api_key: str = ""


class DefaultServiceConfig(BaseModel):
    """各能力的默认三方服务配置。"""
    search: ThirdPartyServiceName = ThirdPartyServiceName.DEEPSEEK


class ThirdPartyServicesConfig(BaseModel):
    """三方服务集成配置。"""
    default_service: DefaultServiceConfig = Field(default_factory=DefaultServiceConfig)
    deepseek: DeepSeekThirdPartyServiceConfig = Field(default_factory=DeepSeekThirdPartyServiceConfig)
    xiaomi_mimo: XiaomiMiMoThirdPartyServiceConfig = Field(default_factory=XiaomiMiMoThirdPartyServiceConfig)


class DevConfig(BaseModel):
    """开发配置，用于调试和测试。"""
    model_config = ConfigDict(extra="ignore")

    latest_release: str = ""  # 手动指定最新版本号，用于测试自动升级 UI；为空时走 GitHub API


class IntegrationConflictConfig(BaseModel):
    """冲突解决策略：AI 自动解决 + 人工兜底。

    全部可配置：是否允许 AI 解决、用哪个模型、失败时是否回退人工。
    **安全默认是关闭**（enabled=False）：自动改写冲突文件风险最高，必须由使用者显式打开，
    并且即使打开，失败或超次数仍回退人工，绝不强行提交一个来路不明的合并结果。
    """
    model_config = ConfigDict(extra="ignore")

    # 是否允许 AI 自动解决合并冲突；默认关闭。
    enabled: bool = False
    # 解冲突用的模型引用（provider/model）。留空表示复用 default_models.primary。
    model: str = ""
    # 单次冲突最多让 AI 尝试几轮；超过即回退人工，避免无限重试。
    max_attempts: int = 2
    # AI 仍未干净解决时是否回退到「暂停保留现场」。关闭则整批失败（但不回滚已合并的仓库）。
    fallback_to_manual: bool = True


class IntegrationConfig(BaseModel):
    """本地集成策略（批次 3-C）。所有阈值与开关都可配置，不写死在代码里。

    默认关闭：集成会改动仓库分支，必须由使用者显式开启；`push` 无论怎么配都不会自动执行，
    远程推送始终需要单独授权。
    """
    model_config = ConfigDict(extra="ignore")

    # 是否允许通过接口触发本地集成；默认关闭。
    enabled: bool = False
    # 集成目标分支模板；支持 {project}/{repo}/{timestamp} 占位。默认每次集成一个分支。
    target_branch_template: str = "integration/{project}/{timestamp}"
    # 集成基线分支覆盖；留空表示用每个仓库自己的 default_branch。
    base_branch: str = ""
    # 集成成功后是否清理任务 worktree（默认清理；失败保留）。
    cleanup_worktree_after_success: bool = True
    # 集成前是否额外打一个备份分支 chp/integration-backup-<timestamp>（默认打，回滚双保险）。
    create_backup_branch: bool = True
    # 冲突解决策略。
    conflict: IntegrationConflictConfig = Field(default_factory=IntegrationConflictConfig)

    def model_post_init(self, __context: Any) -> None:
        # 模板必须包含 {timestamp}，否则多次集成会写进同一个分支、互相覆盖。
        if "{timestamp}" not in self.target_branch_template:
            raise ValueError("integration.target_branch_template 必须包含 {timestamp} 占位")
        if self.conflict.max_attempts < 0:
            raise ValueError("integration.conflict.max_attempts 不能为负")


class SettingConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    version: str = "v3"
    language: str = "zh-CN"  # 界面语言，默认中文
    development_mode: bool = False  # 前端开发模式开关，影响错误提示等交互行为
    demo_mode: DemoModeConfig = Field(default_factory=DemoModeConfig)
    auth: AuthConfig = Field(default_factory=AuthConfig)
    third_party_services: ThirdPartyServicesConfig = Field(default_factory=ThirdPartyServicesConfig)
    llm_providers: List[LlmProviderConfig] = Field(default_factory=list)
    default_models: DefaultModelSlots = Field(default_factory=DefaultModelSlots)
    context_config: LlmContextConfig = Field(default_factory=LlmContextConfig)
    default_room_max_rounds: int = 100
    # Pi Runtime 开关与模型；默认关闭，开启前需确认运行时产物可用。
    pi_runtime: PiRuntimeConfig = Field(default_factory=PiRuntimeConfig)
    # Agent 执行容器（Pi 的命令执行与文件读写落在这里）；默认关闭。
    agent_container: AgentContainerConfig = Field(default_factory=AgentContainerConfig)
    # 本地集成策略（批次 3-C）；默认关闭，开启前需确认仓库与分支策略。
    integration: IntegrationConfig = Field(default_factory=IntegrationConfig)
    db_path: str = Field(default_factory=_default_db_path)
    workspace_root: str | None = Field(default_factory=_default_workspace_root)
    bind_host: str = "0.0.0.0"  # HTTP 服务绑定地址
    bind_port: int = 8180       # HTTP 服务绑定端口
    auto_check_update: bool = True  # 启动时自动检查更新
    auto_vision_fallback: bool = True  # 主模型不支持视觉时，自动调用视觉模型识别图片（默认开启）
    dev: DevConfig = Field(default_factory=DevConfig)

    def model_post_init(self, __context: Any) -> None:
        if not self.db_path.strip():
            self.db_path = _default_db_path()
        if self.workspace_root is None:
            raise ValueError("workspace_root 不允许为 null")

    @property
    def is_llm_configured(self) -> bool:
        """是否已配置可用的 LLM 服务（至少有一个启用且有模型的提供商）。"""
        for provider in self.llm_providers:
            if provider.enable and any(m.enabled for m in provider.models):
                return True
        return False

    def find_provider(self, provider_name: str) -> LlmProviderConfig | None:
        """按名称查找服务商，未找到返回 None。"""
        return next((p for p in self.llm_providers if p.name == provider_name), None)

    def get_slot_model_name(self, slot_name: str) -> str:
        """按槽位名获取对应的 model@provider 字符串。

        Returns:
            model@provider 格式的字符串，槽位未配置则返回空字符串。
        """
        slot_map = {
            "primary": self.default_models.primary,
            "lite": self.default_models.lite,
            "vision": self.default_models.vision,
            "advanced": self.default_models.advanced,
        }
        return slot_map.get(slot_name, "")

    def get_default_team_workdir(self, team_name: str) -> str:
        return os.path.join(self.workspace_root, team_name)


class AppConfig(BaseModel):
    setting: SettingConfig = Field(default_factory=SettingConfig)
    role_templates_preset: List[RoleTemplatePreset] = Field(default_factory=list)
    teams_preset: List[TeamPreset] = Field(default_factory=list)
