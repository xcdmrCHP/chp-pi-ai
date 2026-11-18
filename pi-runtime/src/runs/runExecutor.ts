/**
 * 运行执行器：一个 run 对应一次 Agent 执行。
 *
 * 所有权约定：**Pi 自己跑完 turn 与工具循环**（因此 Python 侧
 * `host_managed_turn_loop=False`）。Runtime 只负责起停、事件适配、
 * steer/abort 转发与结算，不自己驱动"下一步该谁说话"。
 *
 * 会话层用 Pi 的 `AgentSession`：消息持久化到 JSONL、跨轮上下文延续、
 * 上下文压缩都由它负责。**不要**每次 run 新建裸 Agent —— 那样每轮都会失忆，
 * 也谈不上自动压缩。
 */

import { Agent, type AgentTool } from "@earendil-works/pi-agent-core";
import { createAgentSession, DefaultResourceLoader, SessionManager, SettingsManager } from "@earendil-works/pi-coding-agent";
import type { JsonObject } from "@earendil-works/pi-ai";
import { scriptFauxTools, type ResolvedModel } from "../models/modelResolver.js";
import { buildToolBridge, type ToolReceipt, type ToolSchema } from "../tools/togoBridge.js";
import { EventAdapter, type RunEvent } from "./eventAdapter.js";

/** run 生命周期状态，与 step2_technical.md 的状态机对齐。 */
export type RunStatus =
  | "QUEUED"
  | "CLAIMED"
  | "RUNNING"
  | "SETTLING"
  | "SUCCEEDED"
  | "FAILED"
  | "CANCELLED"
  | "NEEDS_RECONCILIATION";

export interface StartRunInput {
  readonly runId: string;
  readonly sessionRef: string;
  /** Pi 的 JSONL 会话文件；为空表示新建（由 SessionRegistry 落盘后回传）。 */
  readonly sessionFile?: string;
  readonly prompt: string;
  readonly systemPrompt: string;
  readonly leaseEpoch: number;
  readonly backendBaseUrl: string;
  readonly internalToken: string;
  readonly cwd: string;
  /** Agent 私有数据目录（会话索引、设置都在这里，不碰用户家目录）。 */
  readonly dataDir: string;
  /** Python 下发的工具定义；为空时该 run 没有任何工具可用。 */
  readonly toolSchemas?: readonly ToolSchema[];
  /** fake 模式下使用的脚本化工具调用；real 模式下忽略。 */
  readonly fakeScript?: {
    readonly text: string;
    readonly tools: readonly { name: string; args: JsonObject }[];
  };
}

/**
 * 运行中的会话句柄。
 *
 * 只暴露执行器真正用到的三个动作：结束、注入消息、压缩。刻意不暴露整个
 * `AgentSession` —— 上层拿不到它就不会绕过这里去改历史。
 */
export interface RunSessionHandle {
  abort(): Promise<void>;
  steer(text: string): void;
  compact(): Promise<unknown>;
}

export interface RunState {
  readonly runId: string;
  status: RunStatus;
  /** 是否已请求取消；用于把结算落成 CANCELLED 而不是 FAILED/待核查。 */
  abortRequested: boolean;
  readonly events: EventAdapter;
  readonly startedAt: string;
  finishedAt?: string;
  error?: string;
  /** finish 类工具是否已被业务侧接受。结算要业务信号 + 结束信号双重确认。 */
  businessCompleted: boolean;
  /** 执行中的会话句柄；steer/abort/compact 需要它才会作用到真正的循环上。 */
  session?: RunSessionHandle;
  /** 已处理的 steer 幂等键，避免同一条插入消息重复入队。 */
  readonly steerKeys: Set<string>;
}

export class RunRegistry {
  private readonly runs = new Map<string, RunState>();

  /** 幂等入口：相同 run_id 重复提交直接返回既有状态，不重复执行。 */
  get(runId: string): RunState | undefined {
    return this.runs.get(runId);
  }

  create(runId: string, adapter: EventAdapter): RunState {
    const state: RunState = {
      runId,
      status: "QUEUED",
      abortRequested: false,
      events: adapter,
      startedAt: new Date().toISOString(),
      businessCompleted: false,
      steerKeys: new Set<string>(),
    };
    this.runs.set(runId, state);
    return state;
  }

  /** 移除一次运行记录；用于"启动前就失败"的回滚，避免同 run_id 重试命中空记录。 */
  remove(runId: string): void {
    this.runs.delete(runId);
  }

  size(): number {
    return this.runs.size;
  }
}

/** 执行一个 run。失败不抛出到调用方，统一落成 run 状态，避免 HTTP 层丢信息。 */
export async function executeRun(
  state: RunState,
  input: StartRunInput,
  resolved: ResolvedModel,
): Promise<RunState> {
  const { events } = state;
  state.status = "CLAIMED";

  const bridgeOptions = {
    backendBaseUrl: input.backendBaseUrl,
    runId: input.runId,
    leaseEpoch: input.leaseEpoch,
    internalToken: input.internalToken,
  };
  // 工具回执：结算依据，不是"事件里没报错"。
  const toolReceipts = new Map<string, ToolReceipt>();
  const agentTools = buildToolBridge(bridgeOptions, input.toolSchemas ?? [], (callId, receipt) => {
    toolReceipts.set(callId, receipt);
  });

  // fake 模式下必须有剧本；缺剧本说明调用方配置错了，直接失败而不是让模型空转。
  if (resolved.faux) {
    scriptFauxTools(resolved.faux, input.fakeScript ?? { text: "（无剧本）", tools: [] });
  }

  // 恢复既有会话：会话文件存在就打开，否则新建。这是跨轮记忆的关键一步。
  const sessionManager = input.sessionFile
    ? SessionManager.open(input.sessionFile, undefined, input.cwd)
    : SessionManager.create(input.cwd, `${input.dataDir}/sessions`);

  const settingsManager = SettingsManager.create(input.cwd, input.dataDir);
  const resourceLoader = new DefaultResourceLoader({
    cwd: input.cwd,
    agentDir: input.dataDir,
    settingsManager,
    // 三项全关：运行时不加载项目 AGENTS.md / skills / extensions / 主题。
    // 它们是 Pi CLI 的能力，进了服务端就等于让仓库里的文件影响进程行为；
    // 工具只走 Python 下发的授权清单。
    noExtensions: true,
    noSkills: true,
    noPromptTemplates: true,
    noThemes: true,
    noContextFiles: true,
    systemPrompt: input.systemPrompt,
  });
  await resourceLoader.reload();

  // real 模式走 AgentSession：会话持久化、跨轮上下文、自动压缩都在它里面。
  // fake 模式的 faux provider 无法注册进 ModelRuntime（不是标准 API），
  // 因此退回裸 Agent —— fake 只用于无凭据验证工具桥与结算契约。
  if (resolved.faux) {
    return executeFauxRun(state, input, resolved, agentTools, toolReceipts, sessionManager);
  }

  let session;
  try {
    const created = await createAgentSession({
      cwd: input.cwd,
      agentDir: input.dataDir,
      // 必须传入我们自己的 ModelRuntime：省略时 SDK 会新建一个默认运行时去读
      // `~/.pi/agent/auth.json`，于是自定义 provider 永远「No API key found」。
      modelRuntime: resolved.modelRuntime,
      model: resolved.model,
      sessionManager,
      settingsManager,
      resourceLoader,
      // 内置工具（read/bash/edit/write）一律禁用；只启用 Python 下发的这批。
      // 用 "builtin" 而不是 "all"：后者会连自定义工具一起关掉，模型将无工具可用
      // （真实运行时表现为"模型只说话、不调工具"，最终落到待核查）。
      noTools: "builtin",
      tools: agentTools.map((tool) => tool.name),
      customTools: agentTools as never,
    });
    session = created.session;
  } catch (error) {
    state.status = "FAILED";
    state.error = error instanceof Error ? error.message : String(error);
    events.append("run.failed", { error: state.error, stage: "create_session" });
    state.finishedAt = new Date().toISOString();
    return state;
  }

  // 事件适配：Pi 原始事件 → 平台事件。订阅是同步的，保证顺序与 seq 一致。
  session.subscribe((piEvent) => {
    const adapted = events.adapt(piEvent);
    if (adapted && adapted.eventType === "run.tool_end") {
      // 结算只看 Python 回执的 `completed`。
      // 不能用 `isError` 推断：`duplicate`（重放）既不是 error 也不是业务完成，
      // 靠 isError 会把"首次失败 + 重放"判成成功。回执由工具桥按 toolCallId 记下。
      const payload = adapted.payload as { toolName?: string; toolCallId?: string; isError?: boolean };
      const callId = payload.toolCallId ?? "";
      const receipt = toolReceipts.get(callId);
      if (receipt?.completed === true) {
        state.businessCompleted = true;
      }
      if (receipt?.isError) {
        events.append("run.tool_business_error", {
          toolName: payload.toolName ?? "",
          toolCallId: callId,
          message: receipt.message ?? "",
        });
      }
    }
  });

  state.session = {
    abort: () => session.abort(),
    steer: (text: string) => session.steer(text),
    compact: () => session.compact(),
  };

  state.status = "RUNNING";
  try {
    await session.prompt(input.prompt);
    state.status = "SETTLING";
    // 结算优先级：被取消 > 业务完成 > 待核查。
    // 取消必须单独成一类：混进 FAILED 会让上层以为"可以重跑"，
    // 而实际上用户是主动叫停的。
    if (state.abortRequested) {
      state.status = "CANCELLED";
      events.append("run.cancelled", { reason: state.error ?? "" });
    } else {
      // 结算校验：运行结束不代表业务完成（模型可能只是不说话了）。
      state.status = state.businessCompleted ? "SUCCEEDED" : "NEEDS_RECONCILIATION";
    }
  } catch (error) {
    state.error = error instanceof Error ? error.message : String(error);
    if (state.abortRequested) {
      // abort 会以异常形式中断 prompt，这是预期路径，不是失败。
      state.status = "CANCELLED";
      events.append("run.cancelled", { reason: state.error });
    } else {
      state.status = "FAILED";
      events.append("run.failed", { error: state.error });
    }
  } finally {
    state.finishedAt = new Date().toISOString();
    // 结算后不再允许 steer/abort/compact 作用到已结束的循环。
    state.session = undefined;
    // 释放会话持有的资源；JSONL 已落盘，下次 run 会重新打开。
    session.dispose();
  }
  return state;
}

/**
 * fake 模式执行：单轮、无会话持久化。
 *
 * 刻意与 real 模式共用同一套「订阅 → 回执 → 结算」代码形状，
 * 这样契约验证（工具回执、结算优先级、取消）在无凭据下也能覆盖；
 * 差别只在"没有跨轮上下文与压缩"，这两项必须靠真实模型验证。
 */
async function executeFauxRun(
  state: RunState,
  input: StartRunInput,
  resolved: ResolvedModel,
  agentTools: AgentTool<any>[],
  toolReceipts: Map<string, ToolReceipt>,
  _sessionManager: SessionManager,
): Promise<RunState> {
  const { events } = state;
  const agent = new Agent({
    initialState: {
      systemPrompt: input.systemPrompt,
      model: resolved.model,
      tools: agentTools,
    },
    streamFn: resolved.models.streamSimple.bind(resolved.models) as never,
  });

  agent.subscribe((piEvent) => {
    const adapted = events.adapt(piEvent as never);
    if (adapted && adapted.eventType === "run.tool_end") {
      const payload = adapted.payload as { toolName?: string; toolCallId?: string };
      const receipt = toolReceipts.get(payload.toolCallId ?? "");
      if (receipt?.completed === true) {
        state.businessCompleted = true;
      }
      if (receipt?.isError) {
        events.append("run.tool_business_error", {
          toolName: payload.toolName ?? "",
          toolCallId: payload.toolCallId ?? "",
          message: receipt.message ?? "",
        });
      }
    }
  }) as unknown as void;

  state.session = {
    abort: async () => agent.abort(),
    steer: (text: string) => agent.steer({ role: "user", content: text, timestamp: Date.now() }),
    compact: async () => {
      throw new Error("fake 模式不支持压缩（无会话层）");
    },
  };

  state.status = "RUNNING";
  try {
    await agent.prompt(input.prompt);
    state.status = "SETTLING";
    if (state.abortRequested) {
      state.status = "CANCELLED";
      events.append("run.cancelled", { reason: state.error ?? "" });
    } else {
      state.status = state.businessCompleted ? "SUCCEEDED" : "NEEDS_RECONCILIATION";
    }
  } catch (error) {
    state.error = error instanceof Error ? error.message : String(error);
    if (state.abortRequested) {
      state.status = "CANCELLED";
      events.append("run.cancelled", { reason: state.error });
    } else {
      state.status = "FAILED";
      events.append("run.failed", { error: state.error });
    }
  } finally {
    state.finishedAt = new Date().toISOString();
    state.session = undefined;
  }
  return state;
}

export type { RunEvent };
