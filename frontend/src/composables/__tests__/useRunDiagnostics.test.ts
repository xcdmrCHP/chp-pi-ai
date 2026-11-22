// 诊断订阅生命周期测试：ack 前不发数据、重连重订阅、退订清理、迟到帧丢弃
import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest';
import { effectScope, ref, type EffectScope, type Ref } from 'vue';

const {
  getRealtimeConnectionEpochMock,
  sendRealtimeMessageMock,
  subscribeRawRealtimeMessagesMock,
  getRunEventsPageMock,
} = vi.hoisted(() => ({
  getRealtimeConnectionEpochMock: vi.fn(),
  sendRealtimeMessageMock: vi.fn(),
  subscribeRawRealtimeMessagesMock: vi.fn(),
  getRunEventsPageMock: vi.fn(),
}));

vi.mock('../../realtime/wsClient', () => ({
  getRealtimeConnectionEpoch: getRealtimeConnectionEpochMock,
  sendRealtimeMessage: sendRealtimeMessageMock,
  subscribeRawRealtimeMessages: subscribeRawRealtimeMessagesMock,
}));

vi.mock('../../../api/runDiagnostics', () => ({
  getRunEventsPage: getRunEventsPageMock,
}));

import { useRunEventFeed } from '../useRunDiagnostics';

type RawListener = (payload: unknown) => void;

describe('useRunEventFeed', () => {
  let scope: EffectScope | null = null;
  let rawListener: RawListener | null = null;
  // 捕获订阅注册回调，用于模拟 WS 原始帧到达
  beforeEach(() => {
    vi.clearAllMocks();
    rawListener = null;
    getRealtimeConnectionEpochMock.mockReturnValue(1);
    sendRealtimeMessageMock.mockReturnValue(true);
    subscribeRawRealtimeMessagesMock.mockImplementation((listener: RawListener) => {
      rawListener = listener;
      return () => {
        rawListener = null;
      };
    });
    getRunEventsPageMock.mockResolvedValue({ events: [], has_more: false, next_after_seq: null, persisted_through_seq: null, ledger_sequence_status: 'continuous', completeness_status: 'unknown' });
  });

  afterEach(() => {
    scope?.stop();
    scope = null;
  });

  // 显式声明 Ref<string | null>：直接写 ReturnType<typeof ref<...>> 会推成含 undefined 的重载

  // 从后往前找最后一条指定类型的发送帧（运行环境 lib 不含 Array.findLast）
  function lastFrameOfType(type: string): [{ type?: string; [key: string]: unknown }] | undefined {
    const calls = sendRealtimeMessageMock.mock.calls;
    for (let index = calls.length - 1; index >= 0; index -= 1) {
      const frame = calls[index][0] as { type?: string };
      if (frame?.type === type) {
        // 返回整条调用参数元组，与 mock.calls 的形状保持一致
        return calls[index] as [{ type?: string; [key: string]: unknown }];
      }
    }
    return undefined;
  }

  function mountFeed(runId: Ref<string | null>) {
    scope = effectScope();
    let feed: ReturnType<typeof useRunEventFeed> | null = null;
    scope.run(() => {
      feed = useRunEventFeed(runId);
    });
    return feed!;
  }

  it('ack 前收到数据帧缓存不并入，ack 后才处理', async () => {
    const runId = ref<string | null>('job-7-a1');
    const feed = mountFeed(runId);
    await vi.waitFor(() => expect(sendRealtimeMessageMock).toHaveBeenCalled());

    const subscribeFrame = sendRealtimeMessageMock.mock.calls[0][0];
    expect(subscribeFrame.type).toBe('subscribe_run_events');
    expect(subscribeFrame.run_id).toBe('job-7-a1');

    // ack 前的数据帧：进入预缓冲，不产生事件
    rawListener!({ event: 'run_events', subscription_id: subscribeFrame.subscription_id, run_id: 'job-7-a1', events: [{ seq: 1, event_type: 'run.started', occurred_at: null }] });
    expect(feed.events.value).toHaveLength(0);
    // ack 之前不得发起任何补读：订阅未确认时读到的历史无从校验归属
    expect(getRunEventsPageMock).not.toHaveBeenCalled();

    // 发送 ack 后预缓冲中的帧才并入
    rawListener!({ event: 'run_events_subscribed', subscription_id: subscribeFrame.subscription_id, run_id: 'job-7-a1' });
    await vi.waitFor(() => expect(feed.events.value).toHaveLength(1));
    expect(feed.feedStatus.value).toBe('live');
  });

  it('迟到帧（订阅 ID 不匹配）被丢弃', async () => {
    const runId = ref<string | null>('job-7-a1');
    const feed = mountFeed(runId);
    await vi.waitFor(() => expect(sendRealtimeMessageMock).toHaveBeenCalled());
    const subscribeFrame = sendRealtimeMessageMock.mock.calls[0][0];

    rawListener!({ event: 'run_events_subscribed', subscription_id: subscribeFrame.subscription_id, run_id: 'job-7-a1' });
    await vi.waitFor(() => expect(feed.feedStatus.value).toBe('live'));

    // 别的订阅（旧代次残留）的数据帧：直接丢弃
    rawListener!({ event: 'run_events', subscription_id: 'stale-subscription', run_id: 'job-7-a1', events: [{ seq: 1, event_type: 'run.started' }] });
    expect(feed.events.value).toHaveLength(0);
  });

  it('重连后代次变化触发重订阅且带连续游标', async () => {
    const runId = ref<string | null>('job-7-a1');
    const feed = mountFeed(runId);
    await vi.waitFor(() => expect(sendRealtimeMessageMock).toHaveBeenCalled());
    const firstFrame = sendRealtimeMessageMock.mock.calls[0][0];

    rawListener!({ event: 'run_events_subscribed', subscription_id: firstFrame.subscription_id, run_id: 'job-7-a1' });
    await vi.waitFor(() => expect(feed.feedStatus.value).toBe('live'));

    // 实时帧推进游标到 3
    rawListener!({ event: 'run_events', subscription_id: firstFrame.subscription_id, run_id: 'job-7-a1', events: [{ seq: 1, event_type: 'run.a' }, { seq: 2, event_type: 'run.b' }, { seq: 3, event_type: 'run.c' }] });
    await vi.waitFor(() => expect(feed.events.value).toHaveLength(3));

    // 模拟重连：代次自增
    getRealtimeConnectionEpochMock.mockReturnValue(2);
    // 代次轮询间隔 300ms
    await new Promise((resolve) => setTimeout(resolve, 400));

    const resubscribe = lastFrameOfType('subscribe_run_events');
    expect(resubscribe).toBeDefined();
    // 重订阅带连续游标，实现断点续传
    expect(resubscribe![0].after_seq).toBe(3);
    expect(resubscribe![0].subscription_id).not.toBe(firstFrame.subscription_id);

    // 旧订阅 ID 的帧在新代次下应被丢弃
    rawListener!({ event: 'run_events', subscription_id: firstFrame.subscription_id, run_id: 'job-7-a1', events: [{ seq: 4, event_type: 'run.d' }] });
    expect(feed.events.value).toHaveLength(3);
  });

  it('切换 Run 时退订旧订阅并重置游标', async () => {
    const runId = ref<string | null>('job-7-a1');
    const feed = mountFeed(runId);
    await vi.waitFor(() => expect(sendRealtimeMessageMock).toHaveBeenCalled());
    const firstFrame = sendRealtimeMessageMock.mock.calls[0][0];
    rawListener!({ event: 'run_events_subscribed', subscription_id: firstFrame.subscription_id, run_id: 'job-7-a1' });
    rawListener!({ event: 'run_events', subscription_id: firstFrame.subscription_id, run_id: 'job-7-a1', events: [{ seq: 1, event_type: 'run.a' }] });
    await vi.waitFor(() => expect(feed.events.value).toHaveLength(1));

    // 切换 Run：先退订旧订阅
    runId.value = 'job-8-a1';
    await vi.waitFor(() => {
      const unsubscribe = lastFrameOfType('unsubscribe_run_events');
      expect(unsubscribe).toBeDefined();
      expect(unsubscribe![0].subscription_id).toBe(firstFrame.subscription_id);
    });

    // 新订阅是新 Run，游标从 0 开始
    await vi.waitFor(() => {
      const resubscribe = lastFrameOfType('subscribe_run_events');
      expect(resubscribe![0].run_id).toBe('job-8-a1');
      expect(resubscribe![0].after_seq).toBe(0);
    });
    expect(feed.events.value).toHaveLength(0);
  });

  it('卸载时发送退订并清理监听', async () => {
    const runId = ref<string | null>('job-7-a1');
    const feed = mountFeed(runId);
    await vi.waitFor(() => expect(sendRealtimeMessageMock).toHaveBeenCalled());

    feed.dispose();
    const unsubscribe = lastFrameOfType('unsubscribe_run_events');
    expect(unsubscribe).toBeDefined();
    // 原始帧监听已注销
    expect(rawListener).toBeNull();
  });

  it('ack 携带的 RunID 与期望不符时不进入 live', async () => {
    const runId = ref<string | null>('job-7-a1');
    const feed = mountFeed(runId);
    await vi.waitFor(() => expect(sendRealtimeMessageMock).toHaveBeenCalled());
    const subscribeFrame = sendRealtimeMessageMock.mock.calls[0][0];

    rawListener!({ event: 'run_events_subscribed', subscription_id: subscribeFrame.subscription_id, run_id: 'job-99-a1' });
    expect(feed.feedStatus.value).not.toBe('live');
  });
});
