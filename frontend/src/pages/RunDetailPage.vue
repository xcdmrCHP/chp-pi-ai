<script setup lang="ts">
/**
 * 运行诊断详情页：Run 摘要 + 事件时间线 + 人工核查。
 * 摘要按状态自适应轮询（运行中 5s / 终态未核查 10s / 回焦与核查后立即）；
 * 事件流走 WS 订阅 + HTTP 分页补历史的连续游标状态机。
 */
import { computed, onMounted, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { useRoute, useRouter } from 'vue-router';
import {
  useRunEventFeed,
  useRunSummaryPolling,
} from '../composables/useRunDiagnostics';
import {
  submitRunReconciliation,
  RunReconciliationConflictError,
  type RunReconciliationResolution,
} from '../api/runDiagnostics';
import RunStatusTag from '../components/diagnostics/RunStatusTag.vue';
import RunEventTimeline from '../components/diagnostics/RunEventTimeline.vue';
import RunReconciliationForm from '../components/diagnostics/RunReconciliationForm.vue';

const route = useRoute();
const router = useRouter();
const { t } = useI18n();

// 从路由取 runId；空串视为未选择，页面展示「不存在」。运行标识是业务字符串，不做数字转换。
const runId = computed<string | null>(() => {
  const raw = route.params.runId;
  return typeof raw === 'string' && raw.trim() !== '' ? raw.trim() : null;
});

const summary = useRunSummaryPolling(runId);
const feed = useRunEventFeed(runId);

// 核查提交状态与冲突提示（冲突提示挂在表单组件上）
const submitting = ref(false);
const reconFormRef = ref<InstanceType<typeof RunReconciliationForm> | null>(null);

// 字段展示：空值统一显示「归属不可解析」
function fieldOrUnresolvable(value: string | number | null): string {
  return value === null ? t('diagnostics.unresolvableParent') : String(value);
}

// 时间展示：可确认时间或「未知时间」
function timeLabel(value: string | null): string {
  if (value === null) {
    return t('diagnostics.unknownTime');
  }
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? t('diagnostics.unknownTime') : parsed.toLocaleString();
}

// 核查结论文案：已核查时展示语义化结论而非原始枚举
const resolutionLabel = computed(() => {
  const value = summary.run.value?.reconciliation_resolution ?? null;
  if (value === 'NO_EFFECT_RETRY') {
    return t('diagnostics.reconciliation.noEffectTitle');
  }
  if (value === 'EFFECT_CONFIRMED_DONE') {
    return t('diagnostics.reconciliation.effectTitle');
  }
  return t('common.notSet');
});

// 提交核查：冲突时提示刷新，不自动重发；成功后立即刷新详情
async function handleReconciliationSubmit(payload: { resolution: RunReconciliationResolution; note: string }): Promise<void> {
  const run = summary.run.value;
  // 必须以账本 run_id（业务字符串）作为期望快照；缺失时宁可不提交，也不用 id 假冒。
  const expectedRunId = run?.run_id ?? null;
  if (run === null || expectedRunId === null || run.job_id === null || run.job_attempt_no === null) {
    return;
  }
  submitting.value = true;
  try {
    await submitRunReconciliation({
      jobId: run.job_id,
      resolution: payload.resolution,
      note: payload.note,
      expectedRunId,
      expectedJobAttemptNo: run.job_attempt_no,
    });
    await summary.refreshNow();
  } catch (error) {
    if (error instanceof RunReconciliationConflictError) {
      reconFormRef.value?.markConflict();
    } else {
      console.error(error);
    }
  } finally {
    submitting.value = false;
  }
}

// 返回列表页
function backToList(): void {
  router.push({ name: 'run-diagnostics' }).catch(console.error);
}

onMounted(() => {
  void summary.refreshNow();
});
</script>

<template>
  <div class="run-detail-page scrollbar-thin">
    <header class="run-detail-page__header">
      <button type="button" class="ghost-button" @click="backToList">
        {{ t('common.back') }}
      </button>
      <h1 class="run-detail-page__title">
        {{ runId !== null ? t('diagnostics.detailTitle', { id: runId }) : t('diagnostics.detailNotFoundTitle') }}
      </h1>
    </header>

    <p v-if="runId === null || summary.notFound.value" class="run-detail-page__missing" role="alert">
      {{ t('diagnostics.runNotFound') }}
    </p>

    <template v-else-if="summary.run.value !== null">
      <p class="run-detail-page__warning" role="note">
        {{ t('diagnostics.timelineNotProof') }}
      </p>

      <section class="run-detail-page__summary">
        <h2 class="run-detail-page__section-title">{{ t('diagnostics.summaryTitle') }}</h2>
        <dl class="run-detail-page__fields">
          <div class="run-detail-page__field">
            <dt>{{ t('diagnostics.columnStatus') }}</dt>
            <dd><RunStatusTag :status="summary.run.value.status" /></dd>
          </div>
          <div class="run-detail-page__field">
            <dt>{{ t('diagnostics.columnRunId') }}</dt>
            <dd>{{ fieldOrUnresolvable(summary.run.value.run_id) }}</dd>
          </div>
          <div class="run-detail-page__field">
            <dt>{{ t('diagnostics.columnJob') }}</dt>
            <dd>
              {{ fieldOrUnresolvable(summary.run.value.job_id) }}
              <span v-if="summary.run.value.job_attempt_no !== null">(#{{ summary.run.value.job_attempt_no }})</span>
            </dd>
          </div>
          <div class="run-detail-page__field">
            <dt>{{ t('diagnostics.columnAgent') }}</dt>
            <dd>{{ fieldOrUnresolvable(summary.run.value.agent_id) }}</dd>
          </div>
          <div class="run-detail-page__field">
            <dt>{{ t('diagnostics.fieldTeam') }}</dt>
            <dd>{{ fieldOrUnresolvable(summary.run.value.team_id) }}</dd>
          </div>
          <div class="run-detail-page__field">
            <dt>{{ t('diagnostics.fieldRoomUuid') }}</dt>
            <dd>{{ fieldOrUnresolvable(summary.run.value.room_uuid) }}</dd>
          </div>
          <div class="run-detail-page__field">
            <dt>{{ t('diagnostics.fieldRoomKey') }}</dt>
            <dd>{{ fieldOrUnresolvable(summary.run.value.room_key_snapshot) }}</dd>
          </div>
          <div class="run-detail-page__field">
            <dt>{{ t('diagnostics.columnStartedAt') }}</dt>
            <dd>{{ timeLabel(summary.run.value.started_at) }}</dd>
          </div>
          <div class="run-detail-page__field">
            <dt>{{ t('diagnostics.fieldFinishedAt') }}</dt>
            <dd>{{ timeLabel(summary.run.value.finished_at) }}</dd>
          </div>
          <div class="run-detail-page__field">
            <dt>{{ t('diagnostics.columnErrorCategory') }}</dt>
            <dd>{{ summary.run.value.error_category ?? t('common.none') }}</dd>
          </div>
          <div class="run-detail-page__field">
            <dt>{{ t('diagnostics.fieldReconciledAt') }}</dt>
            <dd>{{ timeLabel(summary.run.value.reconciled_at) }}</dd>
          </div>
          <div class="run-detail-page__field">
            <dt>{{ t('diagnostics.fieldResolution') }}</dt>
            <dd>{{ resolutionLabel }}</dd>
          </div>
        </dl>
      </section>

      <section class="run-detail-page__events">
        <h2 class="run-detail-page__section-title">{{ t('diagnostics.eventsTitle') }}</h2>
        <RunEventTimeline
          :events="feed.events.value"
          :feed-status="feed.feedStatus.value"
          :gap-from-seq="feed.gapFromSeq.value"
          :buffered-count="feed.bufferedCount.value"
          @manual-retry="feed.manualRetry()"
        />
      </section>

      <RunReconciliationForm
        v-if="summary.run.value !== null"
        ref="reconFormRef"
        :run="summary.run.value"
        :submitting="submitting"
        @submit="handleReconciliationSubmit"
      />
    </template>
  </div>
</template>

<style scoped>
.run-detail-page {
  height: 100%;
  overflow-y: auto;
  padding: 24px;
  display: grid;
  gap: 16px;
  align-content: start;
}

.run-detail-page__header {
  display: flex;
  align-items: center;
  gap: 12px;
}

.run-detail-page__title {
  margin: 0;
  font-size: 1.1rem;
}

.run-detail-page__warning {
  margin: 0;
  padding: 10px 12px;
  border: 1px solid var(--panel-border);
  border-radius: 10px;
  background: rgba(255, 170, 0, 0.08);
  font-size: 0.8rem;
}

.run-detail-page__missing {
  margin: 0;
  color: var(--muted);
  font-size: 0.86rem;
}

.run-detail-page__summary,
.run-detail-page__events {
  display: grid;
  gap: 10px;
  padding: 16px;
  border: 1px solid var(--panel-border);
  border-radius: 12px;
}

.run-detail-page__section-title {
  margin: 0;
  font-size: 0.92rem;
}

.run-detail-page__fields {
  margin: 0;
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
  gap: 10px 20px;
}

.run-detail-page__field dt {
  color: var(--muted);
  font-size: 0.72rem;
}

.run-detail-page__field dd {
  margin: 2px 0 0;
  font-size: 0.8rem;
  word-break: break-all;
}
</style>
