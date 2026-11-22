/**
 * 运行诊断订阅生命周期。
 *
 * 设计意图：诊断页通过共享 WS 连接订阅单个 Run 的事件流。订阅帧必须等
 * ack（run_events_subscribed）之后才补发历史/接收实时帧；重连后代次变化，
 * 旧连接上的迟到帧一律丢弃并按连续游标重新订阅；卸载或切换 Run 时退订。
 */
import { onBeforeUnmount, ref, watch, type Ref } from 'vue';
import {
  getRealtimeConnectionEpoch,
  sendRealtimeMessage,
  subscribeRawRealtimeMessages,
} from '../realtime/wsClient';
import {
  createRunEventCursorState,
  ingestRunEvent,
  ingestRunEventPage,
  recordBackfillOutcome,
  resetGapRetry,
  type RunDiagnosticEvent,
  type RunEventCursorState,
} from '../realtime/runEventCursor';
import { getRunDetail, getRunEventsPage, getRunsPage, type RunSummary } from '../api/runDiagnostics';

// 订阅帧 ack 事件名（后端收到订阅后回一帧再开始推数据）
const SUBSCRIBED_EVENT = 'run_events_subscribed';
// 实时数据帧事件名
const DATA_EVENT = 'run_events';
// ack 前缓存实时帧的上限，防止未订阅期间恶意/异常帧撑爆内存
const PRE_ACK_BUFFER_LIMIT = 500;

export type RunEventFeedStatus = 'connecting' | 'live' | 'gap' | 'paused';

export type RunEventFeedState = {
  status: RunEventFeedStatus;
  cursorSeq: number;
  gapFromSeq: number | null;
  bufferedCount: number;
};

export function useRunEventFeed(runId: Ref<string | null>) {
  // 游标状态机（非响应式内核 + 响应式投影，避免每帧触发深层依赖）
  const cursor: RunEventCursorState = createRunEventCursorState();
  const events = ref<RunDiagnosticEvent[]>([]);
  const feedStatus = ref<RunEventFeedStatus>('connecting');
  const gapFromSeq = ref<number | null>(null);
  const bufferedCount = ref(0);
  // 游标快照：由 syncProjection 统一更新，供页面展示“已连续消费到哪”
  const cursorSeq = ref(0);

  // 当前订阅的连接代次与订阅 ID；epoch 不匹配的帧视为旧连接迟到帧
  let subscriptionEpoch = -1;
  let subscriptionId: string | null = null;
  let ackedRunId: string | null = null;
  let wantRunId: string | null = null;
  // ack 前到达的数据帧缓存，等 ack 后按序并入
  const preAckBuffer: Array<Record<string, unknown>> = [];
  // 补读串行化标记，避免重连风暴下并发补页打乱游标
  let backfillInFlight = false;
  let backfillPending = false;
  let disposed = false;
  let rawUnsubscribe: (() => void) | null = null;

  // 把游标内核状态投影到响应式引用，供模板渲染
  function syncProjection(): void {
    events.value = [...cursor.events];
    bufferedCount.value = cursor.bufferedCount;
    gapFromSeq.value = cursor.gapFromSeq;
    cursorSeq.value = cursor.cursorSeq;
    if (cursor.status === 'paused') {
      feedStatus.value = 'paused';
    } else if (cursor.status === 'gap') {
      feedStatus.value = 'gap';
    } else {
      feedStatus.value = ackedRunId !== null ? 'live' : 'connecting';
    }
  }

  // 发送订阅帧；连接未就绪时静默失败，重连成功后会按游标重订阅
  function sendSubscribe(): void {
    if (wantRunId === null) {
      return;
    }
    subscriptionEpoch = getRealtimeConnectionEpoch();
    subscriptionId = `run-diag-${wantRunId}-${subscriptionEpoch}`;
    sendRealtimeMessage({
      type: 'subscribe_run_events',
      subscription_id: subscriptionId,
      run_id: wantRunId,
      // 从游标之后订阅，重连时天然实现断点续传
      after_seq: cursor.cursorSeq,
    });
    ackedRunId = null;
  }

  // 发送退订帧；连接已断时无需退订（服务端随连接清理）
  function sendUnsubscribe(): void {
    if (subscriptionId !== null) {
      sendRealtimeMessage({ type: 'unsubscribe_run_events', subscription_id: subscriptionId });
    }
    subscriptionId = null;
    ackedRunId = null;
  }

  // HTTP 分页补历史：从游标处正向拉页并入游标，直到追平或无更多
  async function backfillOnce(): Promise<boolean> {
    if (wantRunId === null) {
      return false;
    }
    const page = await getRunEventsPage(wantRunId, { afterSeq: cursor.cursorSeq, limit: 200 });
    const pageCursorBefore = cursor.cursorSeq;
    ingestRunEventPage(
      cursor,
      page.events.map((event) => ({
        seq: event.seq,
        event_type: event.event_type,
        occurred_at: event.occurred_at,
        ...event.payload,
      })),
    );
    syncProjection();
    // 有新确认或服务端明确报缺口，都算本轮补读产生了可判定结果
    return cursor.cursorSeq > pageCursorBefore || page.has_more;
  }

  // 补读调度：串行执行，重入时合并为「跑完再补一轮」，避免并发乱序
  async function scheduleBackfill(): Promise<void> {
    if (backfillInFlight) {
      backfillPending = true;
      return;
    }
    backfillInFlight = true;
    try {
      for (;;) {
        backfillPending = false;
        const advanced = await backfillOnce();
        // 同一缺口连续无进展达阈值后由状态机置 paused
        recordBackfillOutcome(cursor, advanced);
        syncProjection();
        if (!backfillPending || cursor.status === 'paused' || wantRunId === null) {
          break;
        }
      }
    } catch {
      // 补读失败不打断实时流，游标保持现状，下次重连/轮询再补
    } finally {
      backfillInFlight = false;
    }
  }

  // 处理 ack 帧之后到达的数据帧：游标校验 → 并入状态机 → 必要时补页
  function handleDataFrame(payload: Record<string, unknown>): void {
    const rawEvents = Array.isArray(payload.events) ? payload.events : [];
    for (const raw of rawEvents) {
      ingestRunEvent(cursor, raw as Record<string, unknown>);
    }
    syncProjection();
    // 数据帧暗示可能有历史未追平（如唤醒丢帧），触发一次补读兜底
    void scheduleBackfill();
  }

  // 原始帧入口：按事件名分派，所有帧先做代次与 RunID 校验
  function handleRawPayload(payload: unknown): void {
    if (disposed || payload === null || typeof payload !== 'object') {
      return;
    }
    const frame = payload as Record<string, unknown>;
    const eventName = typeof frame.event === 'string' ? frame.event : '';
    if (eventName !== SUBSCRIBED_EVENT && eventName !== DATA_EVENT) {
      return;
    }

    if (eventName === SUBSCRIBED_EVENT) {
      const frameSubscription = typeof frame.subscription_id === 'string' ? frame.subscription_id : null;
      if (frameSubscription === null || frameSubscription !== subscriptionId) {
        // 非当前订阅的 ack（如重连前的旧订阅），丢弃
        return;
      }
      ackedRunId = typeof frame.run_id === 'string' ? frame.run_id : null;
      if (ackedRunId !== wantRunId) {
        // ack 的 Run 与期望不一致，视为无效 ack
        ackedRunId = null;
        return;
      }
      // ack 就绪：先补历史，再消化 ack 前缓存的实时帧（保持时序）
      syncProjection();
      void scheduleBackfill().then(() => {
        const buffered = preAckBuffer.splice(0, preAckBuffer.length);
        for (const item of buffered) {
          handleDataFrame(item);
        }
      });
      return;
    }

    // 数据帧必须已 ack 且代次一致，否则视为迟到帧丢弃
    const frameSubscription = typeof frame.subscription_id === 'string' ? frame.subscription_id : null;
    if (ackedRunId === null || frameSubscription !== subscriptionId) {
      if (preAckBuffer.length < PRE_ACK_BUFFER_LIMIT) {
        preAckBuffer.push(frame);
      }
      return;
    }
    if (typeof frame.run_id === 'string' && frame.run_id !== wantRunId) {
      return;
    }
    handleDataFrame(frame);
  }

  // 切换目标 Run：退订旧订阅并按新 Run 重订阅；游标按 Run 清空
  function switchRun(nextRunId: string | null): void {
    const previousRunId = wantRunId;
    wantRunId = nextRunId;
    if (previousRunId !== null && previousRunId !== nextRunId) {
      sendUnsubscribe();
      // 换 Run 必须换游标，否则旧 Run 的 seq 会污染新 Run 的连续性判定
      cursor.cursorSeq = 0;
      cursor.status = 'pending';
      cursor.gapFromSeq = null;
      cursor.gapStallCount = 0;
      cursor.bufferedCount = 0;
      cursor.events.length = 0;
      cursor.buffer.clear();
      preAckBuffer.length = 0;
    }
    if (nextRunId !== null) {
      sendSubscribe();
    }
    syncProjection();
  }

  // 重连后按连续游标重订阅：旧代次订阅作废，直接以新代次发订阅帧
  function resubscribeAfterReconnect(): void {
    if (wantRunId === null || disposed) {
      return;
    }
    // 旧代次的订阅 ID/ack 状态一并作废
    subscriptionId = null;
    ackedRunId = null;
    preAckBuffer.length = 0;
    feedStatus.value = 'connecting';
    sendSubscribe();
    // 重连可能错过帧，立即补一轮历史
    void scheduleBackfill();
  }

  // 人工重查：清缺口等待计数并立即触发补读
  function manualRetry(): void {
    resetGapRetry(cursor);
    syncProjection();
    void scheduleBackfill();
  }

  rawUnsubscribe = subscribeRawRealtimeMessages(handleRawPayload);

  // 监听连接代次变化：wsClient 在每次建连/重连时自增代次
  let lastEpoch = getRealtimeConnectionEpoch();
  const epochTimer = window.setInterval(() => {
    const current = getRealtimeConnectionEpoch();
    if (current !== lastEpoch) {
      lastEpoch = current;
      resubscribeAfterReconnect();
    }
  }, 300);

  // 资源释放：退订、注销原始帧监听、停掉代次轮询。供组件卸载与测试显式调用。
  function dispose(): void {
    if (disposed) {
      return;
    }
    disposed = true;
    if (epochTimer !== null) {
      window.clearInterval(epochTimer);
    }
    sendUnsubscribe();
    if (rawUnsubscribe !== null) {
      rawUnsubscribe();
      rawUnsubscribe = null;
    }
  }

  onBeforeUnmount(dispose);

  // 目标 Run 变化时切换订阅
  watch(runId, (next) => {
    switchRun(next);
  }, { immediate: true });

  return {
    events,
    feedStatus,
    gapFromSeq,
    bufferedCount,
    manualRetry,
    cursorSeq,
    dispose,
  };
}

// 详情页 Run 摘要刷新策略：运行中 5s、终态未核查 10s、回焦/核查后立即
export const RUN_SUMMARY_REFRESH_RUNNING_MS = 5000;
export const RUN_SUMMARY_REFRESH_TERMINAL_MS = 10000;

// 终态集合：终态运行不再频繁变化，可放慢刷新
const TERMINAL_STATUSES = new Set(['SUCCEEDED', 'FAILED', 'CANCELLED']);

export function getRunSummaryRefreshInterval(status: string | null): number {
  if (status !== null && TERMINAL_STATUSES.has(status)) {
    return RUN_SUMMARY_REFRESH_TERMINAL_MS;
  }
  return RUN_SUMMARY_REFRESH_RUNNING_MS;
}

/**
 * 最近运行列表：游标分页 + 待核查筛选。
 * 筛选在后端契约中无专用参数，采用前端过滤：has_more 为真时继续拉页直至
 * 凑满一屏待核查条目或数据耗尽。
 */
export function useRunDiagnosticsList() {
  const runs = ref<RunSummary[]>([]);
  const loading = ref(false);
  const loadingMore = ref(false);
  const hasMore = ref(false);
  const needsReconciliationOnly = ref(false);
  // 游标：下一页从最后一条的 id 之前开始拉
  let lastId: number | null = null;
  const PAGE_LIMIT = 50;

  // 单次拉页（含筛选下的继续拉页循环）
  async function fetchPage(beforeId: number | null, mode: 'replace' | 'append'): Promise<void> {
    if (mode === 'replace') {
      loading.value = true;
    } else {
      loadingMore.value = true;
    }
    try {
      let cursorId = beforeId;
      const collected: RunSummary[] = [];
      let more = false;
      // 待核查筛选下最多连拉 4 页（200 条），避免一次点击触发无限拉取
      let pageWalk = 0;
      for (;;) {
        const page = await getRunsPage({ beforeId: cursorId ?? undefined, limit: PAGE_LIMIT });
        collected.push(...page.runs);
        more = page.has_more;
        cursorId = page.runs.length > 0 && page.runs[page.runs.length - 1].id !== null
          ? page.runs[page.runs.length - 1].id
          : null;
        pageWalk += 1;
        if (!needsReconciliationOnly.value || !more || pageWalk >= 4) {
          break;
        }
        // 待核查筛选下若本页一个都没有，才继续拉下一页
        if (page.runs.some((run) => run.status === 'NEEDS_RECONCILIATION')) {
          break;
        }
      }
      if (mode === 'replace') {
        runs.value = collected;
      } else {
        runs.value = [...runs.value, ...collected];
      }
      hasMore.value = more;
      lastId = cursorId;
    } finally {
      loading.value = false;
      loadingMore.value = false;
    }
  }

  // 首屏加载
  async function refresh(): Promise<void> {
    lastId = null;
    await fetchPage(null, 'replace');
  }

  // 加载更多（沿用当前筛选与游标）
  async function loadMore(): Promise<void> {
    if (loadingMore.value || !hasMore.value) {
      return;
    }
    await fetchPage(lastId, 'append');
  }

  // 切换待核查筛选：重新拉首页
  async function setNeedsReconciliationOnly(value: boolean): Promise<void> {
    needsReconciliationOnly.value = value;
    await refresh();
  }

  return {
    runs,
    loading,
    loadingMore,
    hasMore,
    needsReconciliationOnly,
    refresh,
    loadMore,
    setNeedsReconciliationOnly,
  };
}

/**
 * 详情页 Run 摘要轮询：运行中每 5s、终态未核查每 10s、
 * 回焦（visibilitychange）/重连/核查后立即刷新。
 */
export function useRunSummaryPolling(runId: Ref<string | null>) {
  const run = ref<RunSummary | null>(null);
  const notFound = ref(false);
  const refreshing = ref(false);
  let timer: number | null = null;
  let lastEpoch = getRealtimeConnectionEpoch();

  // 拉取详情；404/其他错误都收敛为「不可用」状态，避免轮询持续弹全局错误
  async function refreshNow(): Promise<void> {
    if (runId.value === null) {
      run.value = null;
      notFound.value = false;
      return;
    }
    refreshing.value = true;
    try {
      run.value = await getRunDetail(runId.value);
      notFound.value = false;
    } catch {
      notFound.value = true;
    } finally {
      refreshing.value = false;
    }
  }

  // 按当前状态重设定时器（运行中快、终态慢）
  function reschedule(): void {
    if (timer !== null) {
      window.clearInterval(timer);
      timer = null;
    }
    if (runId.value === null || notFound.value) {
      return;
    }
    const interval = getRunSummaryRefreshInterval(run.value?.status ?? null);
    timer = window.setInterval(() => {
      void refreshNow();
    }, interval);
  }

  // 监听代次变化：WS 重连后立即补一次详情
  const epochTimer = window.setInterval(() => {
    const current = getRealtimeConnectionEpoch();
    if (current !== lastEpoch) {
      lastEpoch = current;
      void refreshNow();
    }
  }, 300);

  // 回焦立即刷新（页面从后台切回时数据可能已过期）
  function handleVisibility(): void {
    if (document.visibilityState === 'visible') {
      void refreshNow();
    }
  }
  document.addEventListener('visibilitychange', handleVisibility);

  onBeforeUnmount(() => {
    if (timer !== null) {
      window.clearInterval(timer);
    }
    window.clearInterval(epochTimer);
    document.removeEventListener('visibilitychange', handleVisibility);
  });

  // Run 切换时重置详情并重启轮询
  watch(runId, (next) => {
    run.value = null;
    notFound.value = false;
    void refreshNow().then(() => reschedule());
    void next;
  }, { immediate: true });

  return {
    run,
    notFound,
    refreshing,
    refreshNow,
  };
}
