# 本地测试与环境缺失项治理计划

> 状态：plan（未实施事项；文中「方案」均为待决策提案，不代表已采用）
>
> **进度更新（2026-12-01）**：P0（方案 1 + 方案 2）**已实施**，结论见 §0。
> 其余方案（3~8）仍为待决策提案。

## 0. P0 落地结论（2026-12-01 已实施）

P0 指定了「方案 1 + 方案 2 同批」，已按推荐改法落地。**这里是结论，不是提案**。

### 0.1 实测结果

| 范围 | 改前 | 改后 |
|------|------|------|
| `tests/api` | 全量 ERROR，后端 20s 内未就绪 | **101 passed / 1 failed，143s** |
| 单类后端就绪 | 超时 | **约 10~12s**（`test_system_controller` 14 例共 12.12s） |
| 后端启动日志 | 落在 PIPE，失败时读不到 | 按测试类落文件，失败可回看完整尾段 |
| `tests/integration` | 1 failed / 2 errors | 不变（tzdata、删库占用属后续批次，无回归） |
| `tests/unit` 的 Pi 相关用例 | 通过 | 通过（51 passed） |

唯一剩余失败是 `test_backup_database_returns_created_backup` 的 `WinError 32`，
属 §5.3 的「删库被占用」，本批不动。

### 0.2 实际改了什么

1. 新增 `tests/support/driver_injection.py`：驱动替身的**单一来源**，同时提供
   `host_loop_driver_patch()`（进程内）与 `install_host_loop_driver()`（子进程）。
2. 新增 `tests/support/backend_bootstrap/sitecustomize.py`：后端子进程启动期注入。
   两道闸门 `TEAMAGENT_ENV=test` + `TEAMAGENT_TEST_DRIVER_INJECTION=1`，不影响开发实例。
3. `tests/base.py._start_backend`：`PYTHONPATH` 改为 `backend_bootstrap:repo根:src`
   三段（**必须带 repo 根**，否则 `import tests.support` 失败）；日志改为重定向到
   `%TEMP%/teamagent_backend_logs/backend_{worker}_{port}_{测试类}.log`。
4. `tests/base.py` 的 `_read_process_output` 改读日志文件；`_tail_text` 仍负责取尾段。
5. `tests/conftest.py` 改为复用 `host_loop_driver_patch()`，删除重复实现。

### 0.3 执行中才暴露的两件事（原计划未预见）

**一、日志文件不能只按端口命名。**
首轮全量跑仍有 18 个 setup ERROR，且失败信息是「（无输出）」。原因是所有测试类
共用 18080，后一个类启动时截断了前一个类的日志，失败现场被覆盖。
补 `owner`（测试类名）后才暴露真正原因，也才让「日志可回看」这个改造目标真正成立。

**二、`tests/api` 的夹具停在 Pi-only 重构之前。**
`tests/api` 里 16 处 `"driver": "native"`、2 条旧错误文案。Pi-only 重构 `ccab5500`
**完全没改 `tests/api`**——因为那时这套测试根本起不来，问题一直被掩盖。
P0 打通启动链路后立刻暴露：`native` 已不是合法枚举值，请求被 pydantic 拒成 500。

> 这印证了 §5.1 的判断：「半修会把问题伪装成别的问题」。只修配置或只修管道，
> 都只会看到这批夹具漂移，而看不到「启动链路本身已经通了」。

修复：`driver` 统一为 `pi`；`test_init_controller` 的两条文案断言对齐
`systemController.py:49` 与 `schedulerService.py:131` 的现行文案。

### 0.4 仍然存在的覆盖缺口

§5.1 提到的「Pi 驱动 + 房间轮次 + HTTP 组合无覆盖」**依然成立**：注入替身后，
`tests/api` 验证的是宿主循环，不是真实 Pi 装配。这条待补的 API 级 Pi 用例
仍是待办，不能默认它已被测到。

## 1. 为什么有这份文档

本轮排查（2026-12-01，Windows 开发机）在「改动前先跑一遍基线」这一步就卡住了：`tests/api` 全量无法就绪，单元测试在本机有 86 条失败。这意味着两件事同时失真：

- **本机无法自证不回归**：改完代码跑测试，绿不了，也就判断不了是改坏了还是本来就不行。
- **CI 门禁状态不明**：`tests/api` 的失败不是 Windows 专属，Linux 上同样会红；但 CI 只有 ubuntu，从未在 Windows 跑过，「红」与「没跑」容易混为一谈。

产品 V1 第 3 批（Project/Repository、Worktree、审查与本地集成）全部是 HTTP 接口与状态机，验收手段就是 `tests/api`。**没有可用的 API 测试，第 3 批做完也无法验收。** 所以本计划把这批环境与测试基建问题排在第 3 批之前。

本文件只写**待决策的方案与验证标准**，不写「已实现」。落地后结论要回写到 `.docs/current/07_test/`，本文件按 `plans/backlog/README.md` 的规则归档。

## 2. 证据分级

本文沿用 [local_env_selfcheck.md](../../current/07_test/local_env_selfcheck.md) 的证据约定，每条结论标注：

- **【已验证】**：本轮本机实际跑过，命令与输出见 §8。
- **【代码推演】**：只读代码得出，未实跑。

凡涉及「会不会影响 X」的断言，都必须落在其中一档。**没有标注的句子不得当结论使用。**

## 3. 现状证据

### 3.1 基线统计【已验证】

| 范围 | 结果 | 判定 |
|------|------|------|
| `tests/unit` | 86 failed / 1561 passed / 45.23s | 失败全部集中在 4 类 Windows 差异，见 §3.2 |
| `tests/integration` + `tests/lifecycle` | 2 failed / 821 passed / 1 xfailed / 2 errors / 70.61s | 路径断言 + 删库占用 + 缺 tzdata，见 §3.3 |
| `tests/api` | 13 个目录、20 处 `requires_backend = True` 全部无法就绪 | 与平台无关，Linux 同样红 |
| `mypy --platform linux` | 0 error / 174 files | CI 口径为绿 |
| `mypy`（Windows 默认） | 2 error，均在 `dockerCli.py` | win32 缺少 `os.killpg` / `SIGKILL` |
| `ZoneInfo("UTC")` | `ZoneInfoNotFoundError` | 缺 `tzdata`，见 §5.7 |
| 前端 `vue-tsc` / `vitest` / `build` | 0 error / 486 passed / 成功 | 绿 |
| `pi-runtime` `tsc` | 0 error | 绿 |
| `pi-runtime/scripts/smoke.mjs` | 协议断言全过，收尾 `kill ESRCH` 崩溃 | 脚本可移植性问题 |
| `scripts/verify_versions.py` | 全部 0.5.1 一致 | 绿 |

### 3.2 单元测试 86 条失败的分类【已验证】

按失败文件归组（同一份 `tests/unit` 输出统计）：

| 类别 | 失败数 | 性质 |
|------|--------|------|
| `containerService/`（`test_container_lifecycle` 30、`test_docker_cli` 13、`test_container_core` 12、`test_inspect_semantics` 11、`test_container_note` 9、`test_container_bulk_delete` 3） | 78 | 假 docker 脚本以 `#!/bin/sh` 开头，Windows 报 `OSError: [WinError 193] %1 不是有效的 Win32 应用程序`。**测试替身不可移植**，可豁免 |
| `test_container_exec_service.py` | 2 | **生产代码缺陷**：`_safe_rel_path` 的 `..` 检查在 win32 失效（§5.8）。不是断言问题 |
| `test_config_loading_env_workspace.py` | 4 | 路径分隔符断言（`data\data.db` vs `data/data.db`、`/tmp/workspaces\default`），Linux 上通过 |
| `teamService/test_team_agent_reload.py` | 2 | 路径分隔符断言 |

**关键判断**：86 条里只有 **78 条可豁免**（测试替身依赖 POSIX shell）。剩下 8 条分两类：**6 条是测试写法**（断言把 `/` 固化了，Linux 上通过），**2 条是生产代码缺陷**（`_safe_rel_path`，§5.8）。笼统说「Windows 上 86 条红」会把后者一起掩盖掉。

### 3.3 集成与生命周期 4 项失败【已验证】

| 用例 | 表现 | 归入 |
|------|------|------|
| `integration/test_funcToolService/test.py::TestRunToolCall::test_run_tool_call_basic` | `get_time` 返回「未知时区: UTC」 | §5.7「缺失 tzdata」，**产品缺陷**，非平台差异 |
| `lifecycle/backend/test_backend_main_shutdown.py::test_main_waits_for_shutdown_event_and_runs_cleanup` | `/tmp/test.db` 被解析成 `C:\tmp\test.db` | §5.3「路径断言」类 |
| `integration/test_persistence_service/test_restore.py`（2 项 setup/teardown ERROR） | `PermissionError: [WinError 32]` 删除被占用的 `/tmp/teamagent_tests_*.db` | §5.3「删库占用」类 |

**注意第一条**：它**不是**平台差异。这一条是 `ZoneInfo("UTC")` 在本机抛 `ZoneInfoNotFoundError`，`get_time` 的 `except Exception` 把它转成了「未知时区」。放到 Linux CI 上会通过（ubuntu 自带 tzdata），但**任何不装 tzdata 的镜像都会复现**，见 §5.7。与 `_safe_rel_path`（§5.8）一样，它属于「看起来像平台问题、实际是代码/依赖问题」的一类。

其余 2 项（路径断言、删库占用）与 unit 的失败同源，方案 3 的两类真修应同时覆盖 `tests/unit`、`tests/integration`、`tests/lifecycle`，不要只在 unit 里改。

## 4. 影响评估

| 编号 | 项 | 影响面 | 严重度 | 是否阻断 |
|------|----|--------|--------|----------|
| P0-1 | `tests/api` 无法就绪 | CI 必跑项；13 个目录 20 处后端启动 | 阻断 | 是 |
| P0-2 | 后端子进程 `stdout=PIPE` 无人读 | 与 P0-1 叠加，Linux 亦成立 | 阻断 | 是 |
| P1-3 | Windows 86 条单测失败 | 本机拿不到绿灯基线 | 高 | 否（CI 只跑 ubuntu） |
| P1-4 | mypy Windows 原生报错 | 本机门禁失效 | 中 | 否 |
| P1-7 | 缺 `tzdata`，`get_time` 时区解析失败 | Agent 运行时会真实返回「未知时区」；精简镜像同样命中 | 高 | 否（CI 环境自带，掩盖了它） |
| P1-7b | `_safe_rel_path` 的 `..` 检查在 win32 失效 | 当前容器侧不可利用，宿主执行路径下成真实逃逸 | 中（潜在） | 否 |
| P2-5 | `scripts/*.sh` 在 Windows 跑成系统 Python | 本机无跑测入口 | 中 | 否 |
| P2-6 | `smoke.mjs` Windows 崩溃 / 缺 Docker、Go、Rust、WSL | 容器 e2e、Tauri 无法本机验证 | 中 | 否（依赖外部安装） |

### 4.1 关于 P0-1 的一个推算【代码推演】

`tests/api` 有 20 处 `requires_backend = True`，`tests/base.py` 的 `_BACKEND_READY_TIMEOUT = 20`。若每处都走满超时，串行即 400 秒；`.github/workflows/test.yml` 的 job 上限是 `timeout-minutes: 5`（300 秒）。即使 `-n auto` 切片，也只是把总时长压到上限附近。

**所以：按当前代码，这条 job 不可能稳定变绿。** 这是从配置与常量推算的，未在 CI 实测——本机没有 GitHub 访问权限，也未观测到 CI 运行记录。作为对照，`.docs/current/development.md` 记录的串行全量是「约 13 分钟」，与上述量级一致。

## 5. 方案

### 5.1 方案 1：`tests/api` 启动链路（P0，与方案 2 同批）【已实施，见 §0】

#### 根因（两层，缺一不可）

**第一层，配置**：`tests/config/setting.json` 没有 `pi_runtime` 段，`PiRuntimeConfig.enabled` 默认 `False`，`piRuntimeService.startup()` 直接 return，然后 `PiAgentDriver.startup()` 在 `piDriver.py:143` 抛 `TogoException: Pi 驱动缺少运行时地址或内部 token`，子进程退出。【已验证】

**第二层，架构**：只补配置是半修。`tests/api` 的断言依赖房间轮次与消息推送，而 Pi 驱动的循环在 Node 里（`host_managed_turn_loop=False`），`patch_infer` 够不到。更关键的是：`tests/conftest.py` 的驱动替身 `HostLoopTestDriver` 只在 **pytest 进程内** patch 工厂，而后端是**另一个解释器**，拿不到这次 patch。【代码推演，与 §8 实验一致】

所以只加 `pi_runtime.enabled=true` 会把「缺少运行时」换成「fake 模式无剧本空转」，测试仍然过不了。

#### 推荐改法

1. 新增 `tests/support/backend_bootstrap/sitecustomize.py`，只做一件事：把 `build_agent_driver` 指向 `HostLoopTestDriver`。注入逻辑与 `tests/conftest.py` 抽成同一个公共函数，两边复用，保持单一来源。
2. `tests/base.py._start_backend` 把该目录前置进 `env["PYTHONPATH"]`，**并把仓库根目录一并加入**——替身在 `tests.support` 包下，只加 `tests/` 会 `ModuleNotFoundError: No module named 'tests.support'`【已验证，第一次实验即踩到】。
3. 与方案 2 同批做，否则就绪仍会被管道阻塞拖长。

#### 必须同时补的覆盖缺口

替身接入后，**「Pi 驱动 + 房间轮次 + HTTP」这个组合就没有任何测试覆盖了**。建议保留或新增一个 API 级用例：真实 Node 运行时 + fake 剧本 + `finish_action`，跑通一次「POST 消息到终态」的完整链路，作为该链路唯一的回归保护。不补的话，要在 `.docs/current/07_test/` 显式记成已知空白，不能默认它被测到了。

#### 验证标准

- `pytest tests/api -q` 全绿。
- 单个测试类的后端就绪时间 < 15s（当前基线：注入替身后实测 9.7s）。
- 抽查 `test_ws_controller`、`test_room_controller`、`test_system_controller` 三个目录。

#### 风险

替身替换了生产驱动装配，`tests/api` 从此不再验证真实 Pi 装配路径。补偿手段见上一条覆盖缺口。

#### 备选（不推荐）

只补 `tests/config/setting.json` 的 `pi_runtime` 段。成本最低，但如上所述属半修，反而会把问题伪装成「配置修好了但还是红」，浪费排查时间。

---

### 5.2 方案 2：子进程输出管道（P0，与方案 1 同批）【已实施，见 §0】

#### 根因

`tests/base.py:520` 用 `stdout=subprocess.PIPE`，但只在**失败分支**才调用 `_read_process_output`。后端启动日志实测 8.1KB，超过管道缓冲（Windows 4~8KB，Linux 64KB）后子进程阻塞在写日志，永远走不到 `listen`；测试侧却在死等端口。

对照实验【已验证】：

| 条件 | 结果 |
|------|------|
| `stdout=PIPE` + 有读线程 | 13.3s 就绪，读到 8192 字节 |
| `stdout=PIPE` + 无读线程 | 25s 未就绪，读到 0 字节 |

**Linux 上同样成立**，只是缓冲更大、触发更晚——这也是为什么它长期没被发现。

#### 推荐改法

`_start_backend` 改为重定向到临时文件（按 worker 区分路径，避免 xdist 并行互相覆盖），`_read_process_output` 改读该文件并在失败时 tail 最后 N 行。顺带修好一个现存缺陷：现在 `_tail_text` 读 PIPE 时进程已退出，缓冲可能已丢，失败信息本就不完整。

#### 验证标准

改造后，§8 那组无读线程对照实验应在 15s 内就绪。

---

### 5.3 方案 3：Windows 单元测试基线（P1）【部分完成：跳过与路径断言已做，`WinError 32` 未真修】

按 §3.2 的三类分别处理，口径不同：

| 类别 | 数量 | 处理 | 理由 |
|------|------|------|------|
| `containerService/` 假 docker 脚本 | 78 | `pytest.mark.skipif(os.name != "posix")` | 替身依赖 POSIX shell；真实容器验证在 CI ubuntu 的 `container-e2e.yml` |
| 路径分隔符断言 | 6 unit + 1 integration/lifecycle | **真修**：断言改用 `Path` / `os.path.join` 比较 | 是测试写法把平台差异固化了，Linux 上通过 |
| `WinError 32` 删库被占用（`tests/base.py:485`） | 2（均在 integration） | **部分完成**：已加有限次重试并让重试耗尽后报错；但**实测重试仍失败**，说明不是瞬时占用，而是进程内有未关闭的 aiosqlite 连接 | 不能用 `suppress` 吞掉；也不能靠加长重试掩盖，须定位泄漏连接（见本节「未解决」） |
| `_safe_rel_path` 的 `..` 失效 | 2 | **修生产代码**，见 §5.8 | 是真实缺陷，不是测试写法问题 |

#### 一个必须区分的反例：`_safe_rel_path`

`tests/unit/service/test_container_exec_service.py` 的 2 条失败看似也是「路径分隔符断言」，实为**生产代码缺陷**，已单列为 §5.8。这里只强调区分方法：

- 判断标准不是「测试报了路径」，而是**换到 POSIX 平台上这条测试会不会通过**。
- `assert resolved == "/tmp/workspaces/default"` 这类断言在 Linux 上通过、在 Windows 上因分隔符失败 → 测试写法问题。
- `_safe_rel_path("../x")` **在 Linux 上会抛异常、在 Windows 上不抛** → 生产代码在不同平台行为不一致，是缺陷。

同一句「路径相关失败」背后是两种完全不同的东西，只看失败信息分不出来，必须看被测函数的行为。

#### 验证标准与实测

- `pytest tests/unit -q`：Windows 上 1504 passed / 146 skipped / 0 failed；Linux 上 1650 passed（POSIX 不触发容器组跳过），两者均为 0 失败。
- `tests/integration` + `tests/lifecycle`：本机仍有 `test_restore.py` 2 项 setup/teardown ERROR，均为 `WinError 32`（同 §5.3 表格末条），**未达「2 failed + 2 errors 降到 0」的原目标**。

#### 未解决：`cleanup_sqlite_files` 的 `WinError 32`

- 现象：`tests/integration/test_persistence_service/test_restore.py` 2 条 setup/teardown ERROR；`tests/api` 的 `test_backup_database_returns_created_backup` 同源。
- 已排除：`git stash` 掉 `tests/base.py` 后现象不变，**不是本轮引入**，是既有缺陷；重试 10×0.2s 仍失败，说明不是瞬时占用。
- 线索：`_get_test_db_path()` 按测试类哈希固定路径，同目录类复用同一 db 文件；`%TEMP%` 下大量 `teamagent_tests_*.db` 说明清理从未成功；测试进程退出后文件可删，占用来自**进程内**未关闭的 aiosqlite 连接。`ormService._reset()` 只 `aio_close()` + `unbind_database()`，`SqlitePoolBackend.close()` 只遍历 `self._connections`，若某连接 acquire 后 release 前被取消则不会进 close 列表。
- **判定：属「真修」，不要 skip。** 下一步方向是在 `SqlitePoolBackend` 增加关闭后断言（`_acquired_count == 0`）把泄漏定位到具体 service，而不是继续加长重试。

#### 明确不做

不为了让数字变绿而把 6 条路径断言也 skip 掉。跳过它们等于承认「Windows 上路径拼接不可测」，而路径拼接恰恰是跨平台 bug 的高发区——`_safe_rel_path` 已经证明了这个判断：同一类疑似的「路径断言失败」里就藏着一条真实缺陷。

---

### 5.4 方案 4：`killpg` 与 mypy（P1）【已实施】

#### 根因

`dockerCli.py:204` 的 `os.killpg` / `signal.SIGKILL` 在 win32 不存在。运行期已有 `except Exception` 兜住，但代价是每次都在日志里留一条 warning，且本机门禁报红。

#### 推荐改法

改成显式能力判断，而不是靠异常兜底：

```python
if hasattr(os, "killpg"):
    os.killpg(process.pid, signal.SIGKILL)
else:
    process.kill()
```

比 `--platform linux` 或行内 `type: ignore` 更干净：**它同时修正了行为**——Windows 上不再往日志写无意义的 warning，也不再有「杀组失败」的假告警干扰真实故障排查。

#### 验证标准

Windows 默认参数下 `python -m mypy --config-file mypy.ini` 0 error；`--platform linux` 仍 0 error。

---

### 5.5 方案 5：跨平台脚本入口（P2）

三处「本机没有对等入口」，都不是代码缺陷：

1. **路径探测**：`scripts/run_mypy.sh` / `run_tests.sh` 只认 `.venv/bin`，Windows 是 `.venv/Scripts`。参照已有的 `scripts/windows/run_in_frontend.bat` 先例，补 `.venv/Scripts` 分支或补 `.ps1`。
2. **pip 兜底失效**：`run_mypy.sh:24` 的 `"$PIP_BIN" list` 在 uv 建的 venv 上会失败（该 venv 无 pip）。改用 `uv pip list`，或退化成 `python -c` 读 `importlib.metadata`。
3. **`smoke.mjs:143`**：`process.kill(-child.pid, "SIGKILL")` 依赖 POSIX 进程组。按平台分支，Windows 用 `child.kill()`。崩溃恢复之前的所有协议断言都已通过，属脚本可移植性问题。

#### 验证标准

Git Bash 与 PowerShell 下脚本都指到 `.venv` 的 Python；`node scripts/smoke.mjs` 在 Windows 退出码 0。

---

### 5.6 方案 6：本机缺失的外部工具（P2，不涉及代码）

当前缺失：Docker、Go、Rust、WSL、make、PATH 上的 bash（`C:\Program Files\Git\bin\bash.exe` 存在但不是默认）。

影响：`tests/e2e`、`container-e2e.yml`、`tauri` 打包在本机都无法验证，`agent_container` 只能保持关闭。

**这一项是环境安装，不是代码改动**，因此不进提交。是否安装取决于是否需要在本地跑容器 e2e 与桌面打包；不需要的话，接受「这两块只在 CI 验证」并在 `.docs/current/07_test/` 记录即可。

另有一项属于「本机装一个包就能好」，但与上面的工具链不同，它暴露的是**依赖声明缺失**：

### 5.7 方案 7：`tzdata` 依赖缺失（P1，产品缺陷）【已实施】

#### 根因

`src/service/funcToolService/tools.py:73` 用 `ZoneInfo(timezone)` 解析模型传入的 IANA 时区名。CPython 在 Linux/macOS 上读系统 tz 数据库，在 **Windows 上没有系统 tz 数据库**，必须装 `tzdata` 包，否则 `ZoneInfo("UTC")` 抛 `ZoneInfoNotFoundError`。

本机实测：

```
>>> ZoneInfo("UTC")
ZoneInfoNotFoundError 'No time zone found with key UTC'
```

`get_time` 的 `except Exception` 把它转成了 `{"success": False, "message": "未知时区: UTC"}`——**模型会看到「未知时区」而不是「服务器缺时区数据库」**，这个错误信息会直接误导 Agent 放弃调用。

#### 为什么算产品缺陷，而不是本机环境问题

- `requirements.txt` 里**没有** `tzdata`。
- Dockerfile 用 `apt-get install`，基础镜像若不带 tzdata 同样会复现。也就是说：**任何精简镜像都会命中**，不只是 Windows。
- Linux CI 通过只是因为 `ubuntu-latest` 恰好自带系统 tz 数据库，属于环境巧合，不是代码正确。

#### 推荐改法

1. `requirements.txt` 增加 `tzdata; sys_platform == "win32"`（Linux 有系统库时不必强制装；也可无条件加，代价约 350KB，换取行为一致）。
2. `get_time` 的异常分支不要用「未知时区」掩盖环境问题：区分 `ZoneInfoNotFoundError`（配置/环境错误）与其他异常，前者提示要装 `tzdata`。
3. 补一条单测：断言 `ZoneInfo("UTC")` 可用，或在缺 tzdata 时给出可诊断的错误。

#### 验证标准

`pytest tests/integration/test_funcToolService -q` 的 `test_run_tool_call_basic` 通过；Windows 与 Linux 均能解析 `UTC`、`Asia/Shanghai`。

#### 注意

这条**不属于**「Windows 差异可豁免」。它和第 1~5 项不同：前者是测试写法或脚本问题，这条是运行时会真实影响 Agent 行为的依赖缺失。建议优先于方案 3 处理——它一条命令就能修，且修完能让集成基线少一个假红的干扰项。

### 5.8 方案 8：`_safe_rel_path` 的 `..` 检查在 win32 失效（P1，产品缺陷）【已实施】

#### 根因

`src/service/containerExecService.py:293-301`：

```python
normalized = os.path.normpath(cleaned)
if normalized == ".." or normalized.startswith("../"):
    raise TogoException(...)
return normalized
```

`os.path.normpath` 在 win32 上把 `/` 归一成 `\`，于是：

- `"../other-agent/secret.txt"` → `"..\\other-agent\\secret.txt"`，`startswith("../")` 为假
- `"a/../../b"` → `"..\\b"`，`== ".."` 为假

两条都放行了。**`..` 逃逸检查在 Windows 上整体失效。**

#### 危害评估【代码推演】

当前不可直接利用，原因有两条：

1. 该路径最终拼进 `sh -lc` 在**容器内**执行（`run_in_container` 固定 `-w CONTAINER_SELF_MOUNT_PATH`），Linux 容器把 `\` 当普通文件名字符，`..\other-agent` 会被当成一个字面目录名，不构成上跳。
2. `agent_container.enabled` 默认关闭。

但这是**路径校验逻辑本身坏了**，而不是「容器恰好挡住了」。一旦出现宿主执行分支（代码里已有 `ExecEnv.HOST` 概念）或换个能解释反斜杠的执行器，立刻成为真实逃逸。属于必须修的类型。

#### 推荐改法

容器路径是 POSIX 语义，校验就应该用 POSIX 语义：

```python
import posixpath
normalized = posixpath.normpath(cleaned)
if normalized == ".." or normalized.startswith("../"):
    raise TogoException(...)
```

同时拒绝反斜杠（容器里 `\` 不是分隔符，出现它要么是笔误要么是在试探），并补两个平台都跑的回归用例。

#### 验证标准

`pytest tests/unit/service/test_container_exec_service.py -q` 全绿；手工确认 `../x`、`a/../../b`、`..\\x` 三种写法在两个平台都被拒。

#### 与方案 3 的关系

这 2 条失败**不能**归进「路径分隔符断言，改测试即可」。它和那 6 条的区别是：那 6 条是断言写法，这条是生产代码。

## 6. 实施顺序

| 批次 | 内容 | 为什么这个顺序 |
|------|------|----------------|
| 1 | 方案 1 + 方案 2（同批）**已完成** | 互相依赖：只修配置不修管道，就绪时间仍被缓冲拖住，看起来像没修好。修完才有可信的 API 基线，也是 CI 变绿的前提 |
| 2 | 方案 7（tzdata）+ `_safe_rel_path` 修复 **已完成** | 都是一条依赖 / 一处逻辑，成本极低；先做掉可以少两个假红项干扰后续判断，且后者是真实缺陷 |
| 3 | 方案 3 **部分完成**（跳过与路径断言已做；`WinError 32` 待定位连接泄漏） | 本机 unit 基线。skip 与真修分开提交，避免「一提交里既有豁免又有修复」难以审阅 |
| 4 | 方案 4 **已完成** | 一次改动同时解决行为与类型，成本最低，可随时插入 |
| 5 | 方案 5 | 开发体验，可与 2、3 并行，不阻塞任何验收 |
| - | 方案 6 | 按需，独立于以上全部 |

## 7. 与产品 V1 路线图的关系

本计划**不改变** [roadmap.md](../roadmap.md) 第 3/4/5 批的内容与顺序，但第 1、2 批（即方案 1 + 2）是第 3 批的**前置**：

- 第 3 批是 Project/Repository、Worktree、审查与本地集成，全是 HTTP 接口与状态机。
- 验收手段是 `tests/api`。当前 `tests/api` 全红，等于没有回归网。
- 因此顺序应为「方案 1 + 2 → 第 3 批」，而不是把两者并行。

方案 3、4、5 不与任何产品批次冲突，属本机开发体验，随时可做。

## 8. 附录：本轮实测命令与输出

### 8.1 单元测试分类统计【已验证】

```powershell
$env:PYTHONPATH="src"; .\.venv\Scripts\python.exe -m pytest tests/unit -q
```

```
86 failed, 1561 passed in 45.23s
```

按失败文件归组：

```powershell
Get-Content unit.log | Select-String -Pattern "^FAILED" |
  ForEach-Object { ($_.Line -split "::")[0] -replace "^FAILED ","" } |
  Group-Object | Sort-Object Count -Descending
```

```
Count Name
   30 tests/unit/service/containerService/test_container_lifecycle.py
   13 tests/unit/service/containerService/test_docker_cli.py
   12 tests/unit/service/containerService/test_container_core.py
   11 tests/unit/service/containerService/test_inspect_semantics.py
    9 tests/unit/service/containerService/test_container_note.py
    4 tests/unit/service/test_config_loading_env_workspace.py
    3 tests/unit/service/containerService/test_container_bulk_delete.py
    2 tests/unit/service/test_container_exec_service.py
    2 tests/unit/service/teamService/test_team_agent_reload.py
```

### 8.2 `tests/api` 后端启动对照【已验证】

同一份 `tests/config/setting.json`（未修改仓库文件），仅改变启动方式，各起一个隔离子进程：

| 条件 | 结果 |
|------|------|
| 原样配置，`stdout` 重定向到文件 | 4.8s 退出，`TogoException: Pi 驱动缺少运行时地址或内部 token` |
| 配置加 `pi_runtime.enabled=true, model_mode=fake` | 8.6s 就绪，`/system/status.json` 返回 200 |
| 配置不变，`PYTHONPATH` 前置 `sitecustomize` 注入 `HostLoopTestDriver` | 9.7s 就绪，`/agents/list.json` 正常 |

### 8.3 管道阻塞对照【已验证】

同一条启动路径，只改变是否读取子进程 `stdout`：

```
drain=True  ready=True  elapsed=13.3s drained_bytes=8192
drain=False ready=False elapsed=25.4s drained_bytes=0
```

### 8.4 `requires_backend` 分布【已验证】

```powershell
Get-ChildItem tests/api -Recurse -Filter "test.py" |
  Select-String -Pattern "requires_backend = True" | Measure-Object
```

```
Count: 20
```

覆盖 13 个测试目录，其中 6 个目录自带 `config/setting.json`（`auth`、`demo_mode`、`init`、`llm_service`、`room`、`system`），其余 7 个走 `tests/config/` 公共配置。

### 8.5 集成与生命周期全量【已验证】

```powershell
$env:PYTHONPATH="src"; .\.venv\Scripts\python.exe -m pytest tests/integration tests/lifecycle -q
```

```
2 failed, 821 passed, 1 xfailed, 2 errors in 70.61s (0:01:10)
```

4 个失败项：

```
FAILED tests/integration/test_funcToolService/test.py::TestRunToolCall::test_run_tool_call_basic
FAILED tests/lifecycle/backend/test_backend_main_shutdown.py::test_main_waits_for_shutdown_event_and_runs_cleanup
ERROR  tests/integration/test_persistence_service/test_restore.py::TestPersistenceRestoreIntegration::test_room_requires_explicit_start_before_scheduler_runs
ERROR  tests/integration/test_persistence_service/test_restore.py::TestPersistenceRestoreIntegration::test_restore_runtime_state_recovers_room_and_agent_history
```

### 8.6 `tzdata` 缺失复现【已验证】

```powershell
.\.venv\Scripts\python.exe -c "from zoneinfo import ZoneInfo; ZoneInfo('UTC')"
```

```
ZoneInfoNotFoundError: 'No time zone found with key UTC'
```

`get_time` 走 `except Exception` 分支，返回：

```json
{"success": false, "message": "未知时区: UTC"}
```

即：**「服务器缺时区数据库」被报成「用户传错了时区」**。

### 8.7 `_safe_rel_path` 在 win32 放行 `..`【已验证】

```powershell
$env:PYTHONPATH="src"; .\.venv\Scripts\python.exe -c "
from service import containerExecService as c
for p in ['../other-agent/secret.txt','a/../../b','src/main.py']:
    print(repr(p), '->', repr(c._safe_rel_path(p)))
"
```

```
'../other-agent/secret.txt' -> '..\\other-agent\\secret.txt'
'a/../../b'                 -> '..\\b'
'src/main.py'               -> 'src\\main.py'
```

前两条应抛 `TogoException`，实际均放行。

## 9. 待决策项

以下问题不决定，方案无法开工。**本轮不决策，仅登记。**

1. 方案 1 采用哪种修法：注入测试驱动 / 只补配置 / 两者都做 / `tests/api` 按能力 skip。
2. 是否接受「`tests/api` 不再验证真实 Pi 装配」，以及是否补那条 API 级 Pi 用例。
3. 方案 3 的口径：容器类 skip + 路径类真修（推荐），还是三类全真修；`_safe_rel_path` 是否同批修。
4. 方案 1、2 是否必须同批，还是允许先修配置观察效果。
5. 提交粒度：每个方案单独提交，还是合并。
6. 方案 6 是否在本机安装 Docker / Go / Rust / WSL。
7. `tzdata` 是否无条件加入 `requirements.txt`，还是限定 `sys_platform == "win32"`。

## 10. 不在本计划范围内

- `src/backend_main.py` 的 `except (..., OSError)` 放宽（已随 `0ad372b0` 进入仓库）。它在 Windows 上修好了误报，但 POSIX 上 `PermissionError` 也是 `OSError` 子类，会被当成「可启动」而放过第二个实例。**已记录到 [pitfalls/backend-main-single-instance-oserror.md](../../note/pitfalls/backend-main-single-instance-oserror.md)**，并已按平台分拆异常修正（`PermissionError` 拒绝、其余 `OSError` 放行），回归用例见 `tests/lifecycle/backend/test_backend_main_single_instance.py`。
- 产品 V1 第 3/4/5 批的任何功能实现。
- 多账号、RBAC、人类团队管理（不在产品范围内）。
