import re
from enum import Enum, auto
from typing import Any, Literal, Optional, Union, get_args
from typing_extensions import Self


class EnhanceEnum(Enum):
    @classmethod
    def _normalize_token(cls, value: str) -> str:
        return re.sub(r"[^a-z0-9]+", "_", value.strip().lower()).strip("_")

    @classmethod
    def value_of(cls, value: Optional[Union[int, str]]) -> Self | None:
        if value is None:
            return None

        if isinstance(value, cls):
            return value

        try:
            return cls(value)
        except (TypeError, ValueError):
            pass

        if isinstance(value, str):
            normalized = cls._normalize_token(value)
            for member in cls:
                if cls._normalize_token(member.name) == normalized:
                    return member
                if isinstance(member.value, str) and cls._normalize_token(member.value) == normalized:
                    return member
        return None

    @classmethod
    def _missing_(cls, value: Any) -> Self | None:
        """支持字符串大小写不敏感匹配。

        匹配顺序：
        1. 枚举 name（例如 "GROUP" -> RoomType.GROUP）
        2. 字符串 value（例如 "native" -> DriverType.NATIVE）
        """
        if isinstance(value, str):
            normalized = cls._normalize_token(value)
            for member in cls:
                if cls._normalize_token(member.name) == normalized:
                    return member
                if isinstance(member.value, str) and cls._normalize_token(member.value) == normalized:
                    return member
        return None

    def __repr__(self) -> str:
        return '[' + self.name + ']'


class OpenaiApiRole(EnhanceEnum):
    # OpenAI 协议要求 role 使用固定小写字符串，不使用 auto()。
    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"


# LLM 上游请求头：标识本次请求所属的 agent session（生成规则见 util/sessionUtil.py）。
LLM_SESSION_HEADER = "X-Session-Id"


# Tauri 桌面外壳的页面源（跨源访问后端时需要显式放行）。浏览器形态同源，不受影响。
DESKTOP_ALLOWED_ORIGINS = (
    "tauri://localhost",          # macOS / Linux Tauri v2 自定义协议
    "http://tauri.localhost",     # Windows Tauri v2
    "https://tauri.localhost",
)

# 仅 development_mode 下放行：`tauri dev` 窗口加载 Vite devUrl，与后端端口不同源。
DEVELOPMENT_ALLOWED_ORIGINS = (
    "http://localhost:8181",
    "http://127.0.0.1:8181",
)


class LlmProtocol(EnhanceEnum):
    """LLM 协议类型 — value 用于 URL 查找等字符串场景，不使用 auto()。"""
    OPENAI = "openai"
    ANTHROPIC = "anthropic"


class ModelInput(EnhanceEnum):
    """模型支持的输入类型（多模态能力）— 配置字段，不使用 auto()。"""
    TEXT = "text"     # 文本（基线能力，所有模型默认支持）
    IMAGE = "image"   # 图片/视觉（可读图）
    AUDIO = "audio"   # 音频
    VIDEO = "video"   # 视频（预留）


class LlmProviderType(EnhanceEnum):
    """LLM 提供商类型（公司/服务名） — value 用于 preset URL 查找，不使用 auto()。"""
    ALIYUN = "aliyun"
    ALIYUN_CODING = "aliyun_coding"
    VOLCENGINE_CODING = "volcengine_coding"
    OPENAI = "openai"
    DEEPSEEK = "deepseek"
    MIMO = "mimo"
    MIMO_TOKEN_PLAN = "mimo_token_plan"
    OPENCODE_GO = "opencode_go"
    ANTHROPIC = "anthropic"
    GOOGLE = "google"
    GT_AI_GATEWAY = "gt_ai_gateway"
    OTHER = "other"


class MessageBusTopic(EnhanceEnum):
    ROOM_MSG_ADDED = auto()            # 消息插入 store 时（含 pending）；payload: gt_room(GtRoom), gt_message(GtCoreRoomMessage)
    ROOM_MSG_CHANGED = auto()          # 消息状态变化（升级为 immediately 或被消费分配 seq）；payload: gt_room(GtRoom), gt_message(GtCoreRoomMessage)
    ROOM_STATUS_CHANGED = auto()       # 房间状态/发言人变更；payload: gt_room(GtRoom), state(RoomState), current_turn_agent_id(int|None), need_scheduling(bool)
    ROOM_ADDED = auto()                # 新房间创建（按需建控制房间）；payload: gt_room(GtRoom), team_id(int)
    AGENT_STATUS_CHANGED = auto()      # Agent 忙闲状态变更；payload: gt_agent(GtAgent), status(AgentStatus)
    AGENT_CONTAINER_STATE_CHANGED = auto()  # Agent 执行环境变更；payload: gt_agent(GtAgent), exec_env(str), current_container_id(str|None), container_name(str|None)
    AGENT_ACTIVITY_CHANGED = auto()    # Agent 活动记录变更；payload: event, data
    AGENT_MEMORY_CHANGED = auto()      # Agent 长期记忆变更（新建/更新/归档）；payload: team_id(int), agent_id(int), action(str: created|updated), memory_id(int)
    AGENT_CONTEXT_USAGE_CHANGED = auto()  # Agent 上下文用量变化；payload: team_id(int), agent_id(int), context_usage(dict)
    SCHEDULE_STATE_CHANGED = auto()    # 调度闸门状态变更；payload: schedule_state(str)
    TEAM_RELOADED = auto()             # Team 热更新完成；payload: team_id(int)
    TASK_CREATED = auto()              # 协作任务创建；payload: task(GtAgentTask)
    TASK_CHANGED = auto()              # 协作任务状态变更；payload: task(GtAgentTask), old_status(str)
    TASK_EVENT_APPENDED = auto()       # 任务事件追加（创建/流转/评论/系统推进）；payload: team_id(int), task(GtAgentTask), task_event(dict)
    RUN_EVENTS_COMMITTED = auto()      # 运行事件批量落库提交完成；payload: run_id(str), written(int), through_seq(int)
    RUN_STATE_CHANGED = auto()         # 运行账本状态变更（终态/核查解除）；payload: run_id(str), job_id(int)


class RoomType(EnhanceEnum):
    PRIVATE = auto()  # 1v1 单聊模式 (Human + Agent)
    GROUP = auto()    # 多 Agent 自治群聊模式


class SpecialAgent(EnhanceEnum):
    SYSTEM = -2    # 系统消息发送者
    OPERATOR = -1  # 人类操作者虚拟身份


class RoomState(EnhanceEnum):
    INIT = auto()        # 房间初始化态：不推送事件，不持久化
    SCHEDULING = auto()  # 房间正在调度，有事件待处理
    IDLE = auto()        # 房间空闲，无更多事件


class AgentStatus(EnhanceEnum):
    ACTIVE = auto()
    IDLE   = auto()
    FAILED = auto()  # 任务执行失败
    CLOSED = auto()  # 实例被回收（重载或卸载）


class ServiceStatus(EnhanceEnum):
    """服务（进程级）生命周期状态，由 serviceUtil 注解统一维护。"""
    Idle = auto()      # 未启动
    Starting = auto()  # 启动中
    Running = auto()   # 已启动
    Stopping = auto()  # 停止中
    Stopped = auto()   # 已停止（曾启动后停止）
    Error = auto()     # 启动失败


class EmployStatus(EnhanceEnum):
    ON_BOARD = auto()   # 在职，挂载在某部门
    OFF_BOARD = auto()  # 休闲，已从部门移除


class DriverType(EnhanceEnum):
    # 对外 API/配置约定使用固定小写字符串，不使用 auto()。
    #
    # Pi-only：本平台只保留一个 AI 执行引擎。历史上并存过 native / claude_sdk / tsp 三套
    # 驱动，各自维护推理循环与工具桥，重复实现且行为分叉；这三套已删除，
    # 存量记录由 `assets/migrate/0022_unify_agent_driver_to_pi.sql` 归一到 PI。
    #
    # 保留枚举而不是直接删掉类型：数据库与前端历史值仍需要一个可解析的入口，
    # 传旧值时由 factory 明确拒绝，而不是静默回退到某个默认驱动。
    PI = "pi"                   # Pi Agent Runtime 驱动（唯一选项）


class RoleTemplateType(EnhanceEnum):
    # 角色模板类型是对外字段约定，保存小写字符串，不使用 auto()。
    # 保留 "system" / "user" 两个固定值。
    SYSTEM = "system"   # 启动时从配置导入
    USER = "user"       # 运行时由后台创建


class ToolCategory(EnhanceEnum):
    ADMIN = auto()    # 团队管理工具
    BASIC = auto()    # 群聊协作基础工具
    READ = auto()     # 通用只读查询工具
    WRITE = auto()    # 通用写入类工具
    EXECUTE = auto()  # 通用执行/控制类工具

    @classmethod
    def from_spec(cls, spec: str) -> "ToolCategory | None":
        """解析 'Category:Xxx' 格式的类别规格字符串，返回对应的 ToolCategory。"""
        prefix, sep, category_name = spec.partition(":")
        if sep != ":" or prefix.strip().lower() != "category":
            return None
        return cls.value_of(category_name)


class ThirdPartyServiceName(EnhanceEnum):
    """三方搜索服务名称枚举。"""
    DEEPSEEK = "deepseek"
    XIAOMI_MIMO = "xiaomi_mimo"


class SystemConfigKey(EnhanceEnum):
    """系统配置项的 key 枚举。"""
    # DB 中 key 字段是稳定字符串，不使用 auto()。
    WORKING_DIRECTORY = "working_directory"  # 系统级别工作目录


class AgentHistoryTag(EnhanceEnum):
    ROOM_TURN_BEGIN = auto()
    ROOM_TURN_FINISH = auto()
    COMPACT_SUMMARY = auto()
    SELF_INTERRUPT = auto()  # 该 TOOL/INIT 条目由自中断工具产生，重启后自动标记为成功


class AgentHistoryStatus(EnhanceEnum):
    INIT = auto()
    SUCCESS = auto()
    FAILED = auto()
    CANCELLED = auto()


class AgentActivityType(EnhanceEnum):
    LLM_INFER = auto()
    TOOL_CALL = auto()
    COMPACT = auto()
    AGENT_STATE = auto()
    REASONING = auto()      # 思考内容（reasoning_content）
    CHAT_REPLY = auto()     # 直接发言（有 content 但无 tool_calls）
    MESSAGE_RECEIVED = auto()  # 收到房间消息
    TASK_RECEIVED = auto()     # 收到协作任务提醒


class AgentActivityStatus(EnhanceEnum):
    STARTED = auto()
    SUCCEEDED = auto()
    FAILED = auto()
    CANCELLED = auto()


class InferRequestStateType(EnhanceEnum):
    RETRY_SCHEDULED = auto()
    RETRYING = auto()


class LlmErrorCategory(EnhanceEnum):
    CONTEXT_WINDOW  = auto()  # 上下文超长（确定性失败）
    AUTH_ERROR      = auto()  # 认证失败
    INVALID_REQUEST = auto()  # 请求参数有误
    CONTENT_POLICY  = auto()  # 内容策略违规
    RATE_LIMITED    = auto()  # 限流
    SERVER_ERROR    = auto()  # 服务端 5xx
    NETWORK_ERROR   = auto()  # 连接/超时
    UNKNOWN         = auto()  # 未分类


class TaskStatus(EnhanceEnum):
    """协作任务状态枚举。"""
    TODO        = "TODO"
    PENDING     = "PENDING"
    IN_PROGRESS = "IN_PROGRESS"
    ON_HOLD     = "ON_HOLD"
    REVIEWING   = "REVIEWING"
    DONE        = "DONE"
    CANCELLED   = "CANCELLED"


class TaskPriority(EnhanceEnum):
    """协作任务优先级枚举。"""
    HIGH   = "HIGH"
    NORMAL = "NORMAL"
    LOW    = "LOW"


# `update_task(clear_fields=[...])` 可清除字段的**唯一事实源**（#181）。
#
# 为什么是「Literal → frozenset」这个方向：工具层签名要给模型看到 `enum: ["reviewer_id"]`
# 这类声明，只能写成字面量类型；服务层运行时校验要一个可迭代集合。若反向
# （`Literal[*ALLOWED]`）则类型检查器与运行时不接受解包 frozenset，实测不通（#181 已试）。
# 因此这里先声明 `ClearField`，再由它派生集合 —— 扩白名单只改一处。
ClearField = Literal["reviewer_id"]
ALLOWED_CLEAR_FIELDS: frozenset[str] = frozenset(get_args(ClearField))


# 面向 Agent 呈现任务事件时的**单条内容**截断长度（Operator 2026-10-26 定调）：
# 所有「注入 / 展示」事件内容的路径（任务通知注入、get_task_detail、list_task_events，
# 以及由事件派生的 last_note / current_block_reason）都按此长度截断，超出部分丢弃并加省略标记；
# 唯一例外是 get_task_event（按事件 id 取单条），返回完整原文。
EVENT_CONTENT_MAX_CHARS = 100

# 事件内容被截断时统一追加的省略标记（全仓单一口径，勿各写一套）。
EVENT_TRUNCATED_SUFFIX = "…(已截断)"



class MemoryStarLevel(EnhanceEnum):
    """长期记忆星标级别。

    对外字段约定：保留固定小写字符串 value，不使用 auto()。

    注意口径差异（勿混用）：
    - **DB 与 JSON**：`EnumField.db_value()` 存的是枚举 **name**（NONE/TITLE/SUMMARY），
      `jsonUtil.json_dump` 遇到 Enum 也输出 **name** —— 所以落库值、工具返回值、
      HTTP 接口返回的 `star_level` 全是**大写**，前端与测试断言必须按大写比较。
    - **模板**：`system_prompt.j2` 里读 `mem.star_level.value`，拿到的是这里的**小写** value。
    """
    NONE    = "none"     # 普通记忆，不进入 System Prompt
    TITLE   = "title"    # 标题级星标：Agent 始终知道主题与 ID 存在
    SUMMARY = "summary"  # 概要级星标：ID、标题与核心结论始终浮现在提示词中


class MemoryStatus(EnhanceEnum):
    """长期记忆状态（DB / JSON 口径同为枚举 name：ACTIVE / ARCHIVED）。"""
    ACTIVE   = "active"    # 活跃：参与列表、检索与星标快照
    ARCHIVED = "archived"  # 已归档：自动剥离星标，不参与检索；仅按 ID 读取或前端查阅


# ---- 长期记忆校验与配额（集中在此，调整无需迁移表结构）----

# 标题上限：单行主题标题（去首尾空白后非空、不含换行）
MEMORY_TITLE_MAX_CHARS = 80
# 概要上限：单句结论概要（去首尾空白后非空、不含换行）——
# 面向 AI 的目标水位，写进提示词 / 工具说明；实际落库还允许加下面的存储宽限。
MEMORY_SUMMARY_MAX_CHARS = 100
# 概要存储宽限：AI 对长度感知不强，允许超出上述上限不超过该值仍可落库
MEMORY_SUMMARY_GRACE_CHARS = 20
# 正文上限：完整可执行正文（面向 AI 的上限，写进提示词 / 工具说明）
MEMORY_CONTENT_MAX_CHARS = 1000
# 正文存储宽限：AI 对长度感知不强，允许超出上述上限不超过该值仍可落库
MEMORY_CONTENT_GRACE_CHARS = 100
# 标签数量上限
MEMORY_TAGS_MAX_COUNT = 5
# 单个标签长度上限
MEMORY_TAG_MAX_CHARS = 24
# 单 Agent 活跃星标总上限（TITLE + SUMMARY）
MEMORY_STAR_TOTAL_LIMIT = 12
# 其中 SUMMARY 级星标上限
MEMORY_STAR_SUMMARY_LIMIT = 6

# `memory_search` 的 limit 边界（防止 Agent 传入极端值把整库拉出来）
MEMORY_SEARCH_LIMIT_MIN = 1
MEMORY_SEARCH_LIMIT_MAX = 20
MEMORY_SEARCH_LIMIT_DEFAULT = 5

# `extract_snippet` 命中窗口：命中关键词前 / 后各截取的字符数
MEMORY_SNIPPET_PREFIX_CHARS = 40
MEMORY_SNIPPET_SUFFIX_CHARS = 80
# 片段被截断时首尾追加的省略号
MEMORY_SNIPPET_ELLIPSIS = "…"

# 多关键词检索字段权重（title / tags / summary / content）
MEMORY_SEARCH_WEIGHT_TITLE = 4
MEMORY_SEARCH_WEIGHT_TAGS = 3
MEMORY_SEARCH_WEIGHT_SUMMARY = 2
MEMORY_SEARCH_WEIGHT_CONTENT = 1


class ScheduleJobType(EnhanceEnum):
    """Agent 调度任务类型枚举。

    注意与协作任务（`GtAgentTask` / `TaskStatus`）区分：本枚举描述的是
    scheduler 投递给 Agent 的**执行单元**，不是协作任务本体。
    TODO_TASK 指「由协作任务驱动的调度任务」，值名保留历史叫法（Operator 11-03 决定）。
    """
    ROOM_MESSAGE = auto()
    TODO_TASK = auto()  # 协作任务驱动（Agent 间结构化任务）


class ScheduleJobStatus(EnhanceEnum):
    """Agent 调度任务状态枚举。"""
    PENDING = auto()      # 待处理
    RUNNING = auto()      # 正在处理
    COMPLETED = auto()    # 已完成
    FAILED = auto()       # 失败
    CANCELLED = auto()    # 被人工停止


class PiSessionScopeType(EnhanceEnum):
    """Pi 会话的业务作用域类型（迁移 0023）。

    分三种而不是"一个 Agent 一个会话"：房间轮次与协作任务的上下文不应互相污染，
    但 Agent 级作用域在第一阶段仍保留，使拆分前后的行为可以对照。
    """
    AGENT = auto()  # 第一阶段房间轮次复用：按 Agent 的长期会话
    TASK  = auto()  # 任务级：同一任务的重试复用，不同任务隔离
    ROOM  = auto()  # 第二阶段：按房间隔离（scope_id 存 rooms.uuid）


class PiSessionStatus(EnhanceEnum):
    """Pi 会话记录状态。

    CANDIDATE 专给 fork 用：候选会话不得占用"同一作用域唯一 ACTIVE"的位置，
    否则两个实验分支无法并存，也没法在不影响主线的前提下对比结果。
    """
    ACTIVE    = auto()  # 使用中；同一作用域只允许一条
    CANDIDATE = auto()  # 实验分支，尚未提升
    ARCHIVED  = auto()  # 已换代或被替换，保留供审计
    CORRUPTED = auto()  # 会话文件缺失/损坏，禁用而不是静默重建


class TaskAttemptStatus(EnhanceEnum):
    """协作任务一次业务尝试的结论（与 Run 状态分开记）。"""
    RUNNING              = auto()
    SUCCEEDED            = auto()
    FAILED               = auto()
    CANCELLED            = auto()  # 用户主动叫停，不计入连续失败
    NEEDS_RECONCILIATION = auto()  # 外部副作用未知，必须人工核查


class ReconciliationResolution(EnhanceEnum):
    """人工核查待核查运行后的处置方式。"""
    NO_EFFECT_RETRY = auto()        # 确认未产生外部副作用，允许重跑
    EFFECT_CONFIRMED_DONE = auto()  # 确认副作用已生效，任务就此结束


class TaskRunStatus(EnhanceEnum):
    """一次 Pi 运行的结束状态；名字与运行时返回的 status 一一对应。"""
    QUEUED               = auto()
    CLAIMED              = auto()
    RUNNING              = auto()
    SETTLING             = auto()
    SUCCEEDED            = auto()
    FAILED               = auto()
    CANCELLED            = auto()
    NEEDS_RECONCILIATION = auto()


# 待核查解除请求不满足当前运行状态时使用；防止误把普通运行静默标记为已核查。
ERROR_RECONCILIATION_NOT_RESOLVABLE = "reconciliation_not_resolvable"
# 待核查解除请求与账本实际状态不一致（run_id 或 Pi 代次已过期）时使用；防止把新的一轮
# 运行误当成旧的那轮解除。事务内校验失败即整体回滚，零写入。
ERROR_RECONCILIATION_STALE_RUN = "reconciliation_stale_run"
# 运行账本不可读/不可写：无法确认待核查状态或无法登记运行事实。这不是业务结论，
# 而是"无法判断"，处置一律是停止自动执行（消费层把 job 记失败）。
ERROR_PI_RUN_LEDGER_UNAVAILABLE = "pi_run_ledger_unavailable"

# 任务状态流转的调用契约：Pi 必须带自己看到的状态版本，否则拒绝并要求先读任务。
ERROR_TASK_STATUS_VERSION_REQUIRED = "task_status_version_required"
# 调用方看到的版本已被其它流转推进：拒绝而不是把旧请求降级成评论。
ERROR_TASK_STATUS_VERSION_CONFLICT = "task_status_version_conflict"
# 同一效果键对应了不同的状态转换，说明身份计算有问题，必须暴露。
ERROR_TASK_EFFECT_CONFLICT = "task_effect_conflict"
# 该任务存在不可判定的效果（在途或 UNKNOWN）：停止自动状态变更。
ERROR_TASK_EFFECT_UNKNOWN = "task_effect_unknown"
# 效果账本不可读：无法判断是否已有副作用，按阻断处理。
ERROR_TASK_EFFECT_LEDGER_UNAVAILABLE = "task_effect_ledger_unavailable"
# 人类操作者在 Web 上审批时，任务必须处于待审查状态；其它状态不允许借审批改状态。
ERROR_TASK_NOT_IN_REVIEW = "task_not_in_review"
# 任务不存在（HTTP 层与审批共用）。
ERROR_TASK_NOT_FOUND = "task_not_found"


class EffectStatus(EnhanceEnum):
    """工具/任务副作用的落库状态。

    UNKNOWN 是独立状态而不是"失败"：超时后可能已经生效，当成失败重试就会重复
    执行外部动作（重复发消息、重复部署）。它必须阻塞自动重试。
    """
    PENDING   = auto()  # 意图已落库，尚未执行完
    SUCCEEDED = auto()
    FAILED    = auto()  # 确认失败且未生效
    UNKNOWN   = auto()  # 结果不可确认，需人工核对


class WorktreeStatus(EnhanceEnum):
    """任务 Worktree 的生命周期状态（迁移 0028）。

    ACTIVE 表示目录可用；REMOVED 表示已显式清理（保留行以便追溯分支与路径）；
    FAILED 表示创建失败，需要人工介入，避免下次误以为可以直接复用。
    """
    ACTIVE  = auto()
    REMOVED = auto()
    FAILED  = auto()


class TurnStepResult(EnhanceEnum):
    """Turn 内部单步推进结果枚举。"""
    TURN_DONE = auto()                      # finish 类工具执行成功，turn 结束
    TOOL_EXECUTE_SUCCESS = auto()           # 非 finish 工具执行成功，turn 继续推进
    TOOL_EXECUTE_FAILED_FINISH = auto()     # finish 类工具执行失败
    LLM_OUTPUT_ERROR = auto()               # 模型输出格式异常（如将 tool call 写入 content 字段）
    LLM_OUTPUT_NO_ACTION = auto()           # 模型输出纯文本，无工具调用
    LLM_OUTPUT_TOOL_CALLS = auto()          # 模型生成了 tool_calls，待执行


class ScheduleState(EnhanceEnum):
    """调度闸门状态。"""
    STOPPED = auto()    # 调度未开启或已显式停止
    BLOCKED = auto()    # 前置条件不满足（如未配置 LLM）
    RUNNING = auto()    # 允许房间激活、创建 task、启动 consumer


class ExecEnv(EnhanceEnum):
    """Agent 当前执行环境。

    只存在于 Driver 内存，不落库：后端重启后一律回到宿主（外部容器无法可靠恢复，
    避免出现「DB 说在容器、实际不在」）。对外字段约定使用固定小写字符串。
    """
    HOST = "host"
    CONTAINER = "container"


# ─────────────────────────────────────────────────────────────────────────────
# Docker 容器化 Agent 沙箱 —— 运行参数（本版不支持用户配置，全部硬编码）
# 设计依据：.docs/design/2026-10-31-docker-agent-sandbox/step2_technical.md §3.1
# ─────────────────────────────────────────────────────────────────────────────

class ContainerArch(EnhanceEnum):
    """容器镜像架构（决定注入哪份 Linux gtsp 产物）。

    只保留 Docker 实际会返回并支持的两种；`x86_64` / `aarch64` 等别名由
    `appPaths.normalize_container_arch` 在进入本枚举前归一化。
    """
    AMD64 = "amd64"
    ARM64 = "arm64"


class ContainerState(EnhanceEnum):
    """容器状态。

    对外字段约定：保存固定小写字符串，不使用 auto() —— 前端与工具返回值直接
    展示这些值，改动会破坏协议。

    前七个直接透传 Docker inspect 的 `State.Status` 原值，不做归一化；
    `MISSING` / `UNKNOWN` 是本系统补的哨兵值，用于「查不到」和「查失败」两种情形。
    """
    CREATED = "created"
    RUNNING = "running"
    EXITED = "exited"
    PAUSED = "paused"
    RESTARTING = "restarting"
    REMOVING = "removing"
    DEAD = "dead"
    MISSING = "missing"   # 容器不存在（外部删除 / 预记录尚未真正创建）
    UNKNOWN = "unknown"   # inspect 本身失败（Docker 不可用、超时等），不能据此判定容器已丢


# 自建容器默认镜像。只做参数默认值，不做成系统配置项。
DEFAULT_CONTAINER_IMAGE = "ubuntu:24.04"

# 单个 Agent 自建容器上限（含创建中的预记录与已停止的；外部容器不占配额）
MAX_CONTAINERS_PER_AGENT = 3

# 容器说明（note）长度上限（字符数，不是字节数）。超长**报错**、不截断：
# 静默裁剪会让 Agent 以为自己写下的说明被保存了，实际丢了一半，且无法从返回里察觉。
MAX_CONTAINER_NOTE_LENGTH = 200

# 创建容器超时（秒）
CONTAINER_CREATE_TIMEOUT_SEC = 60

# 进入容器与 gtsp 握手超时（秒）
CONTAINER_ENTER_TIMEOUT_SEC = 60

# docker 可执行文件缺失。跨 service / util 共享：argv 构造在 util 层就能发现
# 这个问题，不能为了同一个错误码再让 util 反向依赖 service。
ERROR_DOCKER_CLI_NOT_FOUND = "docker_cli_not_found"

# docker inspect 状态查询超时（秒）：必须短，避免状态查询阻塞工具调用
CONTAINER_INSPECT_TIMEOUT_SEC = 3

# 容器内固定二进制注入路径。/tmp 必须已存在且可写（docker cp 不补父目录），
# 缺失或不可写时按失败处理，本版不做兜底。
CONTAINER_GTSP_PATH = "/tmp/gtsp"

# 容器内日志目录（显式传给 gtsp 的 --log-path，必须是容器内可写路径）。
# 不能取 /tmp/gtsp/logs：/tmp/gtsp 是二进制文件，gtsp 对日志目录做 MkdirAll 会失败。
CONTAINER_LOG_DIR = "/tmp/gtsp-logs"

# Label 键：记录归属校验用。按容器名清理预记录前必须校验该 label 与期望值一致，
# 否则绝不 docker rm -f——避免误删宿主上同名的外部容器（设计文档 §3.5）。
CONTAINER_LABEL_RECORD_ID = "com.chp-pi-ai.container_record_id"
# 改名前的 label 键：宿主机上可能还留着旧名容器，校验时一并认，
# 否则它们会被判成「外部容器」而拒绝清理，造成容器泄漏。
CONTAINER_LABEL_RECORD_ID_LEGACY = "com.togospace.container_record_id"

# 自建容器内的两个挂载点
CONTAINER_SELF_MOUNT_PATH = "/workspace/self"
CONTAINER_SHARED_MOUNT_PATH = "/workspace/team_shared"
