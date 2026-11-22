/**
 * 运行事件连续游标状态机。
 *
 * 设计意图：诊断页对事件完整性的要求高于普通实时展示——后端唤醒不保证不丢帧，
 * 因此采用「连续游标」模型：只有与当前游标恰好衔接（seq === cursor + 1）的事件
 * 才被确认并入序列，其余进入乱序缓冲；一旦检测到缺口，游标停止推进并进入缺口
 * 状态，等待 HTTP 分页补历史；同一缺口连续多轮补读无进展则暂停自动收帧，
 * 标记为「缺口，需人工重查」。
 */

// 单个诊断事件的原始帧结构（payload 由后端白名单裁剪，前端只透传安全字段）
export type RawRunDiagnosticEvent = {
  seq?: unknown;
  event_type?: unknown;
  occurred_at?: unknown;
  [key: string]: unknown;
};

// 事件摘要：只保留角色、工具名、计数与布尔标志，正文/参数/输出永不参与渲染
export type RunDiagnosticEventSummary = {
  role: string | null;
  tool_name: string | null;
  count: number | null;
  flags: Record<string, boolean>;
};

// 已被游标确认、可直接渲染的事件（不携带正文/参数/输出等敏感内容）
export type RunDiagnosticEvent = {
  seq: number;
  event_type: string;
  occurred_at: string | null;
  payload: RunDiagnosticEventSummary;
};

// 收集 payload 中允许展示的布尔标志；未登记的键直接忽略
const SAFE_FLAG_KEYS = ['success', 'completed', 'cancelled', 'truncated'] as const;

// 把原始 payload 收敛成摘要，确保即使上游多传字段也不会被渲染
function summarizePayload(raw: unknown): RunDiagnosticEventSummary {
  const source = (raw ?? {}) as Record<string, unknown>;
  const flags: Record<string, boolean> = {};
  for (const key of SAFE_FLAG_KEYS) {
    if (typeof source[key] === 'boolean') {
      flags[key] = source[key] as boolean;
    }
  }
  return {
    role: typeof source.role === 'string' ? source.role : null,
    tool_name: typeof source.tool_name === 'string' ? source.tool_name : null,
    count: typeof source.count === 'number' && Number.isFinite(source.count) ? source.count : null,
    flags,
  };
}

// 游标整体状态：pending=正常收集；gap=检测到缺口等待补齐；paused=连续无进展暂停
export type RunEventCursorStatus = 'pending' | 'gap' | 'paused';

// 同一缺口连续无补齐进展的容忍轮次，超过即暂停自动收帧
export const GAP_STALL_LIMIT = 3;
// 乱序缓冲上限：超限说明缺口长期未补齐，继续缓冲只会放大内存与误读风险
export const OUT_OF_ORDER_BUFFER_LIMIT = 200;

export type RunEventCursorState = {
  /** 最后一个已确认事件的 seq；尚未确认任何事件时为 0 */
  cursorSeq: number;
  status: RunEventCursorStatus;
  /** 检测到的缺口起点（cursorSeq + 1），仅 gap/paused 状态有值 */
  gapFromSeq: number | null;
  /** 缺口处连续无进展的补读轮次 */
  gapStallCount: number;
  /** 乱序缓冲事件数（等待缺口补齐后按序并入） */
  bufferedCount: number;
  /** 已确认事件（按 seq 升序），供时间线渲染 */
  events: RunDiagnosticEvent[];
  /** 乱序缓冲（seq → 原始帧），内部使用，不进渲染 */
  buffer: Map<number, RawRunDiagnosticEvent>;
};

export function createRunEventCursorState(): RunEventCursorState {
  return {
    cursorSeq: 0,
    status: 'pending',
    gapFromSeq: null,
    gapStallCount: 0,
    bufferedCount: 0,
    events: [],
    buffer: new Map(),
  };
}

// 从原始帧中提取安全渲染所需的最小字段，字段缺失或非法时不产生确认事件
function normalizeDiagnosticEvent(raw: RawRunDiagnosticEvent): RunDiagnosticEvent | null {
  const seq = raw?.seq;
  const eventType = raw?.event_type;
  // seq 必须是有限数字、类型必须有值，否则该帧不可信，直接丢弃
  if (typeof seq !== 'number' || !Number.isFinite(seq) || typeof eventType !== 'string' || !eventType) {
    return null;
  }
  // occurred_at 可为 null，前端展示「未知时间」而非编造时间
  return {
    seq,
    event_type: eventType,
    occurred_at: typeof raw.occurred_at === 'string' && raw.occurred_at ? raw.occurred_at : null,
    payload: summarizePayload(raw.payload),
  };
}

// 首次发现缺口：游标停在缺口前，登记缺口起点并清零无进展计数
function enterGap(state: RunEventCursorState): void {
  if (state.status === 'pending') {
    state.status = 'gap';
    state.gapStallCount = 0;
  }
  state.gapFromSeq = state.cursorSeq + 1;
}

// 清除缺口状态：补读或缓冲并入已覆盖缺口，恢复常规收集
function exitGap(state: RunEventCursorState): void {
  state.status = 'pending';
  state.gapFromSeq = null;
  state.gapStallCount = 0;
}

// 确认单个事件并入序列并推进游标
function commitEvent(state: RunEventCursorState, event: RunDiagnosticEvent): void {
  state.cursorSeq = event.seq;
  state.events.push(event);
}

// 缺口被补齐后，把缓冲中与游标连续的事件逐个按序并入，直到再次断链
function drainBuffer(state: RunEventCursorState): void {
  for (;;) {
    const next = state.buffer.get(state.cursorSeq + 1);
    if (!next) {
      break;
    }
    state.buffer.delete(state.cursorSeq + 1);
    state.bufferedCount -= 1;
    const normalized = normalizeDiagnosticEvent(next);
    if (normalized === null) {
      continue;
    }
    commitEvent(state, normalized);
  }
}

/**
 * 摄入一帧实时事件，返回本轮新确认的事件（可能 0 到多个，缓冲衔接时连带并入）。
 * 调用方无需感知内部分支，只按返回数组决定渲染增量。
 */
export function ingestRunEvent(
  state: RunEventCursorState,
  raw: RawRunDiagnosticEvent,
): RunDiagnosticEvent[] {
  const seq = raw?.seq;
  const before = state.events.length;

  if (typeof seq !== 'number' || !Number.isFinite(seq)) {
    // seq 非法的帧不可参与连续性判断，直接丢弃
    return [];
  }
  if (seq <= state.cursorSeq) {
    // 重复帧去重：游标只前进不回退，重复不产生任何副作用
    return [];
  }

  if (seq === state.cursorSeq + 1) {
    const normalized = normalizeDiagnosticEvent(raw);
    if (normalized === null) {
      return [];
    }
    commitEvent(state, normalized);
    // 游标推进后尝试消化缓冲中衔接的后续事件
    drainBuffer(state);
    if (state.bufferedCount === 0 && state.status !== 'pending') {
      // 缓冲已清空且无等待帧，缺口彻底解除
      exitGap(state);
    }
    return state.events.slice(before);
  }

  // seq > cursor + 1：落在缺口之后，进入乱序缓冲等待补齐
  enterGap(state);
  if (state.buffer.has(seq)) {
    // 同一 seq 已在缓冲中：重推不改写已缓存的帧，也不重复计数
    return [];
  }
  if (state.bufferedCount >= OUT_OF_ORDER_BUFFER_LIMIT) {
    // 缓冲已满：继续缓存只会放大内存与误读风险，置 paused 等人工重查
    state.status = 'paused';
    return [];
  }
  state.buffer.set(seq, raw);
  state.bufferedCount += 1;
  if (state.bufferedCount >= OUT_OF_ORDER_BUFFER_LIMIT) {
    // 刚好填满即暂停：不等到下一帧才暴露“已无法再用缓冲吸收”这个事实
    state.status = 'paused';
  }
  return [];
}

/**
 * 将 HTTP 分页补读的事件批量并入游标（要求调用方按 seq 升序传入）。
 * 返回本轮新增的确认事件；游标有推进即视为缺口有进展。
 */
export function ingestRunEventPage(
  state: RunEventCursorState,
  rawEvents: RawRunDiagnosticEvent[],
): RunDiagnosticEvent[] {
  const before = state.events.length;
  for (const raw of rawEvents) {
    const seq = raw?.seq;
    if (typeof seq !== 'number' || !Number.isFinite(seq) || seq <= state.cursorSeq) {
      // 非法帧与重复帧在补读场景同样直接跳过
      continue;
    }
    if (seq > state.cursorSeq + 1) {
      // 分页数据本身仍跳过了缺口：登记缺口并缓冲，等下一页或人工重查
      enterGap(state);
      if (!state.buffer.has(seq) && state.bufferedCount < OUT_OF_ORDER_BUFFER_LIMIT) {
        state.buffer.set(seq, raw);
        state.bufferedCount += 1;
      }
      continue;
    }
    const normalized = normalizeDiagnosticEvent(raw);
    if (normalized === null) {
      continue;
    }
    commitEvent(state, normalized);
    drainBuffer(state);
  }
  if (state.gapFromSeq !== null && state.cursorSeq >= state.gapFromSeq) {
    // 游标已越过缺口起点，缺口被补齐
    exitGap(state);
  }
  return state.events.slice(before);
}

/**
 * 登记一轮补读的整体结果。
 * 同一缺口连续 GAP_STALL_LIMIT 轮无进展后进入 paused，需人工重查；
 * 有进展时清零计数继续等待完全追平。
 */
export function recordBackfillOutcome(state: RunEventCursorState, advanced: boolean): void {
  if (state.status === 'pending') {
    return;
  }
  if (advanced) {
    state.gapStallCount = 0;
    return;
  }
  state.gapStallCount += 1;
  if (state.gapStallCount >= GAP_STALL_LIMIT) {
    state.status = 'paused';
  }
}

/**
 * 人工触发重查：清零缺口等待计数并恢复收帧（保持 gap 等待补齐）。
 * 不清空游标与已确认事件，保证时间线不重复渲染。
 */
export function resetGapRetry(state: RunEventCursorState): void {
  if (state.status === 'paused' || state.status === 'gap') {
    state.gapStallCount = 0;
    state.status = 'gap';
    state.gapFromSeq = state.cursorSeq + 1;
  }
}
