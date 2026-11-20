#!/usr/bin/env node
/**
 * Runtime 冒烟脚本：不依赖 Python、不依赖 API 凭据，验证 Runtime 自身协议。
 *
 * 覆盖：健康检查、鉴权、创建 Session、启动 run、事件游标、幂等提交、崩溃恢复及确认。
 * 工具桥在此场景下指向一个本地假后端，验证的是 HTTP 协议形状而非业务语义。
 */

import { createServer } from "node:http";
import { spawn } from "node:child_process";
import { SessionManager } from "@earendil-works/pi-coding-agent";
import { randomUUID } from "node:crypto";
import { once } from "node:events";
import { existsSync, mkdtempSync, readFileSync, rmSync, statSync, utimesSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { setTimeout as sleep } from "node:timers/promises";
import { isDeepStrictEqual } from "node:util";

// 保留固定端口便于定位本机冒烟服务，后端与运行时端口分离。
const RUNTIME_PORT = 8791;
const BACKEND_PORT = 8792;
// 只用测试 token，禁止冒烟访问真实后端。
const TOKEN = "smoke-internal-token";
// 运行时要求显式数据目录：写临时目录，避免把会话索引/凭据落到仓库里。
const DATA_DIR = mkdtempSync(join(tmpdir(), "pi-runtime-smoke-"));

/** 假后端：提供工具清单 + 记录工具调用并回执 ok。 */
function startFakeBackend() {
  const calls = [];
  // 可暂停下一次工具响应，避免依赖模型速度来命中 RUNNING 状态。
  let toolGate;
  const server = createServer((req, res) => {
    let body = "";
    req.on("data", (c) => (body += c));
    req.on("end", async () => {
      const payload = body ? JSON.parse(body) : {};

      // 工具清单接口：运行时启动 run 前会先来取，缺了它 run 会被拒。
      if (req.url === "/internal/v1/tools/schema") {
        res.writeHead(200, { "content-type": "application/json" });
        res.end(JSON.stringify({
          status: "ok",
          tools: [
            {
              type: "function",
              function: {
                name: "send_chat_msg",
                description: "在当前聊天室发送一条消息",
                parameters: { type: "object", properties: { room_name: { type: "string" }, msg: { type: "string" } }, required: ["room_name", "msg"] },
              },
            },
            {
              type: "function",
              function: {
                name: "finish_action",
                description: "结束当前轮次的行动",
                parameters: { type: "object", properties: { confirm_no_need_talk: { type: "boolean" } } },
              },
              marks_turn_finish: true,
            },
          ],
        }));
        return;
      }

      calls.push(payload);
      // 等待测试发出 ACK 后再继续工具循环，以观察空文件后的新事件。
      await toolGate;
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
  // 同一个假后端跨运行时重启保留，避免重启时更换测试依赖。
  const holdTools = () => {
    const { promise, resolve } = Promise.withResolvers();
    toolGate = promise;
    return resolve;
  };
  return new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(BACKEND_PORT, "127.0.0.1", () => resolve({ server, calls, holdTools }));
  });
}

/** 两次启动沿用同一个数据目录；独立进程组只用于精确回收测试子进程。 */
function startRuntime() {
  return spawn(process.execPath, ["dist/server.js"], {
    detached: true,
    env: {
      ...process.env,
      CHP_PI_AI_RUNTIME_HOST: "127.0.0.1",
      CHP_PI_AI_RUNTIME_PORT: String(RUNTIME_PORT),
      CHP_PI_AI_RUNTIME_TOKEN: TOKEN,
      CHP_PI_AI_RUNTIME_MODEL_MODE: "fake",
      CHP_PI_AI_RUNTIME_DATA_DIR: DATA_DIR,
    },
    stdio: ["pipe", "pipe", "inherit"],
  });
}

/** 就绪后再访问端口；拼接输出可处理就绪标记恰好跨块的情况。 */
async function waitReady(child) {
  return new Promise((resolve, reject) => {
    let output = "";
    // 超时或退出都拆除侦听器，避免重启测试遗留挂起的回调。
    const finish = (error) => {
      clearTimeout(timer);
      child.stdout.off("data", onData);
      child.off("exit", onExit);
      child.off("error", finish);
      if (error) reject(error);
      else resolve();
    };
    // 运行时可能分块输出同一行，保留观测到的前缀直至出现标记。
    const onData = (chunk) => {
      output += chunk.toString();
      if (output.includes("[PI-RUNTIME] READY")) finish();
    };
    // 报告提前退出的实际退出码或信号，便于区分端口冲突与超时。
    const onExit = (code, signal) => finish(new Error(`runtime 提前退出: ${signal ?? code}`));
    // 限制就绪等待，进程随后由 main 的 finally 回收。
    const timer = setTimeout(() => finish(new Error("runtime 未在 20s 内就绪")), 20_000);
    child.stdout.on("data", onData);
    child.once("exit", onExit);
    child.once("error", finish);
  });
}

/** 通过 stdin 结束正常进程；验证崩溃时只向自己创建的进程组发送 SIGKILL。 */
async function stopRuntime(child, crash = false) {
  // 启动失败或已回收时，不再对旧 PID 发信号。
  if (!child?.pid || child.exitCode !== null || child.signalCode !== null) return;
  const exited = once(child, "exit");
  if (crash) {
    process.kill(-child.pid, "SIGKILL");
  } else {
    child.stdin.end();
  }
  // 等退出后才能以同一端口和数据目录重启。
  return exited;
}

/** 假模型结算速度受环境影响，使用带上限的状态轮询代替固定等待。 */
async function waitSettled(runUrl, auth) {
  let status;
  for (let i = 0; i < 60; i += 1) {
    status = await (await fetch(runUrl, { headers: auth })).json();
    if (["SUCCEEDED", "FAILED", "NEEDS_RECONCILIATION", "CANCELLED"].includes(status.status)) return status;
    await sleep(100);
  }
  return status;
}

/** 确认接口统一走 JSON 请求，便于在重启前后与鉴权场景复用。 */
function ackEvents(runUrl, headers, upToSeq) {
  return fetch(`${runUrl}/events/ack`, {
    method: "POST",
    headers,
    body: JSON.stringify({ up_to_seq: upToSeq }),
  });
}

/** 无真实模型凭据也验证 HTTP 契约和跨进程磁盘状态。 */
async function main() {
  const { server: fakeBackend, calls, holdTools } = await startFakeBackend();
  let runtime;
  const failures = [];
  // 收集失败断言，保留同一轮运行中其他检查的诊断信息。
  const check = (name, ok, detail = "") => {
    console.log(`[${ok ? "通过" : "失败"}] ${name}${detail ? ` (${detail})` : ""}`);
    if (!ok) failures.push(name);
  };

  try {
    runtime = startRuntime();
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

    // 含斜杠和字面百分号的 ID 可同时检查路由解码与文件名编码。
    const runId = `run/${randomUUID()}%2F`;
    const runUrl = `${base}/internal/v1/runs/${encodeURIComponent(runId)}`;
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
          { name: "send_chat_msg", args: { room_name: "研发部", msg: "前端脚手架已就绪" } },
          { name: "finish_action", args: { confirm_no_need_talk: false } },
        ],
      },
    };
    const started = await fetch(`${base}/internal/v1/runs`, { method: "POST", headers: auth, body: JSON.stringify(startBody) });
    const startedPayload = await started.json();
    check("启动 run 返回 accepted", started.status === 202 && startedPayload.status === "accepted");

    const dup = await fetch(`${base}/internal/v1/runs`, { method: "POST", headers: auth, body: JSON.stringify(startBody) });
    const dupPayload = await dup.json();
    check("同一 run_id 重复提交返回 duplicate", dupPayload.status === "duplicate");

    // 先确认原有结算/内存路径未退化，再模拟进程崩溃。
    const status = await waitSettled(runUrl, auth);
    check("run 结算为 SUCCEEDED", status.status === "SUCCEEDED", `实际=${status.status}${status.error ? ` error=${status.error}` : ""}`);
    check("业务完成信号来自 finish_action", status.business_completed === true);
    check("工具调用被转发到后端", calls.length === 2, `实际=${calls.length} 次`);

    const events = await (await fetch(`${runUrl}/events?after_seq=0`, { headers: auth })).json();
    const types = events.events.map((e) => e.eventType);
    check("事件含 queued/tool_start/tool_end/agent_end", ["run.queued", "run.tool_start", "run.tool_end", "run.agent_end"].every((t) => types.includes(t)), `types=${types.join(",")}`);
    check("事件 seq 从 1 连续递增", events.events[0].seq === 1 && events.events.every((e, i) => e.seq === i + 1));

    const tail = await (await fetch(`${runUrl}/events?after_seq=${events.events.length - 1}`, { headers: auth })).json();
    check("游标只返回增量", tail.events.length === 1);

    // 结算后的 steer/abort 必须如实拒绝：假称 queued 会让上层以为消息已进入执行。
    const steer = await (await fetch(`${runUrl}/steer`, { method: "POST", headers: auth, body: JSON.stringify({ message: "补充说明", idempotency_key: "k1" }) })).json();
    check("结算后 steer 被拒", steer.status === "rejected", `实际=${steer.status}`);

    const abort = await (await fetch(`${runUrl}/abort`, { method: "POST", headers: auth, body: JSON.stringify({ reason: "smoke" }) })).json();
    check("结算后 abort 回执 settled", abort.status === "settled", `实际=${abort.status}`);
    // 结算后的取消意图不应改写已完成运行的终态。
    const afterAbort = await (await fetch(runUrl, { headers: auth })).json();
    check("结算后 abort 不改写终态", afterAbort.status === "SUCCEEDED", `实际=${afterAbort.status}`);

    const unknownRun = await fetch(`${base}/internal/v1/runs/no-such-run/steer`, { method: "POST", headers: auth, body: JSON.stringify({ message: "x", idempotency_key: "k2" }) });
    check("未知 run 的 steer 返回 404", unknownRun.status === 404);

    // 以崩溃前的完整内存快照为基准，包括上面 abort 产生的最后一条事件。
    const beforeCrash = await (await fetch(`${runUrl}/events?after_seq=0`, { headers: auth })).json();
    const eventFile = join(DATA_DIR, "run-events", `${encodeURIComponent(runId)}.jsonl`);
    check("运行 ID 编码后写入预期的 JSONL 路径", existsSync(eventFile));

    // 修改文件的 mtime 而非事件时间，单独检验启动清理规则。
    const staleFile = join(DATA_DIR, "run-events", "expired.jsonl");
    const staleTime = new Date(Date.now() - 8 * 24 * 60 * 60 * 1000);
    writeFileSync(staleFile, "");
    utimesSync(staleFile, staleTime, staleTime);
    const [, signal] = await stopRuntime(runtime, true);
    check("运行时由 SIGKILL 终止", signal === "SIGKILL");
    runtime = startRuntime();
    await waitReady(runtime);
    check("重启只清理超过七天的缓冲", !existsSync(staleFile) && existsSync(eventFile));

    const recoveredRes = await fetch(`${runUrl}/events?after_seq=0`, { headers: auth });
    const recovered = await recoveredRes.json();
    check("重启后从磁盘重拉全部原事件", recoveredRes.status === 200 && isDeepStrictEqual(recovered, beforeCrash));
    const archivedRes = await fetch(runUrl, { headers: auth });
    check("重启后返回归档状态和正确条数", archivedRes.status === 200 && isDeepStrictEqual(await archivedRes.json(), {
      run_id: runId, status: "ARCHIVED", archived: true, event_count: beforeCrash.events.length,
    }));
    const archivedDup = await fetch(`${base}/internal/v1/runs`, { method: "POST", headers: auth, body: JSON.stringify(startBody) });
    check("重启后重复提交不以相同 seq 重新执行", archivedDup.status === 200 && (await archivedDup.json()).status === "duplicate");

    // 先确认小段前缀，再通过相同游标与完整读取检查剩余事件未被重编号。
    const lastSeq = beforeCrash.events.at(-1).seq;
    const cutoff = beforeCrash.events[1].seq;
    const suffix = beforeCrash.events.filter((event) => event.seq > cutoff);
    const deniedAck = await ackEvents(runUrl, { "content-type": "application/json" }, lastSeq);
    check("事件确认沿用内部 token 鉴权", deniedAck.status === 401);
    const partialAckRes = await ackEvents(runUrl, auth, cutoff);
    check("部分确认回报剩余条数", partialAckRes.status === 200 && isDeepStrictEqual(await partialAckRes.json(), { status: "acked", remaining: suffix.length }));
    const trimmed = await (await fetch(`${runUrl}/events?after_seq=0`, { headers: auth })).json();
    check("部分确认后从头拉取也只有未确认事件", isDeepStrictEqual(trimmed.events, suffix));
    const archivedTail = await (await fetch(`${runUrl}/events?after_seq=${lastSeq - 1}`, { headers: auth })).json();
    check("归档事件同样支持游标", isDeepStrictEqual(archivedTail.events, suffix.slice(-1)));
    const trimmedStatus = await (await fetch(runUrl, { headers: auth })).json();
    check("归档条数反映裁剪后的磁盘快照", trimmedStatus.event_count === suffix.length);

    const fullAckRes = await ackEvents(runUrl, auth, lastSeq);
    const fullAck = await fullAckRes.json();
    check("全量确认删除已归档文件", fullAckRes.status === 200 && fullAck.status === "acked" && fullAck.remaining === 0 && !existsSync(eventFile));
    const gone = await fetch(`${runUrl}/events?after_seq=0`, { headers: auth });
    const goneStatus = await fetch(runUrl, { headers: auth });
    check("内存和缓冲都不存在时维持 404", gone.status === 404 && goneStatus.status === 404);
    const unknownAck = await ackEvents(runUrl, auth, lastSeq);
    check("重复确认已删除的归档返回 HTTP 200 unknown_run", unknownAck.status === 200 && (await unknownAck.json()).status === "unknown_run");

    // 暂停工具响应，让 ACK 确定命中 RUNNING，而不是依赖执行速度赌时序。
    const releaseTools = holdTools();
    const activeId = `active-${randomUUID()}`;
    const activeUrl = `${base}/internal/v1/runs/${activeId}`;
    const activeFile = join(DATA_DIR, "run-events", `${activeId}.jsonl`);
    let activeEvents;
    try {
      const activeStart = await fetch(`${base}/internal/v1/runs`, { method: "POST", headers: auth, body: JSON.stringify({ ...startBody, run_id: activeId }) });
      check("启动用于测试运行中确认的 run", activeStart.status === 202);
      for (let i = 0; i < 60 && calls.length === 2; i += 1) await sleep(100);
      const activeStatus = await (await fetch(activeUrl, { headers: auth })).json();
      check("工具调用暂停时 run 保持 RUNNING", calls.length > 2 && activeStatus.status === "RUNNING");
      activeEvents = await (await fetch(`${activeUrl}/events?after_seq=0`, { headers: auth })).json();
      const activeAckRes = await ackEvents(activeUrl, auth, activeEvents.events.at(-1).seq);
      const activeAck = await activeAckRes.json();
      check("运行中全量确认只截空文件，不删除文件", activeAckRes.status === 200 && activeAck.status === "acked" && activeAck.remaining === 0 && statSync(activeFile, { throwIfNoEntry: false })?.size === 0);
      const activeMemory = await (await fetch(`${activeUrl}/events?after_seq=0`, { headers: auth })).json();
      check("运行中确认不改变内存历史", isDeepStrictEqual(activeMemory, activeEvents));
    } finally {
      // 断言或请求失败时也解除暂停，避免测试服务滞留连接。
      releaseTools();
    }
    await waitSettled(activeUrl, auth);
    const nextSeq = activeEvents.events.at(-1).seq + 1;
    const afterActiveAck = await (await fetch(`${activeUrl}/events?after_seq=${nextSeq - 1}`, { headers: auth })).json();
    const activeDiskEvents = readFileSync(activeFile, "utf-8").trim().split("\n").map((line) => JSON.parse(line));
    check("空缓冲后的新事件维持连续 seq 并重新落盘", activeDiskEvents[0]?.seq === nextSeq && isDeepStrictEqual(activeDiskEvents, afterActiveAck.events));

    // 会话作用域标记：后续"按房间切分历史"全靠它，SDK 升级后失效必须立刻发现。
    // 不需要真实模型：压缩条目直接写入，验证的是持久化与上下文投影规则。
    const scopeDir = mkdtempSync(join(DATA_DIR, "scope-"));
    const scopeMgr = SessionManager.create("/tmp", scopeDir);
    check("新建会话在首条消息前不落盘", scopeMgr.getEntries().length === 0);
    scopeMgr.appendCustomEntry("chp.scope", { room_key: "alpha@t1" });
    scopeMgr.appendMessage({ role: "user", content: "a", timestamp: Date.now() });
    scopeMgr.appendMessage({ role: "assistant", content: "b", timestamp: Date.now() });
    scopeMgr.appendCustomEntry("chp.scope", { room_key: "beta@t1" });
    scopeMgr.appendMessage({ role: "user", content: "c", timestamp: Date.now() });
    scopeMgr.appendMessage({ role: "assistant", content: "d", timestamp: Date.now() });
    const lastAssistant = [...scopeMgr.getEntries()].reverse().find((e) => e.type === "message" && e.message?.role === "assistant");
    scopeMgr.appendCompaction("摘要", lastAssistant?.id ?? null, 100);

    const reopened = SessionManager.open(scopeMgr.getSessionFile(), undefined, "/tmp");
    const scopeEntries = reopened.getEntries();
    const scopeMarkers = scopeEntries.filter((e) => e.type === "custom" && e.customType === "chp.scope");
    check("压缩后作用域标记仍保留", scopeMarkers.length === 2, `实际=${scopeMarkers.length}`);
    check(
      "标记可读出房间归属",
      scopeMarkers.map((m) => m.data?.room_key).join(",") === "alpha@t1,beta@t1",
      `实际=${scopeMarkers.map((m) => m.data?.room_key).join(",")}`,
    );
    check("压缩不物理删除历史消息", scopeEntries.filter((e) => e.type === "message").length === 4);
    check(
      "标记不进入模型上下文",
      reopened.buildContextEntries().every((e) => e.type !== "custom"),
    );
  } finally {
    // 等待子进程退出后再清除临时数据，避免回收时仍有写入。
    await stopRuntime(runtime);
    fakeBackend.close();
    rmSync(DATA_DIR, { recursive: true, force: true });
  }

  console.log(failures.length === 0 ? "\n全部通过" : `\n失败项: ${failures.join(", ")}`);
  process.exit(failures.length === 0 ? 0 : 1);
}

main().catch((error) => {
  console.error("冒烟失败:", error);
  process.exit(1);
});
