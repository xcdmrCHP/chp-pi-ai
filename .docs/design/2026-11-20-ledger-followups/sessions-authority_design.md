> 状态：plan（设计已评审，尚未实施）。本文属于 Pi 运行账本的后续阶段，定义 `pi_sessions` 从 Node/DB 双写切换为数据库权威的会话恢复协议。
>
> V1 面向单人程序员的本地单实例。Team / Dept 表示 Agent 组织，会话按业务归属隔离。实例所有者负责审批、核查和诊断。多账号、人类角色 RBAC、独立运维账号和企业租户授权均在产品范围之外。实例 Token、Python 与 Node 的内部认证、Agent 工具授权和任务归属校验继续适用。

同目录设计：[运行事件推送](run-events-ui_design.md)、[任务副作用去重](task-effects-identity_design.md)。

## 事实核查

| 事实 | 可核查依据 | 设计影响 |
|---|---|---|
| Node `SessionRegistry` 维护进程内映射并加载 `sessions.index.json`；按 Agent 与 scope 复用，创建时生成随机 ref 并写索引。 | `pi-runtime/src/sessions/sessionRegistry.ts:50`、`:68`、`:105`、`:124`、`:129` | 当前 Node 是会话选择方，权威化必须改掉 scope 选择职责。 |
| `POST /internal/v1/sessions` 由 Node 按 scope 建/取会话；`/internal/v1/runs` 进入运行处理。 | `pi-runtime/src/server.ts:174`、`:194` | v2 拆分“DB 选 ref/Node 建文件”与“运行时只打开”。 |
| Runtime 当前有 `session_file` 时打开，否则自动 `SessionManager.create()`。 | `pi-runtime/src/runs/runExecutor.ts:141`、`:142`、`:143` | 权威模式必须改为 open-only，缺失时报错，不能悄悄换新会话。 |
| Python 先请求 Runtime 的完整会话记录，再调用 manager 写 `pi_sessions`；写库异常只告警。 | `src/service/piSessionService.py:61`、`:78`、`:97`、`:108`、`:124` | 现顺序是运行时先选、DB 跟随；切换后 DB 故障必须失败闭合。 |
| `pi_sessions` 已有 ref、scope/generation、同 scope ACTIVE 的约束，`session_file` 和 `config_version` 均已存在。当前最新迁移 0025 增加的是任务效果状态索引。 | [0023 会话表](../../../assets/migrate/0023_pi_run_ledger.sql)、[会话模型](../../../src/model/dbModel/gtPiSession.py)、[0025 状态索引](../../../assets/migrate/0025_task_effect_status_index.sql) | 权威化扩展当前表，保留历史映射。 |
| `record_active()` 在 ref 改变时归档旧 ACTIVE 并插入新代次；该写入本身在事务中。 | `src/dal/db/gtPiSessionManager.py:71`、`:97`、`:105`、`:119` | 增加预留/完成两阶段，文件创建前不能把行标为 ACTIVE。 |
| 当前 Runtime 客户端有 `(agent_id, scope_key)` 进程缓存，并调用 v1 创建接口；驱动随后关联 Run 与会话。 | `src/service/agentService/driver/piRuntimeClient.py:156`、`:170`；`src/service/agentService/driver/piDriver.py:223`、`:232` | 缓存只能优化，不能覆盖 DB 查询结果。 |
| 运行时旧索引会把缺 `scopeKey` 的 task 记录排除出 scope 复用；任务 scope 通过 `task:<id>` 标识。 | `pi-runtime/src/sessions/sessionRegistry.ts:76`、`:78`；`src/service/piSessionService.py:40` | 旧 task 会话导入只归档，不猜任务归属续用。 |

## 决策

Python/SQLite 决定“哪个 ref 属于该作用域”，Node/Pi 只负责为已登记 ref 建立或打开对应 JSONL。首次创建先由数据库登记 `CREATING` 预留及租约，再由 Node 按指定 ref 幂等建文件，成功后事务内切换 ACTIVE。任何 DB 查询或写入失败均不得回退到 Node 自行创建。

同作用域并发创建由首个提交 CREATING 的租约持有者获胜。其他请求等待同一 ref，租约过期后通过条件更新竞争接管。运行路径继续保持同一 Agent 串行，共用 session_ref 时应确保同一 JSONL 只有一个写入者。现有 Agent 执行租约和记账降级的边界见 [P0.5 技术设计](../2026-11-16-pi-runtime-integration/step2_technical.md#113-事务租约与副作用恢复)。

### 首期必需

- 迁移增加 `CREATING` 状态和创建租约字段，并以数据库唯一约束保证每个 scope 至多一个有效创建预留；现有 ACTIVE 约束保留。
- DB 在短事务内预留 `session_ref` 和 generation；HTTP 调用不放进数据库事务。Node 侧增加 `PUT /internal/v2/sessions/{ref}`，只按指定 ref 幂等创建/发现文件，不按 scope 选择 ref。
- `/internal/v2/runs` 为 open-only：传入已登记的 ref 和 session locator，严格调用 `SessionManager.open()`；缺文件或损坏返回明确错误，禁止自动 create。
- 预留成功但 Node 响应丢失时，重复 PUT 必须找回同一 ref 对应文件；预留租约过期才允许单一请求接管，不创建第二个 ref。
- 停用进程缓存作为权威来源；任何缓存命中都须经 DB ref/generation 核验。

### 压测或产品确认后再定

- `session_file` 从绝对路径迁为相对 Runtime `dataDir` 的规范 locator，并迁移旧路径。建议默认迁移，但须在定位符和部署路径策略确定后实施。
- 回滚演练脚本、指标阈值和兼容 index 快照的保留周期；应在切换窗口前完成演练，不属于首期协议必需字段。
- 多 Node 进程共享同一 `dataDir` 时的跨进程文件锁。默认按单 Node 实例独占 `dataDir` 设计；若部署条件不满足，跨进程锁是启动前置条件。
- task/room scope 扩展及旧文件自动识别。首期保持现有 scope 解析，不按文件名、目录或内容猜业务归属。

## 时序与流程

1. Python 根据已验证的 team、Agent、scope 查 DB ACTIVE 与 CREATING。没有可复用 ACTIVE 且无有效创建租约时，事务内分配下一个 generation 和 ref，插入 CREATING 与 owner/lease，提交。
2. Python 在事务外调用 Node `PUT /internal/v2/sessions/{ref}`。请求不得接受任意绝对路径；Node 仅在自身受控 sessions 根目录按 ref 找回或创建文件。
3. Node 发现恰好一份有效文件则返回 locator；不存在时依照 ref 初始化。多份文件、目录冲突或 owner/ref 不匹配均报冲突，不能任意择一。
4. Python 再开短事务，条件校验 CREATING ref 与租约持有者，写入 locator，归档旧 ACTIVE 并将新行激活。任一条件不符则不切换，旧 ACTIVE 保持可查。
5. Run 开始前登记 `last_run_id` 等运行事实；Runtime 严格打开数据库选定的既有文件。DB 停机、等待超时、缺失文件或损坏都阻断模型调用。
6. 单一权威切换前后都只允许一个 allocator：影子期 Node 选择、DB 单向跟随；权威期 DB 选择、index 只读或从 DB 单向投影。禁止两边各自创建或决定复用。

### 内部接口结果

- PUT 首次成功创建返回 `201`，同 ref 文件已存在且可复用返回 `200`；两者均返回 ref、locator 与文件状态。
- 请求路径 ref 与请求体中的 reservation ref 不一致、发现多份候选文件或文件绑定冲突时返回 `409`，不另选 ref。
- 文件缺失、JSONL 不可解析和 locator 越界分别返回可区分的错误，Python 记录并阻断 Run，不退回旧接口。
- 创建等待超时返回可重试的 provisioning 状态，但不向调用方返回未登记的新 ref。
- 每个错误响应不包含绝对宿主路径、JSONL 正文或内部密钥；日志用 ref、scope 和错误类别关联排查。

## schema 变更

会话权威化迁移尚未发布，按实现落地时下一未占用的编号新增。若本方案先落地，目前可用 0026。若任务效果字段扩展先占用 0026，则使用 0027 或届时的空闲编号。两项工作的编号随合入顺序变化，已发布的 0023–0025 保持原样。

新迁移在 `pi_sessions` 增加 `CREATING` 状态所需租约字段（如 owner、lease expiry、失败原因）及针对 CREATING 的 scope 部分唯一索引。保留当前 ACTIVE 部分唯一索引、generation 唯一约束和历史行。文件确认后才激活预留记录。相对 locator 迁移归入后续阶段，可另增字段或在核对完存量路径后转换现有列。

## 不一致恢复

| DB 与磁盘状态 | 处理 |
|---|---|
| DB ACTIVE、内存索引缺失、文件存在且有效 | 正常按 DB ref/locator 打开；内存 map/index 缺失不触发换代。 |
| CREATING、文件已建、HTTP 或 ACTIVE 切换响应丢失 | 同 ref 重试 PUT 并核对唯一文件；租约所有者通过条件更新完成激活。 |
| CREATING 超时、没有有效文件 | 租约过期后单一接管者沿用原 ref 和 generation；不并发分配新 ref。 |
| DB 有 ACTIVE、文件缺失或不可解析 | 曾运行过则标记损坏并阻断，人工核查历史和副作用后才能换代；不得静默创建空会话。 |
| 无 DB 行但磁盘有 JSONL | 在线请求不得扫描并自动认领；导入流程根据旧 index 和可信 scope 证据判定，否则隔离为孤儿。 |
| DB 不可用 | 新建与复用均失败闭合，不回退到 Node index。 |

### 历史导入与冲突处理

旧 `sessions.index.json` 的处理是一次性迁移，不作为线上创建的第二个权威源：

- 先只读快照并记录 checksum、条目数、路径存在性和格式错误；先输出 dry-run 报告，再执行写入。
- 每个 ref 必须全局唯一。同 ref 内容完全一致可幂等跳过；同 ref 的 Agent、scope 或路径不一致时停止该组导入并列入冲突报告。
- 导入前校验 Agent/team 归属及规范化路径。只在能够证明旧路径位于 Runtime 数据目录内时接纳；越界路径隔离，不能在线打开。
- 可确认 scope 的记录按 scope 与可信时间顺序生成 generation，保证最多一个 ACTIVE；多个候选无法可靠排序时停止该 scope，不依赖随机 DB 扫描顺序。
- 缺少 `scopeKey` 的旧 task 会话没有任务归属证据，作为 ARCHIVED 历史导入，不设 ACTIVE，也不映射到 Agent scope。
- 旧文件缺失时不能从 index 判断它是否从未开始写入；导入标记为待人工核查/损坏，不能自动创建替代会话。
- 迁移程序需在单个 scope 事务内写入并校验唯一约束；冲突回滚该 scope，不静默覆盖或合并历史行。
- 报告至少列出成功导入、幂等跳过、legacy task、缺失/损坏文件、越界路径、scope 冲突与拟选 ACTIVE。

导入结束后逐项核对 ref、scope、generation、locator 与 ACTIVE 指向。数据库成为权威后，线上路径只查询 DB；Node index 可以保留作只读诊断快照，但不得反向覆盖 DB。

## 过渡与回滚

影子期做只读盘点、备份和 dry-run 导入；Node 是唯一 allocator，DB 只跟随并比较。切换期在维护窗口暂停新 Run，确认预留与在途 Run 已处置后，将开关一次性切为 DB 权威。Node index 仅从 DB 单向生成快照或只读，不允许 v1 fallback 创建。

回滚需要维护窗口：暂停新 Run、检查并处置在途不确定副作用、从当前 DB ACTIVE 导出兼容 index、校验 locator 与 JSONL 后再将 allocator 单向切回旧 Node 版本。保留 DB 新记录，不从旧备份覆盖。**不支持双 allocator，也不支持不停机同时由 Node 与 DB 分配会话。** 回滚脚本和演练属于后续/条件触发项，切换前必须完成实际演练。

旧 task 记录缺少 scope 时只导入为归档历史，不可被后续任务复用；无可信 task 归属的 JSONL 文件隔离。曾运行过的会话文件缺失时阻断并人工核查，不自动生成新 generation。

## 配置与路径语义

`config_version` 本阶段只作审计，不因版本不匹配自动换代或拒绝打开；每次 Run 仍使用当前配置，并由 Python 按当前授权校验工具调用。模型注释与此语义需在实现时同步，避免只依赖字段注释形成另一套规则。

`session_file` 建议默认迁为相对 Runtime `dataDir` 的 locator，以支持 storage root 搬迁及路径约束；待确认后再定迁移实现。旧绝对路径只可在证明位于旧 `dataDir` 内时转换，越界项进人工冲突清单，不自动打开。

## 需要用户拍板的问题

1. **旧 task 会话导入：建议默认只归档、不续用；待确认是否接受。** 缺少 scope 的旧记录不能猜 task id 或映射成 Agent 级会话。
2. **路径定位符：建议默认将 `session_file` 迁为相对 Runtime `dataDir` 的 locator；待确认是否接受。** 越界旧路径人工核查，不自动迁入。
3. **文件丢失：建议默认曾运行过的会话文件缺失时阻断并人工核查；待确认是否接受。** 不自动新建代次来掩盖历史丢失。
4. **配置版本：建议默认 `config_version` 当前仅审计，不据其换代；待确认是否接受。** 当前授权仍逐次校验。
5. **部署模型。** V1 以单实例为产品边界。本方案按单 Node 独占 `dataDir` 设计。跨进程共享文件属于独立部署扩展，届时需要文件锁与并发验证。
6. **回滚：建议默认回滚需要维护窗口，不支持双 allocator；待确认是否接受。** 维护窗口内暂停新 Run 并由单一角色接管。

## 验收用例

- 两请求同 scope 并发首次创建，数据库仅一个有效 CREATING/ACTIVE ref；等待方取得同 ref，无第二个 JSONL。
- DB reservation 后、Node 建文件前崩溃：租约过期后单一接管者沿用原 ref/generation；Node 成功但响应丢失时重试找回同一文件。
- Node 重启且内存/index 丢失，但 DB ACTIVE 与文件有效：同 ref 恢复运行；DB 不可用时不得通过 v1/index 兜底。
- 首次运行尚未产生 JSONL 时按原 ref 初始化；曾运行后删除或损坏文件则阻断并告警，不 fallback create。
- 多份 JSONL、路径越界、ref/owner 冲突均给出明确错误，不随意择一打开。
- 同 Agent 并发 Run 至多放行一个。覆盖创建、恢复和降级分支，验证同一 JSONL 始终只有一个写入者。
- 旧 task 无 scope 导入为归档记录且不可被后续任务选为 ACTIVE；未知归属文件进入孤儿清单。
- `config_version` 改变但文件有效时沿用 ACTIVE ref；运行使用当前配置和当前 Python 工具授权。
- 维护窗口演练从 DB 导出当前映射并回滚至单一 Node allocator；校验 DB 新记录未丢失且没有双 allocator。
