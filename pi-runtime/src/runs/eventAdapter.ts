/**
 * 事件适配：把 Pi 的 AgentEvent 归一成本平台的 run 事件。
 *
 * 为什么要有这一层：Pi 的事件结构会随小版本变化，而 Python 侧、WebSocket、
 * `run_events` 表都依赖本平台的事件格式。所有对 Pi 事件字段的直接访问都收敛在这里，
 * 升级 SDK 时只需要改这个文件并跑契约测试。
 */

import type { AgentSessionEvent } from "@earendil-works/pi-coding-agent";
import type { RunEventStore } from "./runEventStore.js";

/**
 * 适配器的输入是 `AgentSession` 事件，它比裸 `Agent` 多出会话级事件
 * （settled、压缩、队列变化等）。用结构化窄类型而不是 import 具体事件类型，
 * 是为了让 SDK 小版本新增字段时不至于编译失败。
 */
type SessionEvent = AgentSessionEvent & Record<string, unknown>;

/** 落库并广播的 run 事件。`seq` 由 Runtime 单调分配，供断线重连补齐。 */
export interface RunEvent {
  readonly eventId: string;
  readonly runId: string;
  readonly seq: number;
  readonly eventType: string;
  readonly occurredAt: string;
  readonly payload: Record<string, unknown>;
}

/** 从 Pi 事件里抽取可展示的最小信息，避免把整条 transcript 塞进事件表。 */
function summarizeMessage(message: unknown): Record<string, unknown> {
  if (typeof message !== "object" || message === null) {
    return {};
  }
  const msg = message as { role?: string; content?: unknown };
  const summary: Record<string, unknown> = { role: msg.role ?? "unknown" };
  if (typeof msg.content === "string") {
    summary.text = msg.content;
  } else if (Array.isArray(msg.content)) {
    // 只保留文本块；图片等大对象不进事件表，避免体积失控。
    const texts = msg.content
      .filter((block): block is { type: string; text?: string } => typeof block === "object" && block !== null)
      .filter((block) => block.type === "text" && typeof block.text === "string")
      .map((block) => block.text as string);
    if (texts.length > 0) {
      summary.text = texts.join("\n");
    }
  }
  return summary;
}

export class EventAdapter {
  private seq = 0;
  private readonly events: RunEvent[] = [];

  /** 由运行时注入磁盘缓冲，适配器仍是唯一的 seq 分配方。 */
  constructor(private readonly runId: string, private readonly store: RunEventStore) {}

  /** 记录一条平台事件；seq 从 1 开始，保证 `?after_seq=0` 能拿到全部。 */
  append(eventType: string, payload: Record<string, unknown>): RunEvent {
    this.seq += 1;
    const event: RunEvent = {
      eventId: `${this.runId}-${this.seq}`,
      runId: this.runId,
      seq: this.seq,
      eventType,
      occurredAt: new Date().toISOString(),
      payload,
    };
    this.events.push(event);
    // 内存仍是当前进程的读取源，磁盘缓冲只补足重启后的恢复窗口。
    this.store.append(event);
    return event;
  }

  /** 按游标取增量，用于 WebSocket 重连补齐。 */
  since(afterSeq: number): RunEvent[] {
    return this.events.filter((event) => event.seq > afterSeq);
  }

  all(): RunEvent[] {
    return [...this.events];
  }

  /** 把 Pi 的原始事件映射成平台事件。返回 undefined 表示该事件不需要落库。 */
  adapt(piEvent: SessionEvent): RunEvent | undefined {
    switch (piEvent.type) {
      case "agent_start":
        return this.append("run.agent_start", {});
      case "turn_start":
        return this.append("run.turn_start", {});
      case "turn_end":
        return this.append("run.turn_end", {
          toolResultCount: Array.isArray(piEvent.toolResults) ? piEvent.toolResults.length : 0,
        });
      case "message_start":
        return this.append("run.message_start", summarizeMessage(piEvent.message));
      case "message_end":
        return this.append("run.message_end", summarizeMessage(piEvent.message));
      case "tool_execution_start":
        return this.append("run.tool_start", {
          toolName: (piEvent as { toolName?: string }).toolName ?? "",
          toolCallId: (piEvent as { toolCallId?: string }).toolCallId ?? "",
        });
      case "tool_execution_end":
        return this.append("run.tool_end", {
          toolName: (piEvent as { toolName?: string }).toolName ?? "",
          toolCallId: (piEvent as { toolCallId?: string }).toolCallId ?? "",
          isError: Boolean((piEvent as { isError?: boolean }).isError),
        });
      case "agent_settled":
        // 会话彻底settle：不再有自动重试、压缩或排队续跑。
        return this.append("run.agent_settled", {
          aborted: Boolean((piEvent as { aborted?: boolean }).aborted),
        });
      case "compaction_start":
        return this.append("run.compaction_start", {
          reason: String((piEvent as { reason?: string }).reason ?? ""),
        });
      case "queue_update": {
        // 只记数量：队列内容是模型输入的一部分，不进事件表。
        const queue = piEvent as unknown as { steering?: readonly string[]; followUp?: readonly string[] };
        return this.append("run.queue_update", {
          steering: queue.steering?.length ?? 0,
          followUp: queue.followUp?.length ?? 0,
        });
      }
      case "agent_end": {
        const messages = Array.isArray(piEvent.messages) ? piEvent.messages : [];
        return this.append("run.agent_end", { messageCount: messages.length });
      }
      default:
        // 流式增量（message_update）量太大，不进事件表；落库只保留边界事件。
        return undefined;
    }
  }
}
