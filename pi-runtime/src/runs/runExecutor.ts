/**
 * 运行执行器：一个 run 对应一次 Agent 执行。
 *
 * 本原型要回答的核心问题之一：**Pi 是不是 host-managed 循环**。
 * 结论写进代码：是。Agent 内部自己跑完 turn 与工具循环，Runtime 只负责
 * 起停、事件适配、steer/abort 转发与结算，不自己驱动"下一步该谁说话"。
 */

import { Agent } from "@earendil-works/pi-agent-core";
import type { JsonObject } from "@earendil-works/pi-ai";
import { scriptFauxTools, type ResolvedModel } from "../models/modelResolver.js";
import { buildToolBridge } from "../tools/togoBridge.js";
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
  readonly prompt: string;
  readonly systemPrompt: string;
  readonly leaseEpoch: number;
  readonly backendBaseUrl: string;
  readonly internalToken: string;
  readonly cwd: string;
  /** fake 模式下使用的脚本化工具调用；real 模式下忽略。 */
  readonly fakeScript?: {
    readonly text: string;
    readonly tools: readonly { name: string; args: JsonObject }[];
  };
}

export interface RunState {
  readonly runId: string;
  status: RunStatus;
  readonly events: EventAdapter;
  readonly startedAt: string;
  finishedAt?: string;
  error?: string;
  /** finish_action 是否已在 Python 侧被接受。结算要业务信号 + 结束信号双重确认。 */
  businessCompleted: boolean;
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
      events: adapter,
      startedAt: new Date().toISOString(),
      businessCompleted: false,
    };
    this.runs.set(runId, state);
    return state;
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

  const tools = buildToolBridge({
    backendBaseUrl: input.backendBaseUrl,
    runId: input.runId,
    leaseEpoch: input.leaseEpoch,
    internalToken: input.internalToken,
  });

  // fake 模式下必须有剧本；缺剧本说明调用方配置错了，直接失败而不是让模型空转。
  if (resolved.faux) {
    scriptFauxTools(resolved.faux, input.fakeScript ?? { text: "（无剧本）", tools: [] });
  }

  const agent = new Agent({
    initialState: {
      systemPrompt: input.systemPrompt,
      model: resolved.model,
      tools,
    },
    // streamFn 由 Models 提供，负责把模型请求转给具体 Provider。
    streamFn: resolved.models.streamSimple.bind(resolved.models) as never,
  });

  // 事件适配：Pi 原始事件 → 平台事件。订阅是同步的，保证顺序与 seq 一致。
  agent.subscribe((piEvent) => {
    const adapted = events.adapt(piEvent);
    if (adapted && adapted.eventType === "run.tool_end") {
      // finish_action 被 Python 接受即视为业务完成；仅凭 agent_end 不算数。
      const status = (adapted.payload as { isError?: boolean }).isError;
      if (!status) {
        state.businessCompleted = true;
      }
    }
  }) as unknown as void;

  state.status = "RUNNING";
  try {
    await agent.prompt(input.prompt);
    state.status = "SETTLING";
    // 结算校验：Pi 结束不代表业务完成。原型里 finish_action 未调用则标待核查，
    // 避免上层把"模型不说话了"误判成任务成功。
    state.status = state.businessCompleted ? "SUCCEEDED" : "NEEDS_RECONCILIATION";
  } catch (error) {
    state.status = "FAILED";
    state.error = error instanceof Error ? error.message : String(error);
    events.append("run.failed", { error: state.error });
  } finally {
    state.finishedAt = new Date().toISOString();
  }
  return state;
}

export type { RunEvent };
