// 运行事件连续游标状态机测试：补页合并、缺口暂停、乱序超限、去重
import { describe, expect, it } from 'vitest';
import {
  createRunEventCursorState,
  ingestRunEvent,
  ingestRunEventPage,
  recordBackfillOutcome,
  resetGapRetry,
  GAP_STALL_LIMIT,
  OUT_OF_ORDER_BUFFER_LIMIT,
} from '../runEventCursor';

describe('runEventCursor', () => {
  it('连续帧按序并入并推进游标', () => {
    const state = createRunEventCursorState();
    expect(ingestRunEvent(state, { seq: 1, event_type: 'run.started', occurred_at: '2026-01-01T00:00:00Z' })).toHaveLength(1);
    expect(ingestRunEvent(state, { seq: 2, event_type: 'run.finished', occurred_at: null })).toHaveLength(1);
    expect(state.cursorSeq).toBe(2);
    expect(state.events.map((event) => event.seq)).toEqual([1, 2]);
  });

  it('重复帧去重且不推进游标', () => {
    const state = createRunEventCursorState();
    ingestRunEvent(state, { seq: 1, event_type: 'run.started' });
    expect(ingestRunEvent(state, { seq: 1, event_type: 'run.started' })).toHaveLength(0);
    expect(state.events).toHaveLength(1);
    expect(state.cursorSeq).toBe(1);
  });

  it('乱序帧进入缓冲且触发缺口状态，游标不推进', () => {
    const state = createRunEventCursorState();
    expect(ingestRunEvent(state, { seq: 3, event_type: 'run.started' })).toHaveLength(0);
    expect(state.status).toBe('gap');
    expect(state.gapFromSeq).toBe(1);
    expect(state.cursorSeq).toBe(0);
    expect(state.bufferedCount).toBe(1);
  });

  it('缺口补齐后按序并入缓冲事件', () => {
    const state = createRunEventCursorState();
    ingestRunEvent(state, { seq: 3, event_type: 'run.started' });
    ingestRunEvent(state, { seq: 2, event_type: 'run.tool' });
    expect(state.cursorSeq).toBe(0);
    expect(ingestRunEvent(state, { seq: 1, event_type: 'run.started' })).toHaveLength(3);
    expect(state.events.map((event) => event.seq)).toEqual([1, 2, 3]);
    expect(state.status).toBe('pending');
    expect(state.bufferedCount).toBe(0);
  });

  it('乱序缓冲超限后暂停收帧', () => {
    const state = createRunEventCursorState();
    for (let seq = 2; seq <= OUT_OF_ORDER_BUFFER_LIMIT + 1; seq += 1) {
      ingestRunEvent(state, { seq, event_type: 'run.tick' });
    }
    expect(state.status).toBe('paused');
    // 超限后继续来的帧不再增加缓冲
    ingestRunEvent(state, { seq: OUT_OF_ORDER_BUFFER_LIMIT + 2, event_type: 'run.tick' });
    expect(state.bufferedCount).toBe(OUT_OF_ORDER_BUFFER_LIMIT);
  });

  it('补页并入历史并在缺口补齐后解除缺口', () => {
    const state = createRunEventCursorState();
    ingestRunEvent(state, { seq: 4, event_type: 'run.started' });
    expect(state.status).toBe('gap');
    const added = ingestRunEventPage(state, [
      { seq: 1, event_type: 'run.started' },
      { seq: 2, event_type: 'run.tool' },
      { seq: 3, event_type: 'run.tool' },
    ]);
    // 补页接上缺口后，缓冲里的 4 应当立即接通，而不是下次再来帧才并入
    expect(added.map((event) => event.seq)).toEqual([1, 2, 3, 4]);
    expect(state.status).toBe('pending');
    expect(state.cursorSeq).toBe(4);
    expect(state.bufferedCount).toBe(0);
  });

  it('补页本身跳号时登记缺口并缓冲', () => {
    const state = createRunEventCursorState();
    ingestRunEventPage(state, [
      { seq: 1, event_type: 'run.started' },
      { seq: 3, event_type: 'run.tool' },
    ]);
    expect(state.status).toBe('gap');
    expect(state.gapFromSeq).toBe(2);
    expect(state.bufferedCount).toBe(1);
  });

  it('同一缺口连续无进展达到阈值后暂停，人工重查后恢复', () => {
    const state = createRunEventCursorState();
    ingestRunEvent(state, { seq: 5, event_type: 'run.started' });
    for (let i = 0; i < GAP_STALL_LIMIT - 1; i += 1) {
      recordBackfillOutcome(state, false);
    }
    expect(state.status).toBe('gap');
    // 第 3 轮无进展：暂停
    recordBackfillOutcome(state, false);
    expect(state.status).toBe('paused');
    // 有进展清零计数
    resetGapRetry(state);
    expect(state.gapStallCount).toBe(0);
    // 补页接上后游标按序推进到 5（缓冲区里的 5 也一并接通），恢复 pending
    ingestRunEventPage(state, [
      { seq: 1, event_type: 'run.started' },
      { seq: 2, event_type: 'run.started' },
      { seq: 3, event_type: 'run.started' },
      { seq: 4, event_type: 'run.started' },
    ]);
    expect(state.status).toBe('pending');
    expect(state.cursorSeq).toBe(5);
  });

  it('seq 非法的帧被丢弃', () => {
    const state = createRunEventCursorState();
    expect(ingestRunEvent(state, { event_type: 'run.started' })).toHaveLength(0);
    expect(ingestRunEvent(state, { seq: 'x', event_type: 'run.started' })).toHaveLength(0);
    expect(ingestRunEvent(state, { seq: Number.NaN, event_type: 'run.started' })).toHaveLength(0);
    expect(state.events).toHaveLength(0);
  });
});
