# Pi Runtime 接入：执行契约

> 状态：current（正文主体是**已落地并验证**的行为契约）。
>
> **例外**：§11（加急 steer 接入预留）与 §12（`Pi-only` 调度闸门）描述的是尚未实现的部分，
> 已在各自标题里标注，不得当作现状引用。
>
> 本文是 `step2_technical.md` 的可执行细化，只写"怎么判定对错"，不重复产品目标。
> 验证过程与缺陷修正见 [`.docs/note/decisions/pi-runtime-adoption.md`](../../note/decisions/pi-runtime-adoption.md)。

## 1. 身份约定

三个身份必须一一对应，任何一处含糊都会导致重放时重复执行副作用。

| 身份 | 生成方 | 规则 | 作用 |
|------|--------|------|------|
| `job.id` | Python（`schedule_jobs`） | 现有主键 | 调度单元 |
| `run_id` | Python | `job-{job_id}-a{attempt}` | 运行时幂等键 |
| `pi_session_ref` | Node | `pisess-{uuid}` | Pi 侧上下文引用 |
| `tool_call_id` | Pi SDK | SDK 生成 | 工具幂等键 |

- `attempt` 取自 `schedule_jobs.task_data.pi_attempt`，缺省 1，非法值回退 1 并告警。
- 同一 `(job, attempt)` 重放**必须**命中运行时 `duplicate` 分支；换 attempt 才是一次新运行。
- `attempt` 与 `lease_epoch` **不是同一个数**：`attempt` 是 job 的代次（决定 `run_id`），
  `lease_epoch` 由 `agent_run_leases` 在认领时按 Agent 递增（写入凭证）。早期版本把 `pi_attempt`
  同时当租约代次传给工具桥，导致"工具按一个数字校验、租约按另一个数字接管"；现在代次只有一个来源。
  账本不可用时不再回退到 `attempt` —— 认领失败即拒绝本轮。

已落地：`piDriver._build_run_id` / `_attempt`，`taskRunService.claim` 返回 `lease_epoch`，有单测锁定稳定性。

## 2. Run 状态机

```text
QUEUED → CLAIMED → RUNNING → SETTLING → SUCCEEDED
                                    ↘ NEEDS_RECONCILIATION
              ↘ FAILED        ↘ CANCELLED
```

| 状态 | 含义 | 上层动作 |
|------|------|----------|
| `SUCCEEDED` | 运行结束 **且** `finish_action` 已被业务侧接受 | job 标 COMPLETED |
| `NEEDS_RECONCILIATION` | 运行结束但没有业务完成信号 | job 标 FAILED，**不自动重试** |
| `FAILED` | 运行抛错 | job 标 FAILED |
| `CANCELLED` | 人工中止 | job 标 CANCELLED |

**结算规则（已落地）**：Node 侧按 Python 回执的 `completed === true` 置 `businessCompleted`。

不能按 `isError` 推断：`duplicate`（重放）既不是错误也不是完成，靠 isError 会把
"首次失败 + 重放"判成成功。回执由工具桥按 `toolCallId` 记录后参与结算。

取消独立成 `CANCELLED`：`/abort` 会置 `abortRequested`，结算优先级为
「已取消 > 业务完成 > 待核查」。混进 FAILED 会让上层以为"可以重跑"，
而用户其实是主动叫停的。任何其它工具成功都不算完成 —— `send_chat_msg` 成功只代表发了一条消息。

Python 侧 `_settle` 在非成功时抛 `TogoException`，因此 `JobConsumer` 走 FAILED 分支而不是把 job 标成
COMPLETED。这是本设计里最容易被写错的一处：`run_task_turn` 正常返回等于"这一轮成功了"。

## 3. 工具回调契约

两个接口，都仅限回环来源 + 内部 token：

- `POST /internal/v1/tools/schema`：运行启动前拉取工具清单（OpenAI function schema）
- `POST /internal/v1/tools/execute`：执行单次工具调用

**工具清单必须由 Python 下发**。Node 不得硬编码业务工具：参数名与必填项由业务定义，
两边各写一份必然漂移 —— 真实运行中先后出现过 `finish_action(reason=...)` 参数不匹配、
`send_chat_msg` 缺 `room_name` 两次事故。清单里带 `marks_turn_finish` 标记，
由运行时据此判断"哪个工具成功即本轮结束"，不在 Node 里写死工具名。

`POST /internal/v1/tools/execute` 的判定顺序：

判定顺序**不可调换**：

1. 非回环来源 → HTTP 403；
2. token 不匹配 → HTTP 401；
3. 缺 `run_id`/`tool_call_id`/`tool_name` → HTTP 400；
4. `run_id` 未登记 → `rejected`（无法确定属于哪个 Agent/房间）；
5. 请求里的 `lease_epoch` 与进程内登记值不符 → `rejected`；
6. **读库确认仍持有租约**（`agent_id` + `run_id` + `lease_epoch` 一致且未过期）→ 不满足则 `rejected`；
7. 命中 `(run_id, tool_call_id)` → `duplicate`，**不重复执行业务**；
8. 执行工具 → `ok` / `error`。

顺序的理由：租约在幂等之前，否则旧代次可以靠"缓存里有结果"绕过接管检查；
未知 run 必须最先拒绝，否则外部请求能凭空触发业务动作。第 5 步只证明"消息里的数字与本进程
记住的一致"，不能证明租约没被接管，所以第 6 步必须真的读库；读库异常时有副作用的工具
（`_FAIL_CLOSED_TOOLS`）拒绝、只读工具放行。

已落地：`piToolBridgeService.execute_tool` 与 `gtAgentRunLeaseManager.owns`，有单测与集成测试
覆盖第 4–7 条。

**结算契约**：`task_runs.finish` 可带 `lease_epoch` 条件写入。被接管后的旧执行者迟到结算
不会覆盖新一轮记录，日志记「代次或状态已变化，跳过覆盖」。运行期间按 `LEASE_TTL_SECONDS/3`
续期；续期失败只告警并停止续期，不主动杀运行（失去所有权后由上面的工具校验兜底）。

## 4. 能力位

| 属性 | 回答的问题 | Pi | native / claude_sdk / tsp |
|------|-----------|----|---------------------------|
| `host_managed_turn_loop` | 循环由谁驱动 | `False`（在 Node） | `True` |
| `supports_steer` | 能否运行中插话 | **`False`（注入链路未接线）** | 默认同左列 |

两者**必须分开**：合成一个属性会让"接线完成后单独打开"无法表达。`send_chat_msg` 的加急判据、
`roomController` / `superviseController` 的 `insert_immediately` 校验都用 `supports_steer`。

已落地：`AgentDriver.supports_steer` 默认沿用 `host_managed_turn_loop`（旧驱动零回归），
Pi 显式覆写为 `False`。取值理由：加急消息目前只写进 host 侧 history，而 Pi 的循环在 Node 进程里
读不到它。若先声明 `True`，消息会被当成已送达而**静默丢失**；声明 `False` 时用户会看到
"已按普通消息送达"的明确降级说明。PR-004 接完 `steer_run`（含幂等键与失败回退）后改这一处即可。

## 5. 功能开关

| 配置 | 默认 | 说明 |
|------|------|------|
| `setting.pi_runtime.enabled` | `false` | 关闭时不启动任何 Node 进程 |
| `setting.pi_runtime.model_mode` | `fake` | 无凭据也能跑通链路；`real` 必须给 `model` |
| `setting.pi_runtime.provider` / `.model` | `anthropic` / 空 | `real` 模式的实际模型 |

关闭时行为：`piRuntimeService.startup()` 直接返回，`get_endpoint()` 为 `None`；
若仍有 Agent 使用 `pi` 驱动，`PiAgentDriver.startup()` 抛明确错误，不会静默降级到其它驱动。

## 6. 进程与端口

- Python 持有 Node 子进程（所有权链 `Tauri → Python → Node`），源码 / Docker / 桌面共用一套启停。
- 端口由内核分配（`bind(0)`），**不复用 8181**：该端口是 Tauri `devUrl`，撞车会导致开发态页面打不开。
- token 每次启动随机生成，只经环境变量传给子进程，不落盘、不下发前端。
- 就绪判据是 stdout 的 `[PI-RUNTIME] READY` 行；进程提前退出与"还没启动完"必须区分开。
- 停机顺序：先 `agentService.shutdown()`（关 driver 的 HTTP 客户端）→ 再 `piRuntimeService.shutdown()`。
- **数据目录必填**（`CHP_PI_AI_RUNTIME_DATA_DIR`）：会话索引、`auth.json`、`models-store.json`
  都写在这里。留空时 SDK 与登记表会回落到进程 cwd —— 实测把 `auth.json`（含密钥）和
  `sessions.index.json` 写进了仓库目录，随后出现在 `git status` 里。现在缺该变量直接拒绝启动，
  且相关路径已加入 `.gitignore` 作为第二道防线。

已落地：`src/service/piRuntimeService.py`、`src/appPaths.py` 的路径解析、`backend_main` 的启停编排。

## 7. 打包要求

| 形态 | Node 来源 | 产物位置 | 状态 |
|------|-----------|----------|------|
| 源码 | PATH 或 `CHP_PI_AI_NODE_BIN` | `pi-runtime/dist` + 本地 `node_modules` | 已落地 |
| Docker | 构建阶段 `node:22-bookworm-slim` | `/opt/chp-pi-ai/pi-runtime/`，Node 在 `runtime/bin/node` | 已落地（待镜像实测） |
| 桌面 | 构建时复制目标架构 Node | `Resources/backend/pi-runtime/bin/node` | 已落地（待 macOS 实测） |

打包侧硬性检查：`dist/server.js`、`node_modules`、Node 可执行文件三者缺一即在构建期失败，
不允许"带残缺目录进安装包，用户首次启用时才报错"。

## 8. 尚未覆盖（不得描述为已具备）

| 项 | 现状 | 归属 |
|----|------|------|
| Session 持久化 | **已落地**：Pi `AgentSession` + JSONL，映射落盘 `sessions.index.json`，DB 镜像记录，重启可恢复 | DB 权威化未做 |
| 租约/幂等落库 | **已落地**：`agent_run_leases`（认领/续期/实时所有权）与 `tool_invocations`；仍留在内存的只有工具调用的运行上下文 | 进程内上下文待迁 |
| 真实模型验收 | **已通过**（见 §9） | — |
| 并发认领 | 租约级互斥已实现并有集成测试（`BUSY` / `ledger_error` 分支）；多进程真实并发压测未做 | 目标环境演练 |
| 事件落库与断线补齐 | **已落地**：`run_events` + Node 缓冲 + 终态后 ack；HTTP 分页、WS 显式订阅与诊断页已接 | 采集完整性摘要未持久化 |
| 任务效果与 UNKNOWN 阻断 | **已落地**：`task_effects` 随 `update_task` 状态流转认领，UNKNOWN 阻断该任务自动变更 | 房间投递/DONE 通知未接 |
| 加急注入（steer） | 能力位为 `False`，消息按普通消息降级 | PR-004 |
| 文件写入/命令执行 | **已落地为受控容器工具**（默认关闭，见 §10.3）；宿主直连执行仍未开放 | Worktree 与权限校验 |

## 9. 真实模型验收记录（2026-11-17）

模型：`ae-commandcode/deepseek-v4.1-flash`（OpenAI 兼容端点，经 `pi_runtime.model_ref` 从
`~/.pi/agent/models.json` 解析，密钥不写入 setting.json）。

链路：源码后端（`scripts/start_backend.sh`）→ `piRuntimeService` 拉起的 Node 运行时 →
真实模型 → 工具回调回 Python → 业务执行 → 结算。

实测结果：

| 步骤 | 结果 |
|------|------|
| 运行时启动 | `[PI-RUNTIME] READY model_mode=real`，端口内核分配 |
| Pi 驱动连接 | `[PI] 运行时已连接` |
| 一轮真实对话 | `status=SUCCEEDED business_completed=True events=21` |
| 工具调用 | `send_chat_msg success=True`、`finish_action success=True` |
| 业务可见效果 | 控制房消息列表出现 Agent 发言「你好，我是阿张，Pi 链路已通」 |
| 停机 | 后端停止后无残留 Node 进程 |

真实验收暴露并修复的三个缺陷（fake 模式都测不出来）：

1. **工具回调 401**：token 只作为子进程环境传给 Node，Python 侧却读自身环境变量（为空）。
   改为从 `piRuntimeService.get_internal_token()` 取单一来源。
2. **工具 schema 漂移**：Node 硬编码的工具定义与 Python 签名不一致，改为 Python 下发。
3. **失败重试拿到旧结果**：`attempt` 只在内存，重试复用同一 `run_id` 命中运行时幂等。
   改为失败时把 `pi_attempt` 递增并落库。

## 10. 已知限制（真实验收后仍然存在）

| 项 | 说明 |
|----|------|
| 混合驱动团队仍需项目 LLM | 全部成员都是 `pi` 且运行时就绪时才走 Pi-only 通路（§12）；团队里存在非 `pi` 驱动时仍必须配 `llm_providers`，否则调度不开启 |
| 模型不调工具时无纠正机制 | 宿主驱动有 `hint_prompt` 重试，Pi 侧只靠系统提示约束；连续不调工具会落到 NEEDS_RECONCILIATION |
| 对话未写入项目 history | 仅 `send_chat_msg` 的发言落房间消息，LLM 对话本身不入 `agent_history` |
| 加急（steer）未接线 | `supports_steer=False`，消息按普通消息降级 |

## 10.1 会话体系（持久化 Session，已落地）

三件事必须同时成立才算"会话被接管"，缺一件都会表现为"每轮失忆"：

| 环节 | 实现 | 落点 |
|------|------|------|
| 会话持久化 | Pi `SessionManager` 写 JSONL，目录 `dataDir/sessions/<agent_id>/` | `pi-runtime/src/sessions/sessionRegistry.ts` |
| 映射持久化 | `agent_id → session 文件` 落盘 `dataDir/sessions.index.json` | 同上 |
| 恢复 | 启动 run 时按 `session_file` 打开既有会话 | `pi-runtime/src/runs/runExecutor.ts` |

关键约束：

- **复用键是 `(agent_id, scope_key)`，不是 `agent_id`**。同一 Agent 现在可能同时持有
  房间会话与任务会话，只按 agent 做键会让两者互相顶掉。
- **`session_mode` 默认必须是 `project`**。默认 `task` 会让每次进程启动都新建会话，
  表现为"重启后 Agent 失忆"——实测时 18 个 session、3 个 Agent 各 6 个、全部 `task`，
  而跨轮还记得只是因为 Python 侧有内存缓存。
- **复用判定不检查文件是否落盘**：Pi 的 `SessionManager` 在首次写入 entry 前不创建 JSONL，
  新建会话天然"文件不存在"。按文件存在性判断会把每个新会话当成失效，导致每次请求都重建。
- 第一阶段作用域：
  - `ROOM_MESSAGE` → `project` + 空 scope（按 Agent，保持跨房间连续）
  - `TODO_TASK` → `task` + `task:<agent_task_id>`（任务级隔离，重试复用同一会话）
  第二阶段才把房间轮次切到 `room:<room_key>`。
- 一个会话文件不允许被两个 run 并发写入（顺序与工具结果会交错）。
- 自动压缩与手动 `/compact` 都由会话层负责，Python 不再重复实现 Pi 路径的压缩。
- **关闭内置工具与资源加载**：`noTools: "builtin"` + `resources {noExtensions, noSkills,
  noPromptTemplates, noThemes, noContextFiles}`。否则仓库里的 AGENTS.md / skills / extensions
  会影响服务端进程行为，而工具本应只来自 Python 的授权清单。
- real 模式必须把自己的 `ModelRuntime` 传给 `createAgentSession`：省略时 SDK 会新建默认
  运行时去读 `~/.pi/agent/auth.json`，自定义 provider 永远「No API key found」。
- fake 模式的 faux provider 无法注册进 `ModelRuntime`（不是标准 API），因此退回裸 `Agent`：
  fake 只验证工具桥与结算契约，**会话与压缩必须用真实模型验收**。

真实验收（2026-11-18，`ae-commandcode/deepseek-v4.1-flash`）：

| 场景 | 结果 |
|------|------|
| 同一 session 连续两轮 | 第二轮正确回答第一轮告知的口令 |
| Node 重启后继续 | 用同一 `session_ref` 恢复，仍能答出重启前的内容 |
| **后端重启后按 Agent 复用** | 会话数保持 1 不变，Agent 仍答出重启前告知的代号 |
| 完整业务链路 | 控制房发消息 → Pi 发言落房间 → `SUCCEEDED` |

> 注意前两行只证明"按 session_ref 恢复"这条能力。真实链路的复用靠
> `agent → session` 映射，那一层曾因默认 `session_mode=task` 而失效：探针显式复用
> `session_ref`，恰好绕过了有问题的部分。后来的"后端重启"两行才是对真实链路的验证。

## 10.2 驱动收敛为 Pi-only（已落地）

`native` / `claude_sdk` / `tsp` 三套驱动已删除，`DriverType` 只剩 `PI`。

| 项 | 处理 |
|----|------|
| 存量数据 | `assets/migrate/0022_unify_agent_driver_to_pi.sql` 把 `NATIVE/TSP/CLAUDE_SDK/空` 归一为 `PI` |
| 工厂 | `build_agent_driver` 只造 Pi；传旧值直接抛错（不静默替换） |
| 配置默认值 | `AgentPreset.driver`、`GtAgent.driver`、接口 schema 默认值均为 `PI` |
| 前端 | `driver_types` 只返回一项，选择器退化为单项 |
| 测试 | 业务逻辑（房间轮次/工具编排/压缩）改用 `tests/support/host_loop_driver.py` 覆盖，不启动 Node |

容器执行已按「受控工具模式」重建，见 §10.3。

`enter_container` 这类**沙箱管理**入口仍然不提供（Pi 侧没有"切换执行环境"的概念，
执行环境由执行容器固定承载）；对 Pi 驱动调用它依旧抛 `driver_not_support_container`。

## 10.3 容器执行（受控工具模式，已落地）

Pi 的循环在 Node 里，模型本身没有任何文件/命令能力（内置工具已禁用）。执行落在一个
**受控 Docker 容器**内，由 Python 工具层代理：

| 工具 | 作用 |
|------|------|
| `container_bash` | 在容器内跑 shell 命令（`sh -lc`），cwd 固定为 `/workspace/self` |
| `container_read_file` | 读容器内文件 |
| `container_write_file` | 写容器内文件（内容走 stdin，避免命令行长度与转义问题） |
| `container_list_dir` | 列目录 |

挂载布局沿用既有约定：Agent 私有目录可写挂到 `/workspace/self`，
团队共享目录只读挂到 `/workspace/team_shared`。路径一律相对私有目录解析，
绝对路径与 `..` 逃逸由 `_safe_rel_path` 直接拒绝。

安全边界（`setting.json` 的 `agent_container`，默认关闭）：

| 项 | 默认 | 理由 |
|----|------|------|
| `network` | `none` | 执行容器默认不需要出网；需要时显式打开 |
| `cpus` / `memory` / `pids_limit` | `1` / `2g` / `256` | 没有配额时一个失控命令能拖垮宿主 |
| `security-opt` | `no-new-privileges` | 防止容器内提权影响宿主 |
| `user` | `1000:1000` | 见下 |
| `exec_timeout_seconds` | `120` | 命令可能挂住，必须有硬上限 |

`user` 之所以默认非 root：实测以 root 运行时，容器往挂载目录写文件会让**宿主上的文件属主
变成 root**，用户随后删不掉自己的产物。若所用镜像没有 uid 1000，改配置或显式留空。

工具暴露条件：`agent_container.enabled` **且** docker 可调用（`containerExecService.is_available()`）。
不可用时工具不会出现在清单里 —— 列给模型一个注定失败的工具，会让它把环境问题误判成参数用错。

已实测（真实模型）：`id -u` = 1000、`uname -m` = x86_64、写读文件成功，
容器配置核对为 `Network=none CPU=1核 Mem=2G Pids=256 User=1000:1000`。

实现中踩到的两个坑（都已在代码注释里标注）：

1. **工具暴露与执行用了两张表**：schema 从 `_exec_func_tools` 下发，而执行期按名字查找
   只查了另外两张表 → 模型看到 `container_bash`、调用却返回 "Function not found"。
2. **工具结果只回 message**：`container_bash` 的 stdout 在结构化字段里，而结果文本只取
   `message`，模型因此"执行成功但看不到输出"，改用写文件再读回来绕过。现在结果文本
   会保留 `content`/`stdout`/`result`/`data` 等数据主体。

并发安全：`ensure_container` 按 Agent 加锁，"查找 + 创建"整体串行；跨进程撞名时
（另一个后端实例已建好）捕获 `already in use` 并复用已有容器。

**未做**（后续工单）：镜像白名单校验、出网目标白名单、容器内产物回收策略。

## 11. 加急（steer）接入预留（未实现）

> 当前状态：**不接入**，`PiAgentDriver.supports_steer=False`，加急消息按普通消息降级并附文案说明。
> 本节把接入所需的接口、时机、交叉条件与验收标准先定下来，避免将来重新分析一遍。

### 11.1 为什么现在不接

steer 的作用对象是"正在跑的 run"。而要可靠判断"这个 run 还在跑、且仍归我负责"，
依赖 `task_runs` 的租约与状态持久化（PR-007）。现在租约只在内存，
一旦"run 已结算但 job 仍在跑"这类状态交叉出现，注入会打到已结束的 run 上：
Node 侧会如实返回 `rejected`，但用户看到的是"点了加急没反应" —— 比明确降级更糟。

### 11.2 接口就绪情况

| 层 | 内容 | 状态 |
|----|------|------|
| Node `/internal/v1/runs/{id}/steer` | 真调 `agent.steer({role,content,timestamp})`；按 `idempotency_key` 去重；结算后返回 `rejected` | 已就绪 |
| Python `PiRuntimeClient.steer_run(run_id, message, idempotency_key)` | 薄封装 | 已就绪 |
| `PiAgentDriver.steer(...)` | 对外注入方法 | **待建** |
| 房间消息落地后触发注入 | 新分发路径 | **待建** |
| `supports_steer` 翻转 | `False → True` | **待改（一行）** |

### 11.3 幂等键规则

用 `f"{room_id}:{message_seq}"`：`message_seq` 是房间内单调递增的 seq，天然唯一且稳定。
不要用时间戳或随机值 —— 重试与 Web 重连都会重放同一条消息，随机键会让它被注入多次。

### 11.4 触发点（三处，缺一不可）

1. `PiAgentDriver.run_task_turn` 期间持有 `_active_run_id`（已存在），并暴露
   `async def steer(self, message: str, idempotency_key: str) -> bool`。
2. `ChatRoom._append_message` 在 `insert_immediately=True` 时，除现有调度推进外，
   额外通知目标 Agent 的驱动。这条分发必须**不阻塞消息落库**：注入失败只记日志，
   消息本身已经写入，下一轮 turn 仍会读到它。
3. `supports_steer` 改为 `True`，让 API 层（`roomController` / `superviseController`）
   与工具层（`send_chat_msg` 的 `insert_immediately`）放行。

**不能**塞进 `AgentTurnRunner._run_turn_loop`：那个循环对 Pi 驱动根本不运行。

### 11.5 交叉条件表

| run 状态 | 注入结果 | 应按哪种行为处理 |
|---|---|---|
| 执行中 | `queued` | 正常，消息在本轮内可见 |
| 已结算（SUCCEEDED/FAILED/CANCELLED） | `rejected` | 不报错；消息留作下一轮输入 |
| run 不存在（超时清理） | HTTP 404 | 同上，按普通消息处理 |
| 租约代次已被接管 | `rejected` | 同上；由 job 层决定是否重跑 |

四行都要求"不把注入失败升级成用户可见错误"，否则加急会变成一种新的失败来源。

### 11.6 验收用例（接入时必须补）

1. 加急消息在**同一轮内**被模型读到（事件里出现该消息内容，且无需等下一轮）。
2. 同一消息重放两次，只注入一次（幂等键生效）。
3. run 已结算时注入返回 `rejected`，用户侧仍是"普通消息已送达"，且下一轮能读到。
4. 注入失败不影响消息落库（DB 里有这条消息）。
5. `supports_steer=False` 的驱动仍走既有降级文案（回归保护）。

### 11.7 语义等价性待验证

宿主驱动的插话边界是"当前批次已收尾"（`AgentHistoryStore.is_safe_for_immediate_insert`），
SDK 的 `steer` 是"当前 assistant turn 结束后"注队。两者**看起来**对齐，但没有实测确认
批次粒度是否一致。接入时要先验证一次，再决定产品文案是否需要说明延迟。

## 12. `Pi-only` 部署与调度闸门（已实施，方案 B）

### 12.1 现象

即使全部 Agent 都是 `pi` 驱动、运行时也已就绪，只要没有配置项目 LLM，
调度闸门就不开启，**整个平台启动成功但不动**：不产生 job，Pi Agent 永远收不到 turn。

### 12.2 判定链

```text
schedulerService.start_schedule()
  └── configUtil.is_initialized()          # 名字像"配置已加载"，实际语义是"LLM 已配置"
        └── setting.llm_providers 非空    # 且 setting.is_llm_configured
              └── 至少一个 provider.enable=True 且其下有 model.enabled=True
```

注意这个函数名有歧义：`is_initialized` 判断的是 **LLM 配置**，不是 AppConfig 是否加载。
排查"启动后不动"时容易看错方向。

### 12.3 Pi-only 实际还会踩到的点

| 功能 | 无 LLM 配置时 |
|------|---------------|
| 调度 | 阻塞（`BLOCKED`），不产生 job |
| Agent 构建 | 只打 warning，仍会创建（`default_model=None` 不阻断）；Pi 驱动不使用它 |
| 手动压缩 `/agents/{id}/compact.json` | 失败：`resolve_model(None)` → `primary@system` → 无配置即 raise |
| 视觉兜底 | Pi 驱动不经过该路径，无影响 |

### 12.4 三个候选方案

| 方案 | 做法 | 代价 |
|------|------|------|
| A 不改 | Pi-only 用户也要配一个 LLM provider | 最省事；但"我明明只用 Pi" 的用户会困惑 |
| B 保守放宽 | 仅当**所有已启用 team 的 Agent 都是 `pi` 驱动**且运行时就绪时放行 | 条件明确；混合团队仍要求 LLM 配置（那时确实需要） |
| C 完全放宽 | 闸门改为"存在任一可用推理后端"（LLM 或 Pi 运行时） | 混合团队里 native/tsp Agent 会在 turn 时才失败，需要额外的不可调度标记 |

**已按 B 实施**：`schedulerService.pi_only_scheduling_ready()` 依次检查

1. Pi 运行时进程确实在跑（配置开着但进程起不来不算）；
2. 至少存在一个有成员的启用团队；
3. 这些成员**全部**是 Pi 驱动。

三条都满足时，即使没有配置 `llm_providers` 也放行调度，并在日志里记 `source=pi_runtime`。
`/system/status.json` 同步调整：`initialized` 在任一路径就绪时为真，Pi 路径额外返回
`inference_source="pi_runtime"`，不谎报模型名。

保留"全部成员都是 Pi"这条判断的意义：混合团队里若有非 Pi 驱动，那些 Agent 的推理依赖
项目 LLM，放行会让它们运行到 turn 才失败 —— 失败出现得晚、还夹在正常调度里，很难归因。
Pi-only 迁移完成后这条恒真，但仍作为防御性检查保留。
