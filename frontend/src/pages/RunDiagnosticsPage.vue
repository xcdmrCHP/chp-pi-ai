<script setup lang="ts">
// 运行诊断列表页：最近运行、待核查筛选、加载更多
import { onMounted } from 'vue';
import { useI18n } from 'vue-i18n';
import { useRouter } from 'vue-router';
import { useRunDiagnosticsList } from '../composables/useRunDiagnostics';
import RunStatusTag from '../components/diagnostics/RunStatusTag.vue';
import LabeledSwitch from '../components/ui/LabeledSwitch.vue';

const { t } = useI18n();
const router = useRouter();
const list = useRunDiagnosticsList();

// 时间展示：可确认时间或「未知时间」
function timeLabel(value: string | null): string {
  if (value === null) {
    return t('diagnostics.unknownTime');
  }
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? t('diagnostics.unknownTime') : parsed.toLocaleString();
}

// 进入详情页；run_id 为空（归属不可解析）时不可点入
function openDetail(runId: string | null): void {
  if (runId === null) {
    return;
  }
  router.push({ name: 'run-diagnostics-detail', params: { runId } }).catch(console.error);
}

onMounted(() => {
  void list.refresh();
});
</script>

<template>
  <div class="run-diagnostics-page scrollbar-thin">
    <header class="run-diagnostics-page__header">
      <h1 class="run-diagnostics-page__title">{{ t('diagnostics.listTitle') }}</h1>
      <button
        type="button"
        class="ghost-button"
        :disabled="list.loading.value"
        @click="list.refresh()"
      >
        {{ t('common.refresh') }}
      </button>
    </header>

    <p class="run-diagnostics-page__warning" role="note">
      {{ t('diagnostics.timelineNotProof') }}
    </p>

    <div class="run-diagnostics-page__filters">
      <LabeledSwitch
        :checked="list.needsReconciliationOnly.value"
        :label="t('diagnostics.needsReconciliationOnly')"
        @toggle="list.setNeedsReconciliationOnly($event)"
      />
    </div>

    <div v-if="list.loading.value && list.runs.value.length === 0" class="run-diagnostics-page__loading">
      {{ t('common.loading') }}
    </div>

    <table v-else-if="list.runs.value.length > 0" class="run-diagnostics-page__table">
      <thead>
        <tr>
          <th>{{ t('diagnostics.columnRunId') }}</th>
          <th>{{ t('diagnostics.columnJob') }}</th>
          <th>{{ t('diagnostics.columnAgent') }}</th>
          <th>{{ t('diagnostics.columnStatus') }}</th>
          <th>{{ t('diagnostics.columnStartedAt') }}</th>
          <th>{{ t('diagnostics.columnErrorCategory') }}</th>
        </tr>
      </thead>
      <tbody>
        <tr
          v-for="(run, idx) in list.runs.value"
          :key="run.run_id ?? run.id ?? idx"
          class="run-diagnostics-page__row"
          :class="{ 'run-diagnostics-page__row--unresolvable': run.run_id === null }"
          @click="openDetail(run.run_id)"
        >
          <td>
            <template v-if="run.run_id !== null">
              {{ run.run_id }}
            </template>
            <template v-else>
              <span class="run-diagnostics-page__unresolvable">{{ t('diagnostics.unresolvableParent') }}</span>
            </template>
          </td>
          <td>
            <template v-if="run.job_id !== null">
              {{ run.job_id }} (#{{ run.job_attempt_no ?? t('common.unknown') }})
            </template>
            <template v-else>
              {{ t('diagnostics.unresolvableParent') }}
            </template>
          </td>
          <td>
            {{ run.agent_id ?? t('diagnostics.unresolvableParent') }}
          </td>
          <td>
            <RunStatusTag :status="run.status" />
          </td>
          <td>{{ timeLabel(run.started_at) }}</td>
          <td>{{ run.error_category ?? t('common.none') }}</td>
        </tr>
      </tbody>
    </table>
    <p v-else class="run-diagnostics-page__empty">{{ t('diagnostics.noRuns') }}</p>

    <div v-if="list.hasMore.value" class="run-diagnostics-page__more">
      <button
        type="button"
        class="ghost-button"
        :disabled="list.loadingMore.value"
        @click="list.loadMore()"
      >
        {{ list.loadingMore.value ? t('common.loading') : t('diagnostics.loadMore') }}
      </button>
    </div>
  </div>
</template>

<style scoped>
.run-diagnostics-page {
  height: 100%;
  overflow-y: auto;
  padding: 24px;
  display: grid;
  gap: 16px;
  align-content: start;
}

.run-diagnostics-page__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.run-diagnostics-page__title {
  margin: 0;
  font-size: 1.1rem;
}

.run-diagnostics-page__warning {
  margin: 0;
  padding: 10px 12px;
  border: 1px solid var(--panel-border);
  border-radius: 10px;
  background: rgba(255, 170, 0, 0.08);
  font-size: 0.8rem;
}

.run-diagnostics-page__filters {
  display: flex;
  align-items: center;
  gap: 16px;
}

.run-diagnostics-page__table {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.8rem;
}

.run-diagnostics-page__table th {
  text-align: left;
  padding: 8px 10px;
  color: var(--muted);
  border-bottom: 1px solid var(--panel-border);
}

.run-diagnostics-page__table td {
  padding: 8px 10px;
  border-bottom: 1px solid var(--panel-border);
}

.run-diagnostics-page__row {
  cursor: pointer;
}

.run-diagnostics-page__row--unresolvable {
  cursor: default;
}

.run-diagnostics-page__unresolvable {
  color: var(--muted);
  font-style: italic;
}

.run-diagnostics-page__loading,
.run-diagnostics-page__empty {
  color: var(--muted);
  font-size: 0.82rem;
}

.run-diagnostics-page__more {
  display: flex;
  justify-content: center;
}
</style>
