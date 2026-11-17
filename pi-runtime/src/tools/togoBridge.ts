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

export interface ToolBridgeOptions {
  readonly backendBaseUrl: string;
  readonly runId: string;
  readonly leaseEpoch: number;
  readonly internalToken: string;
  /** Python 侧工具执行超时；超时视为未知副作用，不做自动重试。 */
  readonly timeoutMs?: number;
}

const DEFAULT_TIMEOUT_MS = 15_000;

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

/** 构造本原型需要的两个协作工具。 */
export function buildToolBridge(options: ToolBridgeOptions): AgentTool<any>[] {
  const chatMessage: AgentTool<any> = {
    name: "send_chat_msg",
    label: "在聊天室发言",
    description: "在当前聊天室发送一条消息。发言内容会展示给用户和其他 Agent。",
    parameters: {
      type: "object",
      properties: {
        msg: { type: "string", description: "要发送的消息正文" },
      },
      required: ["msg"],
    },
    execute: async (toolCallId, params) => {
      const args = params as { msg?: string };
      const reply = await executeOnBackend(options, toolCallId, "send_chat_msg", { msg: args.msg ?? "" });
      return toAgentResult(reply);
    },
  };

  const finishAction: AgentTool<any> = {
    name: "finish_action",
    label: "结束本轮行动",
    description: "结束当前轮次的行动，把发言机会交给队友。已完成所有行动时必须调用。",
    parameters: {
      type: "object",
      properties: {
        reason: { type: "string", description: "可选：结束原因" },
      },
    },
    execute: async (toolCallId, params) => {
      const args = params as { reason?: string };
      const reply = await executeOnBackend(options, toolCallId, "finish_action", { reason: args.reason ?? "" });
      return toAgentResult(reply);
    },
  };

  return [chatMessage, finishAction];
}
