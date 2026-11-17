#!/usr/bin/env node
/**
 * Runtime 冒烟脚本：不依赖 Python、不依赖 API 凭据，验证 Runtime 自身协议。
 *
 * 覆盖：健康检查、鉴权、创建 Session、启动 run、事件游标、幂等重复提交。
 * 工具桥在此场景下指向一个本地假后端，验证的是 HTTP 协议形状而非业务语义。
 */

import { createServer } from "node:http";
import { spawn } from "node:child_process";
import { randomUUID } from "node:crypto";
import { setTimeout as sleep } from "node:timers/promises";

const RUNTIME_PORT = 8791;
const BACKEND_PORT = 8792;
const TOKEN = "smoke-internal-token";

/** 假后端：记录工具调用，并回执 ok。 */
function startFakeBackend() {
  const calls = [];
  const server = createServer((req, res) => {
    let body = "";
    req.on("data", (c) => (body += c));
    req.on("end", () => {
      const payload = body ? JSON.parse(body) : {};
      calls.push(payload);
      const completed = payload.tool_name === "finish_action";
      res.writeHead(200, { "content-type": "application/json" });
      res.end(
        JSON.stringify({
          status: "ok",
          completed,
          result_text: completed ? "本轮已结束" : "消息已发送",
        }),
      );
    });
  });
  return new Promise((resolve) => server.listen(BACKEND_PORT, "127.0.0.1", () => resolve({ server, calls })));
}

async function waitReady(child) {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error("runtime 未在 20s 内就绪")), 20_000);
    child.stdout.on("data", (chunk) => {
      if (chunk.toString().includes("[PI-RUNTIME] READY")) {
        clearTimeout(timer);
        resolve();
      }
    });
    child.on("exit", (code) => reject(new Error(`runtime 提前退出: ${code}`)));
  });
}

async function main() {
  const { server: fakeBackend, calls } = await startFakeBackend();

  const runtime = spawn(process.execPath, ["dist/server.js"], {
    env: {
      ...process.env,
      CHP_PI_AI_RUNTIME_PORT: String(RUNTIME_PORT),
      CHP_PI_AI_RUNTIME_TOKEN: TOKEN,
      CHP_PI_AI_RUNTIME_MODEL_MODE: "fake",
    },
    stdio: ["pipe", "pipe", "inherit"],
  });

  const failures = [];
  const check = (name, ok, detail = "") => {
    console.log(`${ok ? "✅" : "❌"} ${name}${detail ? ` — ${detail}` : ""}`);
    if (!ok) failures.push(name);
  };

  try {
    await waitReady(runtime);
    const base = `http://127.0.0.1:${RUNTIME_PORT}`;
    const auth = { "content-type": "application/json", "x-internal-token": TOKEN };

    const health = await (await fetch(`${base}/internal/v1/health`)).json();
    check("健康检查免鉴权且报告 fake 模型", health.status === "ok" && health.model_mode === "fake");

    const noAuth = await fetch(`${base}/internal/v1/sessions`, { method: "POST", body: "{}" });
    check("未带 token 被拒", noAuth.status === 401);

    const sessionRes = await fetch(`${base}/internal/v1/sessions`, {
      method: "POST",
      headers: auth,
      body: JSON.stringify({ agent_id: 1, project_id: 1, cwd: process.cwd(), session_mode: "task" }),
    });
    const session = await sessionRes.json();
    check("创建 Session 返回 session_ref", sessionRes.status === 201 && Boolean(session.session_ref));

    const runId = `run-${randomUUID()}`;
    const startBody = {
      run_id: runId,
      session_ref: session.session_ref,
      prompt: "请向团队报告进度并结束本轮",
      system_prompt: "你是团队里的执行 Agent。",
      lease_epoch: 1,
      backend_base_url: `http://127.0.0.1:${BACKEND_PORT}`,
      fake_script: {
        text: "已完成",
        tools: [
          { name: "send_chat_msg", args: { msg: "前端脚手架已就绪" } },
          { name: "finish_action", args: { reason: "轮次完成" } },
        ],
      },
    };
    const started = await fetch(`${base}/internal/v1/runs`, { method: "POST", headers: auth, body: JSON.stringify(startBody) });
    const startedPayload = await started.json();
    check("启动 run 返回 accepted", started.status === 202 && startedPayload.status === "accepted");

    const dup = await fetch(`${base}/internal/v1/runs`, { method: "POST", headers: auth, body: JSON.stringify(startBody) });
    const dupPayload = await dup.json();
    check("同一 run_id 重复提交返回 duplicate", dupPayload.status === "duplicate");

    // 等 run 结算
    let status;
    for (let i = 0; i < 60; i += 1) {
      status = await (await fetch(`${base}/internal/v1/runs/${runId}`, { headers: auth })).json();
      if (["SUCCEEDED", "FAILED", "NEEDS_RECONCILIATION", "CANCELLED"].includes(status.status)) break;
      await sleep(100);
    }
    check("run 结算为 SUCCEEDED", status.status === "SUCCEEDED", `实际=${status.status}${status.error ? ` error=${status.error}` : ""}`);
    check("业务完成信号来自 finish_action", status.business_completed === true);
    check("工具调用被转发到后端", calls.length === 2, `实际=${calls.length} 次`);

    const events = await (await fetch(`${base}/internal/v1/runs/${runId}/events?after_seq=0`, { headers: auth })).json();
    const types = events.events.map((e) => e.eventType);
    check("事件含 queued/tool_start/tool_end/agent_end", ["run.queued", "run.tool_start", "run.tool_end", "run.agent_end"].every((t) => types.includes(t)), `types=${types.join(",")}`);
    check("事件 seq 从 1 连续递增", events.events[0].seq === 1 && events.events.every((e, i) => e.seq === i + 1));

    const tail = await (await fetch(`${base}/internal/v1/runs/${runId}/events?after_seq=${events.events.length - 1}`, { headers: auth })).json();
    check("游标只返回增量", tail.events.length === 1);

    const steer = await (await fetch(`${base}/internal/v1/runs/${runId}/steer`, { method: "POST", headers: auth, body: JSON.stringify({ message: "补充说明", idempotency_key: "k1" }) })).json();
    check("steer 回执 queued", steer.status === "queued");
  } finally {
    runtime.stdin.end();
    await sleep(600);
    runtime.kill("SIGTERM");
    fakeBackend.close();
  }

  console.log(failures.length === 0 ? "\n全部通过" : `\n失败项: ${failures.join(", ")}`);
  process.exit(failures.length === 0 ? 0 : 1);
}

main().catch((error) => {
  console.error("冒烟失败:", error);
  process.exit(1);
});
