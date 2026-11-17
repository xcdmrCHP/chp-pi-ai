/**
 * Pi Runtime HTTP 服务（内部接口，回环地址 + token 鉴权）。
 *
 * 刻意不引入 Web 框架：本服务只有 7 个内部接口，手写路由可以省掉一整套依赖，
 * 也让"哪些接口对外可见"这件事在代码里一眼看清。
 */

import { createServer, type IncomingMessage, type ServerResponse } from "node:http";
import { loadConfig, tokenMatches, type RuntimeConfig } from "./security/runtimePolicy.js";
import { resolveModel, type ResolvedModel } from "./models/modelResolver.js";
import { SessionRegistry } from "./sessions/sessionRegistry.js";
import { EventAdapter } from "./runs/eventAdapter.js";
import { RunRegistry, executeRun, type StartRunInput } from "./runs/runExecutor.js";

const MAX_BODY_BYTES = 4 * 1024 * 1024;

interface RuntimeContext {
  readonly config: RuntimeConfig;
  readonly resolved: ResolvedModel;
  readonly sessions: SessionRegistry;
  readonly runs: RunRegistry;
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

  const adapter = new EventAdapter(runId);
  const state = ctx.runs.create(runId, adapter);
  adapter.append("run.queued", { sessionRef });

  const input: StartRunInput = {
    runId,
    sessionRef,
    prompt: String(body.prompt ?? ""),
    systemPrompt: String(body.system_prompt ?? "你是一个多 Agent 团队中的成员。"),
    leaseEpoch: Number(body.lease_epoch ?? 0),
    backendBaseUrl: String(body.backend_base_url ?? ""),
    internalToken: ctx.config.token,
    cwd: session.cwd,
    fakeScript: body.fake_script as StartRunInput["fakeScript"],
  };

  sendJson(res, 202, { status: "accepted", run_id: runId });
  // 不 await：run 在后台跑，状态与事件通过查询接口拿。
  void executeRun(state, input, ctx.resolved);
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
      provider: ctx.config.provider,
      model: ctx.config.model || undefined,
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
    });
    sendJson(res, 201, { session_ref: record.sessionRef, created_at: record.createdAt });
    return;
  }

  if (path === "/internal/v1/runs" && req.method === "POST") {
    await handleStartRun(ctx, await readJsonBody(req), res);
    return;
  }

  // /internal/v1/runs/{id}[/events|/abort|/steer]
  const runMatch = /^\/internal\/v1\/runs\/([^/]+)(\/events|\/abort|\/steer)?$/.exec(path);
  if (runMatch) {
    const runId = decodeURIComponent(runMatch[1] as string);
    const action = runMatch[2];
    const state = ctx.runs.get(runId);
    if (!state) {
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
      const afterSeq = Number.parseInt(url.searchParams.get("after_seq") ?? "0", 10);
      sendJson(res, 200, {
        run_id: runId,
        events: state.events.since(Number.isNaN(afterSeq) ? 0 : afterSeq),
      });
      return;
    }

    if (action === "/abort" && req.method === "POST") {
      const body = await readJsonBody(req);
      // 原型阶段只标记状态；真正的取消要接 Pi 的 abort 语义，见 step3_tasks.md PR-007。
      state.status = "CANCELLED";
      state.events.append("run.abort", { reason: String(body.reason ?? "") });
      sendJson(res, 200, { status: "accepted", run_id: runId });
      return;
    }

    if (action === "/steer" && req.method === "POST") {
      const body = await readJsonBody(req);
      // steer 的幂等键由 Python 生成；原型先原样回执，验证协议形状。
      const event = state.events.append("run.steer", {
        message: String(body.message ?? ""),
        idempotency_key: String(body.idempotency_key ?? ""),
      });
      sendJson(res, 200, { status: "queued", seq: event.seq });
      return;
    }
  }

  sendJson(res, 404, { status: "not_found", path });
}

async function main(): Promise<void> {
  const config = loadConfig();
  const resolved = await resolveModel(config);
  const ctx: RuntimeContext = {
    config,
    resolved,
    sessions: new SessionRegistry(),
    runs: new RunRegistry(),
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
