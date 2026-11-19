-- 0023: P0.5 运行账本 + 房间不可变 UUID。
--
-- 设计依据：.docs/design/2026-11-16-pi-runtime-integration/step2_technical.md §11。
-- 本迁移只建"记录运行事实"的表，不引入经验库、Skill 自动发布或策略自优化。
--
-- 三条贯穿全表的约定：
--   1. **scope_id / 各类 id 一律用 TEXT 或 INTEGER 显式声明，不用可空主键**。SQLite 的
--      唯一索引不比较 NULL，Agent 级会话若用 NULL 表达"无 scope"，同一 Agent 能无限
--      插入重复的 ACTIVE 会话，而部分唯一索引完全看不出异常。因此 Agent 级固定用空串。
--   2. **"同一作用域只有一条 ACTIVE"用部分唯一索引表达**，不能把作用域本身设成唯一：
--      换代(generation)与 fork 都需要同一作用域出现多条历史记录。
--   3. **外部副作用不在本迁移范围内**，只留记录位。Docker 命令等效果无法进事务，
--      必须走"事务内落 PENDING → 提交后执行 → 回写回执 → 未知则标 UNKNOWN"。

-- ─── 房间身份：不可变 UUID ────────────────────────────────────────────────
--
-- 为什么不能用 room_key（name@team）：房间/团队/部门改名都会让它变，会话因此失联；
-- 更糟的是"删掉房间再建一个同名房间"会让 room_key 完全相同，旧会话被新房间静默继承
-- （串台且无任何报错）。room_id 只在单个 db 文件内稳定，导出导入或重建后可能重排。
-- 因此房间需要一个"创建后永不修改、永不复用"的标识，写法照抄 teams.uuid 的既有约定。
--
-- 允许 NULL：存量房间在下面回填；preset 导入等路径若暂时没带 uuid，应用层需要能
-- 容忍并补写（否则唯一索引会把 NULL 行漏掉，看起来"没冲突"实则重复）。
ALTER TABLE rooms ADD COLUMN uuid TEXT;

-- 部分唯一索引：与 teams.uuid 同款，NULL 不参与唯一，兼容回填前的短暂窗口。
CREATE UNIQUE INDEX IF NOT EXISTS idx_rooms_uuid ON rooms(uuid) WHERE uuid IS NOT NULL;

-- 回填存量房间。randomblob 逐行求值，因此每条房间拿到不同值；格式按 UUIDv4 生成，
-- 与 Python uuid4 的形状一致，避免应用层与迁移产出的标识长得不一样。
UPDATE rooms
SET uuid = lower(
        hex(randomblob(4)) || '-' ||
        hex(randomblob(2)) || '-4' ||
        substr(hex(randomblob(2)), 2) || '-' ||
        substr('89ab', 1 + (random() & 3), 1) ||
        substr(hex(randomblob(2)), 2) || '-' ||
        hex(randomblob(6))
    )
WHERE uuid IS NULL;

-- ─── 会话作用域映射 ──────────────────────────────────────────────────────
--
-- 业务作用域 → Pi 会话文件。当前这类映射在 Node 的 sessions.index.json 里，
-- 本表是它的数据库真源；切换期间两处并存，以本表为写入方。
CREATE TABLE IF NOT EXISTS pi_sessions (
    id                INTEGER  PRIMARY KEY AUTOINCREMENT,
    session_ref       TEXT     NOT NULL,              -- pisess-<uuid>，运行时生成的会话引用
    team_id           INTEGER  NOT NULL,
    agent_id          INTEGER  NOT NULL,
    scope_type        TEXT     NOT NULL,              -- agent / task / room
    scope_id          TEXT     NOT NULL DEFAULT '',   -- room 级存 rooms.uuid；Agent 级用空串
    generation        INTEGER  NOT NULL DEFAULT 0,    -- 同一作用域的代次，换代 +1
    parent_session_id INTEGER,                        -- lineage：从哪一代/哪个分支来的，不复制旧 JSONL
    status            TEXT     NOT NULL DEFAULT 'ACTIVE',  -- ACTIVE / CANDIDATE / ARCHIVED / CORRUPTED
    session_file      TEXT     NOT NULL DEFAULT '',   -- 由 Node 管理，不用业务 ID 拼路径
    cwd               TEXT     NOT NULL DEFAULT '',   -- 稳定工作目录：每次换随机路径会让工具找不到文件
    config_version    TEXT     NOT NULL DEFAULT '',   -- 权限/工具/模型配置版本，变化时要重建会话
    last_run_id       TEXT,
    last_used_at      DATETIME,
    created_at        DATETIME NOT NULL DEFAULT (datetime('now')),
    updated_at        DATETIME NOT NULL DEFAULT (datetime('now'))
);

-- 运行时按 session_ref 精确取会话，必须唯一。
CREATE UNIQUE INDEX IF NOT EXISTS idx_pi_sessions_ref ON pi_sessions (session_ref);

-- 同一作用域的第 N 代只能有一条记录；fork 出来的候选会话不占同一代次。
CREATE UNIQUE INDEX IF NOT EXISTS idx_pi_sessions_scope_gen
    ON pi_sessions (team_id, agent_id, scope_type, scope_id, generation);

-- 关键约束：同一作用域同时只允许一条 ACTIVE。换代/归档后旧行变成 ARCHIVED，
-- 新行才可插入。用部分索引而不是普通唯一索引，正是为了给历史记录留位置。
CREATE UNIQUE INDEX IF NOT EXISTS idx_pi_sessions_scope_active
    ON pi_sessions (team_id, agent_id, scope_type, scope_id)
    WHERE status = 'ACTIVE';

-- 启动恢复/诊断：按 Agent 找活跃会话。
CREATE INDEX IF NOT EXISTS idx_pi_sessions_agent_status ON pi_sessions (agent_id, status);

-- ─── 任务的一次业务尝试 ──────────────────────────────────────────────────
--
-- 与 task_runs 的区别：attempt 是"这个任务第几次尝试"，可以跨多个 job；
-- run 是"这一轮 Pi 实际执行了什么"。混作一层会让"改了配置重新跑"与
-- "同一个 job 重放"无法区分。
CREATE TABLE IF NOT EXISTS task_attempts (
    id               INTEGER  PRIMARY KEY AUTOINCREMENT,
    task_id          INTEGER  NOT NULL,             -- agent_tasks.id
    job_id           INTEGER,                       -- 触发本次尝试的调度 job，可为空
    attempt_no       INTEGER  NOT NULL,             -- 任务内只增不重置
    generation       INTEGER  NOT NULL DEFAULT 0,   -- 本次尝试使用的会话代次
    session_id       INTEGER,                       -- pi_sessions.id
    status           TEXT     NOT NULL DEFAULT 'RUNNING',
                                                    -- RUNNING / SUCCEEDED / FAILED / CANCELLED / NEEDS_RECONCILIATION
    failure_category TEXT,                          -- provider_timeout / tool_args / effect_unknown / ...
    retryable        INTEGER  NOT NULL DEFAULT 0,   -- 是否允许自动重试；未知副作用必须为 0
    switch_reason    TEXT,                          -- 触发换代的依据，便于回溯"为什么换会话"
    created_at       DATETIME NOT NULL DEFAULT (datetime('now')),
    updated_at       DATETIME NOT NULL DEFAULT (datetime('now'))
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_task_attempts_task_no
    ON task_attempts (task_id, attempt_no);
CREATE INDEX IF NOT EXISTS idx_task_attempts_task_created
    ON task_attempts (task_id, created_at);

-- ─── 一次 Pi 运行 ────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS task_runs (
    id                  INTEGER  PRIMARY KEY AUTOINCREMENT,
    run_id              TEXT     NOT NULL,          -- job-<job_id>-a<attempt>，运行时幂等键
    job_id              INTEGER  NOT NULL,          -- schedule_jobs.id
    task_attempt_id     INTEGER,                    -- 房间轮次没有任务尝试，故可空
    agent_id            INTEGER  NOT NULL,
    team_id             INTEGER  NOT NULL,
    session_id          INTEGER,                    -- 本次实际使用的会话
    job_attempt_no      INTEGER  NOT NULL DEFAULT 1,
    status              TEXT     NOT NULL DEFAULT 'QUEUED',
                                                    -- QUEUED/CLAIMED/RUNNING/SETTLING/SUCCEEDED
                                                    -- /FAILED/CANCELLED/NEEDS_RECONCILIATION
    lease_epoch         INTEGER  NOT NULL DEFAULT 1,
    room_id             INTEGER,                    -- 房间轮次的来源
    room_uuid           TEXT,                       -- 房间身份真相：改名不失效、删建同名不复用
    room_key_snapshot   TEXT,                       -- 当时的 name@team，仅供展示与审计
    message_range       TEXT,                       -- 本轮的楼内消息范围/游标，第二阶段按房间切分用
    model_snapshot_json TEXT,                       -- 实际 provider/model/参数；不含密钥
    config_version      TEXT,
    error_category      TEXT,
    started_at          DATETIME,
    finished_at         DATETIME,
    created_at          DATETIME NOT NULL DEFAULT (datetime('now')),
    updated_at          DATETIME NOT NULL DEFAULT (datetime('now'))
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_task_runs_run_id ON task_runs (run_id);

-- 当前口径：一个 job attempt 最多一个 run。将来若要 1:N，必须先定义"何时另起一个
-- run"的语义，再放宽这条唯一索引——不能反过来先放宽约束。
CREATE UNIQUE INDEX IF NOT EXISTS idx_task_runs_job_attempt
    ON task_runs (job_id, job_attempt_no);

CREATE INDEX IF NOT EXISTS idx_task_runs_agent_status ON task_runs (agent_id, status);
CREATE INDEX IF NOT EXISTS idx_task_runs_session ON task_runs (session_id);

-- ─── Agent 级执行租约 ────────────────────────────────────────────────────
--
-- 独立成表而不是塞进 task_runs：Agent 级串行的语义是"这个 Agent 同时只有一个
-- 独立 Run"，它必须能跨不同 job/会话存在，不能由某条 run 记录兼任。
-- 为什么不让 agent_id 直接当主键：本项目模型基类自带自增 `id` 字段，与"自己当主键"
-- 的写法冲突，会生成一个不存在的 id 列。改用自增 id + agent_id 唯一索引，
-- "一个 Agent 至多一条租约"同样由表结构保证。
CREATE TABLE IF NOT EXISTS agent_run_leases (
    id          INTEGER  PRIMARY KEY AUTOINCREMENT,
    agent_id    INTEGER  NOT NULL,                  -- 一个 Agent 一条租约
    run_id      TEXT,                               -- 当前持有者
    lease_owner TEXT     NOT NULL DEFAULT '',       -- 进程/实例标识，用于区分是谁持有
    lease_epoch INTEGER  NOT NULL DEFAULT 0,        -- fencing token：接管时递增，旧代次一律拒绝
    lease_until DATETIME,                           -- 过期时间；判定要用 DB 时间，不能用进程时钟
    created_at  DATETIME NOT NULL DEFAULT (datetime('now')),
    updated_at  DATETIME NOT NULL DEFAULT (datetime('now'))
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_agent_run_leases_agent ON agent_run_leases (agent_id);

-- ─── 工具调用账本 ────────────────────────────────────────────────────────
--
-- 迁出进程内内存表的理由：重启后无法判断"这个副作用到底执行了没有"。
-- 注意 (run_id, tool_call_id) 只在单次运行内去重，跨代次/跨 run 的重复副作用
-- 要靠 task_effects 的稳定 effect_key，不能指望这张表。
CREATE TABLE IF NOT EXISTS tool_invocations (
    id            INTEGER  PRIMARY KEY AUTOINCREMENT,
    run_id        TEXT     NOT NULL,
    tool_call_id  TEXT     NOT NULL,
    tool_name     TEXT     NOT NULL,
    args_hash     TEXT     NOT NULL DEFAULT '',     -- 同 ID 换参数必须拒绝，否则"幂等"可被绕过
    effect_status TEXT     NOT NULL DEFAULT 'PENDING',
                                                    -- PENDING / SUCCEEDED / FAILED / UNKNOWN
    effect_key    TEXT,                             -- 有外部副作用的调用必须给稳定键
    result_json   TEXT,
    started_at    DATETIME,
    finished_at   DATETIME,
    created_at    DATETIME NOT NULL DEFAULT (datetime('now')),
    updated_at    DATETIME NOT NULL DEFAULT (datetime('now'))
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_tool_invocations_run_call
    ON tool_invocations (run_id, tool_call_id);

-- 启动恢复要按状态捞"未结算的副作用"。
CREATE INDEX IF NOT EXISTS idx_tool_invocations_status ON tool_invocations (effect_status);

-- ─── 任务级副作用账本 ────────────────────────────────────────────────────
--
-- 跨 job / 跨 run / 跨 generation 生效：换代只换会话，不能把"已经发出去的消息、
-- 已经跑过的部署"再执行一遍。UNKNOWN 状态必须阻塞自动重试，由人核对。
CREATE TABLE IF NOT EXISTS task_effects (
    id                  INTEGER  PRIMARY KEY AUTOINCREMENT,
    task_id             INTEGER  NOT NULL,          -- agent_tasks.id
    effect_key          TEXT     NOT NULL,          -- 业务可复算的稳定键，如 "notify:room-12:msg-88"
    first_invocation_id INTEGER,                    -- 首次执行它的 tool_invocations.id
    effect_status       TEXT     NOT NULL DEFAULT 'PENDING',
                                                    -- PENDING / SUCCEEDED / FAILED / UNKNOWN
    verified_at         DATETIME,
    reconciliation_note TEXT,                       -- 人工核查结论，避免下次再问一遍
    created_at          DATETIME NOT NULL DEFAULT (datetime('now')),
    updated_at          DATETIME NOT NULL DEFAULT (datetime('now'))
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_task_effects_task_key
    ON task_effects (task_id, effect_key);

-- ─── 运行事件 ────────────────────────────────────────────────────────────
--
-- 运行时内存事件在进程重启后即丢失，Web 重连也无法补齐。落库后才谈得上
-- "按 (run_id, seq) 增量补齐"。事件只是事实记录，不是 job 的完成信号。
CREATE TABLE IF NOT EXISTS run_events (
    id           INTEGER  PRIMARY KEY AUTOINCREMENT,
    run_id       TEXT     NOT NULL,
    seq          INTEGER  NOT NULL,                 -- 由运行时赋连续序号
    event_type   TEXT     NOT NULL,
    payload_json TEXT     NOT NULL DEFAULT '{}',
    occurred_at  DATETIME,
    created_at   DATETIME NOT NULL DEFAULT (datetime('now'))
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_run_events_run_seq ON run_events (run_id, seq);
