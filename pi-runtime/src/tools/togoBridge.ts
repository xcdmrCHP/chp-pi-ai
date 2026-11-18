/**
 * 工具桥：把 Pi 的工具调用转成对 Python 业务接口的 HTTP 调用。
 *
 * 设计意图：协作语义（能不能发言、这一轮是否该结束、是否重复调用）必须由 Python 判定，
 * Node 只做协议转换。因此这里不缓存业务状态，也不做"看起来合理"的本地放行。
 */

import type { AgentTool, AgentToolResult } from "@earendil-works/pi-agent-core";

/** 单次工具调用的回执，来自 Python `/internal/v1/tools/execute`。 */
export interface ToolExecutionReply {
  readonly status: "ok" | "duplicate" | "rejected" | "error";
  readonly message?: string;
  readonly completed?: boolean;
  readonly resultText: string;
}

/** 单次工具调用的业务回执，按 toolCallId 记录后再参与结算。 */
export interface ToolReceipt {
  readonly toolName: string;
  /** Python 业务侧是否认可"本轮可以结束"。`duplicate` 会保留首次的真实值。 */
  readonly completed: boolean;
  readonly isError: boolean;
  readonly message?: string;
}

export interface ToolBridgeOptions {
  readonly backendBaseUrl: string;
  readonly runId: string;
  readonly leaseEpoch: number;
  readonly internalToken: string;
  /** Python 侧工具执行超时；超时视为未知副作用，不做自动重试。 */
  readonly timeoutMs?: number;
}

const DEFAULT_TIMEOUT_MS = 15_000;

/** Python 下发的工具定义（OpenAI function schema 原样保留）。 */
export interface ToolSchema {
  readonly type?: string;
  readonly function: {
    readonly name: string;
    readonly description?: string;
    readonly parameters?: Record<string, unknown>;
  };
  /** 该工具成功即意味着"本轮行动结束"。 */
  readonly marks_turn_finish?: boolean;
}

/**
 * 从 Python 拉取本次运行的可用工具。
 *
 * 必须向业务侧要定义，不能在 Node 里写死：参数名、必填项与授权范围都由业务决定，
 * 两边各写一份必然漂移（真实运行过 `finish_action` 参数不匹配、`send_chat_msg`
 * 缺 `room_name` 的链路）。
 */
export async function fetchToolSchemas(options: ToolBridgeOptions): Promise<ToolSchema[]> {
  const response = await fetch(`${options.backendBaseUrl}/internal/v1/tools/schema`, {
    method: "POST",
    headers: {
      "content-type": "application/json",
      "x-internal-token": options.internalToken,
    },
    body: JSON.stringify({ run_id: options.runId }),
  });
  if (!response.ok) {
    throw new Error(`拉取工具清单失败: HTTP ${response.status}`);
  }
  const payload = (await response.json()) as { status?: string; message?: string; tools?: ToolSchema[] };
  if (payload.status !== "ok") {
    throw new Error(`拉取工具清单被拒: ${payload.message ?? payload.status}`);
  }
  return payload.tools ?? [];
}

/**
 * 调用 Python 执行一个工具。
 *
 * 超时或网络错误**不重试**：这类工具的副作用可能已经在 Python 侧落库，
 * 盲目重试会重复发言。调用方拿到的错误会让 run 进入待核查。
 */
async function executeOnBackend(
  options: ToolBridgeOptions,
  toolCallId: string,
  toolName: string,
  args: Record<string, unknown>,
): Promise<ToolExecutionReply> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), options.timeoutMs ?? DEFAULT_TIMEOUT_MS);
  try {
    const response = await fetch(`${options.backendBaseUrl}/internal/v1/tools/execute`, {
      method: "POST",
      headers: {
        "content-type": "application/json",
        "x-internal-token": options.internalToken,
      },
      body: JSON.stringify({
        run_id: options.runId,
        lease_epoch: options.leaseEpoch,
        tool_call_id: toolCallId,
        tool_name: toolName,
        args,
      }),
      signal: controller.signal,
    });
    if (!response.ok) {
      return { status: "error", resultText: `工具执行失败: HTTP ${response.status}` };
    }
    const payload = (await response.json()) as {
      status?: string;
      message?: string;
      completed?: boolean;
      result_text?: string;
    };
    const status = (payload.status ?? "error") as ToolExecutionReply["status"];
    return {
      status,
      message: payload.message,
      completed: payload.completed,
      resultText: payload.result_text ?? "",
    };
  } catch (error) {
    const reason = error instanceof Error ? error.message : String(error);
    return { status: "error", resultText: `工具执行异常: ${reason}` };
  } finally {
    clearTimeout(timer);
  }
}

/** 把回执包装成 Pi 期望的结果结构。 */
function toAgentResult(reply: ToolExecutionReply): AgentToolResult<{ status: string }> {
  const isError = reply.status === "error" || reply.status === "rejected";
  return {
    content: [{ type: "text", text: reply.resultText || reply.message || reply.status }],
    details: { status: reply.status },
    isError,
    // finish_action 语义上要求停止本轮：交给 Pi 提前结束，避免再向模型要一次回复。
    terminate: reply.completed === true,
  };
}

/**
 * 把 Python 下发的 schema 逐个包装成 Pi 的 AgentTool。
 *
 * `onReceipt` 让运行时在结算时使用**业务回执**而不是 `isError`：
 * `duplicate` 既不是错误也不是完成，仅凭 isError 会把"首次失败 + 重放"判成成功。
 */
export function buildToolBridge(
  options: ToolBridgeOptions,
  schemas: readonly ToolSchema[],
  onReceipt?: (toolCallId: string, receipt: ToolReceipt) => void,
): AgentTool<any>[] {
  return schemas.map((schema) => {
    const fn = schema.function;
    const tool: AgentTool<any> = {
      name: fn.name,
      label: fn.name,
      description: fn.description ?? "",
      parameters: fn.parameters ?? { type: "object", properties: {} },
      execute: async (toolCallId: string, params: unknown) => {
        const args = (params ?? {}) as Record<string, unknown>;
        const reply = await executeOnBackend(options, toolCallId, fn.name, args);
        onReceipt?.(toolCallId, {
          toolName: fn.name,
          completed: reply.completed === true,
          isError: reply.status === "error" || reply.status === "rejected",
          message: reply.message,
        });
        return toAgentResult(reply);
      },
    };
    return tool;
  });
}
