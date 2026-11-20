/**
 * Pi Runtime HTTP 服务（内部接口，回环地址 + token 鉴权）。
 *
 * 刻意不引入 Web 框架：手写路由可以省掉一整套依赖，
 * 也让“哪些接口对外可见”在代码里一眼看清。
 */

import { createServer, type IncomingMessage, type ServerResponse } from "node:http";
import { loadConfig, tokenMatches, type RuntimeConfig } from "./security/runtimePolicy.js";
import { resolveModel, type ResolvedModel } from "./models/modelResolver.js";
import { SessionRegistry } from "./sessions/sessionRegistry.js";
import { EventAdapter } from "./runs/eventAdapter.js";
import { RunRegistry, executeRun, type RunStatus, type StartRunInput } from "./runs/runExecutor.js";
import { RunEventStore } from "./runs/runEventStore.js";
import { fetchToolSchemas } from "./tools/togoBridge.js";

/** 单次请求体的最大大小；大请求拒绝以限制服务端内存占用。 */
const MAX_BODY_BYTES = 4 * 1024 * 1024;

/** 只有终态才能删除整个缓冲；QUEUED、CLAIMED、SETTLING 还可能生成事件。 */
const SETTLED_RUN_STATUSES = new Set<RunStatus>(["SUCCEEDED", "FAILED", "CANCELLED", "NEEDS_RECONCILIATION"]);

/** 匹配单个已编码 ID，并把事件确认识别为独立子路由。 */
const RUN_ROUTE = /^\/internal\/v1\/runs\/([^/]+)(\/events\/ack|\/events|\/abort|\/steer|\/compact)?$/;

interface RuntimeContext {
  readonly config: RuntimeConfig;
  readonly resolved: ResolvedModel;
  readonly sessions: SessionRegistry;
  readonly runs: RunRegistry;
  /** 独立于内存登记表，使重启后仍能读取原进程留下的缓冲。 */
  readonly runEvents: RunEventStore;
}

/** 读取 JSON 请求体。超过上限直接断开，避免内存被大请求吃掉。 */
async function readJsonBody(req: IncomingMessage): Promise<Record<string, unknown>> {
  const chunks: Buffer[] = [];
  let total = 0;
  for await (const chunk of req) {
    const buf = chunk as Buffer;
    total += buf.length;
    if (total > MAX_BODY_BYTES) {
      throw new Error("请求体过大");
    }
    chunks.push(buf);
  }
  if (total === 0) {
    return {};
  }
  return JSON.parse(Buffer.concat(chunks).toString("utf-8")) as Record<string, unknown>;
}

/** 统一序列化 JSON 响应，保证接口使用一致的内容类型和长度头。 */
function sendJson(res: ServerResponse, status: number, payload: unknown): void {
  const body = JSON.stringify(payload);
  res.writeHead(status, {
    "content-type": "application/json; charset=utf-8",
    "content-length": Buffer.byteLength(body),
  });
  res.end(body);
}

/** 鉴权：除健康检查外所有接口都要内部 token。 */
function authorized(config: RuntimeConfig, req: IncomingMessage): boolean {
  const header = req.headers["x-internal-token"];
  const presented = Array.isArray(header) ? header[0] : header;
  return tokenMatches(config.token, presented);
}

/** 启动单个 run（异步执行，HTTP 立即返回 accepted）。 */
async function handleStartRun(
  ctx: RuntimeContext,
  body: Record<string, unknown>,
  res: ServerResponse,
): Promise<void> {
  const runId = String(body.run_id ?? "");
  const sessionRef = String(body.session_ref ?? "");
  if (!runId) {
    sendJson(res, 400, { status: "rejected", message: "run_id 必填" });
    return;
  }
  const session = ctx.sessions.get(sessionRef);
  if (!session) {
    sendJson(res, 404, { status: "rejected", message: `未知 session_ref: ${sessionRef}` });
    return;
  }

  // 幂等：同一 run_id 重复提交返回既有状态，不重复执行。
  const existing = ctx.runs.get(runId);
  if (existing) {
    sendJson(res, 200, { status: "duplicate", run_id: runId, run_status: existing.status });
    return;
  }

  // 重启后也认已有缓冲，防止同一个 run 从 seq=1 重新写入旧记录。
  if (ctx.runEvents.count(runId) !== undefined) {
    sendJson(res, 200, { status: "duplicate", run_id: runId, run_status: "ARCHIVED" });
    return;
  }

  const adapter = new EventAdapter(runId, ctx.runEvents);
  const state = ctx.runs.create(runId, adapter);
  adapter.append("run.queued", { sessionRef });

  const backendBaseUrl = String(body.backend_base_url ?? "");
  const input: StartRunInput = {
    runId,
    sessionRef,
    sessionFile: session.file,
    prompt: String(body.prompt ?? ""),
    systemPrompt: String(body.system_prompt ?? "你是一个多 Agent 团队中的成员。"),
    leaseEpoch: Number(body.lease_epoch ?? 0),
    backendBaseUrl,
    internalToken: ctx.config.token,
    cwd: session.cwd,
    dataDir: ctx.config.dataDir || session.cwd,
    fakeScript: body.fake_script as StartRunInput["fakeScript"],
  };

  // 工具清单先向 Python 要：拿不到就不启动，避免跑一轮"无工具可用"的空转。
  let toolSchemas;
  if (backendBaseUrl) {
    try {
      toolSchemas = await fetchToolSchemas({
        backendBaseUrl,
        runId,
        leaseEpoch: input.leaseEpoch,
        internalToken: ctx.config.token,
      });
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      // 同步回滚内存和磁盘登记：尚未接受的请求仍可用同一 run_id 重试。
      state.status = "FAILED";
      ctx.runEvents.ack(runId, Number.MAX_SAFE_INTEGER, true);
      ctx.runs.remove(runId);
      sendJson(res, 502, { status: "rejected", message });
      return;
    }
  }

  const withTools: StartRunInput = { ...input, toolSchemas };

  sendJson(res, 202, { status: "accepted", run_id: runId });
  // 不 await：run 在后台跑，状态与事件通过查询接口拿。
  void executeRun(state, withTools, ctx.resolved);
}

async function handleRequest(
  ctx: RuntimeContext,
  req: IncomingMessage,
  res: ServerResponse,
): Promise<void> {
  const url = new URL(req.url ?? "/", `http://${req.headers.host ?? "127.0.0.1"}`);
  const path = url.pathname;

  if (path === "/internal/v1/health" && req.method === "GET") {
    sendJson(res, 200, {
      status: "ok",
      model_mode: ctx.config.modelMode,
      // 报告实际生效的 provider/model：配置了 model_ref 时 config.provider 并不是真实来源。
      provider: ctx.resolved.model.provider,
      model: ctx.resolved.model.id,
      sessions: ctx.sessions.size(),
      runs: ctx.runs.size(),
    });
    return;
  }

  if (!authorized(ctx.config, req)) {
    sendJson(res, 401, { status: "unauthorized" });
    return;
  }

  if (path === "/internal/v1/sessions" && req.method === "POST") {
    const body = await readJsonBody(req);
    const record = ctx.sessions.create({
      agentId: Number(body.agent_id ?? 0),
      projectId: Number(body.project_id ?? 0),
      cwd: String(body.cwd ?? process.cwd()),
      sessionMode: String(body.session_mode ?? "project"),
      // 任务级会话靠它区分不同任务；为空表示按 Agent 复用。
      scopeKey: String(body.scope_key ?? ""),
    });
    sendJson(res, 201, {
      session_ref: record.sessionRef,
      scope_key: record.scopeKey ?? "",
      created_at: record.createdAt,
      // 会话文件名回给 Python 只是诊断用；运行时不依赖它（自己按 session_ref 查）。
      session_file: record.file,
    });
    return;
  }

  if (path === "/internal/v1/runs" && req.method === "POST") {
    await handleStartRun(ctx, await readJsonBody(req), res);
    return;
  }

  const runMatch = RUN_ROUTE.exec(path);
  if (runMatch) {
    const runId = decodeURIComponent(runMatch[1] as string);
    const action = runMatch[2];

    // 确认可在重启后到达，不依赖进程内登记，也不改写内存事件历史。
    if (action === "/events/ack" && req.method === "POST") {
      const upToSeq = (await readJsonBody(req))?.up_to_seq;
      // 不做字符串到数字的隐式转换，避免错误请求误删缓冲。
      if (typeof upToSeq !== "number" || !Number.isFinite(upToSeq)) {
        sendJson(res, 400, { status: "rejected", message: "up_to_seq 必须是数字" });
        return;
      }
      // 读完请求体再取状态，避免异步读取期间运行状态发生变化。
      const state = ctx.runs.get(runId);
      const remaining = ctx.runEvents.ack(runId, upToSeq, !state || SETTLED_RUN_STATUSES.has(state.status));
      // 重试可能恰好发生在文件删除之后，未知运行不能当作请求失败。
      sendJson(res, 200, remaining !== undefined || state
        ? { status: "acked", remaining: remaining ?? 0 }
        : { status: "unknown_run" });
      return;
    }

    const state = ctx.runs.get(runId);
    if (!state) {
      // 归档只提供可重拉事件及其条数，不伪造原进程的业务终态。
      if (!action && req.method === "GET") {
        const count = ctx.runEvents.count(runId);
        if (count !== undefined) {
          sendJson(res, 200, { run_id: runId, status: "ARCHIVED", archived: true, event_count: count });
          return;
        }
      }
      // 对归档沿用相同的游标语义；不存在的缓冲仍走原 404 响应。
      if (action === "/events" && req.method === "GET") {
        const events = ctx.runEvents.read(runId);
        if (events !== undefined) {
          const afterSeq = parseAfterSeq(url);
          sendJson(res, 200, { run_id: runId, events: events.filter((event) => event.seq > afterSeq) });
          return;
        }
      }
      sendJson(res, 404, { status: "unknown_run", run_id: runId });
      return;
    }

    if (!action && req.method === "GET") {
      sendJson(res, 200, {
        run_id: runId,
        status: state.status,
        business_completed: state.businessCompleted,
        started_at: state.startedAt,
        finished_at: state.finishedAt ?? null,
        error: state.error ?? null,
        event_count: state.events.all().length,
      });
      return;
    }

    if (action === "/events" && req.method === "GET") {
      sendJson(res, 200, {
        run_id: runId,
        events: state.events.since(parseAfterSeq(url)),
      });
      return;
    }

    if (action === "/abort" && req.method === "POST") {
      const body = await readJsonBody(req);
      const reason = String(body.reason ?? "");
      const session = state.session;
      if (session) {
        // 记录取消意图：结算时据此落成 CANCELLED，而不是 FAILED 或待核查。
        state.abortRequested = true;
        state.error = reason;
        // 真正作用到 Pi 的循环上：只改状态会让模型继续跑完并继续产生副作用。
        await session.abort();
        sendJson(res, 202, { status: "cancellation_accepted", run_id: runId });
      } else {
        // 已结算或尚未开始：没有可中止的循环，如实回执而不是假装正在取消。
        sendJson(res, 200, { status: "settled", run_id: runId, run_status: state.status });
      }
      state.events.append("run.abort_requested", { reason });
      return;
    }

    if (action === "/compact" && req.method === "POST") {
      const session = state.session;
      if (!session) {
        sendJson(res, 200, { status: "rejected", message: "运行不在执行中", run_id: runId });
        return;
      }
      try {
        const result = await session.compact();
        // 压缩结果直接来自返回值：它是唯一权威，别从事件里猜。
        const summary = result as { tokensBefore?: number; tokensAfter?: number } | undefined;
        const event = state.events.append("run.compaction_done", {
          tokensBefore: summary?.tokensBefore ?? null,
          tokensAfter: summary?.tokensAfter ?? null,
        });
        sendJson(res, 200, { status: "compacted", run_id: runId, seq: event.seq });
      } catch (error) {
        const message = error instanceof Error ? error.message : String(error);
        sendJson(res, 500, { status: "error", message, run_id: runId });
      }
      return;
    }

    if (action === "/steer" && req.method === "POST") {
      const body = await readJsonBody(req);
      const message = String(body.message ?? "");
      const idempotencyKey = String(body.idempotency_key ?? "");
      // 幂等：同一条插入消息重复投递只入队一次，避免重复打断同一轮。
      if (idempotencyKey && state.steerKeys.has(idempotencyKey)) {
        sendJson(res, 200, { status: "duplicate", run_id: runId });
        return;
      }
      const session = state.session;
      if (!session) {
        sendJson(res, 200, { status: "rejected", message: "运行不在执行中", run_id: runId });
        return;
      }
      // 会话层自己负责把文本排进当前批次之后，不需要我们再构造 UserMessage。
      session.steer(message);
      if (idempotencyKey) {
        state.steerKeys.add(idempotencyKey);
      }
      const event = state.events.append("run.steer", { message, idempotency_key: idempotencyKey });
      sendJson(res, 200, { status: "queued", seq: event.seq });
      return;
    }
  }

  sendJson(res, 404, { status: "not_found", path });
}

/** 保留原有默认游标语义，确保磁盘和内存读取使用一致的过滤规则。 */
function parseAfterSeq(url: URL): number {
  const afterSeq = Number.parseInt(url.searchParams.get("after_seq") ?? "0", 10);
  return Number.isNaN(afterSeq) ? 0 : afterSeq;
}

/** 在监听前回收过期缓冲，避免新请求读到即将被清理的数据。 */
async function main(): Promise<void> {
  const config = loadConfig();
  const resolved = await resolveModel(config);
  const runEvents = new RunEventStore(config.dataDir);
  runEvents.cleanup();
  const ctx: RuntimeContext = {
    config,
    resolved,
    sessions: new SessionRegistry(config.dataDir || process.cwd()),
    runs: new RunRegistry(),
    runEvents,
  };

  const server = createServer((req, res) => {
    void handleRequest(ctx, req, res).catch((error: unknown) => {
      const message = error instanceof Error ? error.message : String(error);
      if (!res.headersSent) {
        sendJson(res, 500, { status: "error", message });
      }
    });
  });

  server.listen(config.port, config.host, () => {
    // stdout 行协议：Python 侧据此判断运行时是否就绪，避免轮询端口猜状态。
    process.stdout.write(`[PI-RUNTIME] READY url=http://${config.host}:${config.port} model_mode=${config.modelMode}\n`);
  });

  const shutdown = (signal: string): void => {
    process.stdout.write(`[PI-RUNTIME] SHUTDOWN signal=${signal}\n`);
    server.close(() => process.exit(0));
    // 兜底：连接不释放也必须退出，否则父进程会等到超时。
    setTimeout(() => process.exit(0), 3000).unref();
  };
  process.on("SIGTERM", () => shutdown("SIGTERM"));
  process.on("SIGINT", () => shutdown("SIGINT"));
  // 父进程退出后 stdin 关闭：与 Python sidecar 同一套生命周期语义，避免孤儿进程。
  process.stdin.on("end", () => shutdown("stdin-eof"));
  process.stdin.resume();
}

main().catch((error: unknown) => {
  const message = error instanceof Error ? error.message : String(error);
  process.stderr.write(`[PI-RUNTIME] ERROR ${message}\n`);
  process.exit(1);
});
