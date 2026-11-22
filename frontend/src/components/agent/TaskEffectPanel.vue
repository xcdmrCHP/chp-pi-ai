<script setup lang="ts">
/**
 * 任务效果账本面板：展示某任务每条状态流转的跨运行身份，并处置 UNKNOWN。
 *
 * 单独成组件而不是塞进任务详情弹窗：弹窗已承担详情、时间线与轮询，
 * 效果核查是低频但高风险的操作，需要自己的加载/错误/提交状态。
 */
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import {
  getTaskEffects,
  resolveTaskEffect,
  type EffectResolution,
  type TaskEffect,
} from '../../api/taskEffects';
import { formatBackendDateTime } from '../../utils';

const props = defineProps<{
  /** 当前任务 id；null 表示未选中任何任务。 */
  taskId: number | null;
}>();

const { t } = useI18n();

const effects = ref<TaskEffect[]>([]);
const loading = ref(false);
const error = ref('');
const note = ref('');
const submitting = ref(false);
const feedback = ref('');

// 存在 UNKNOWN 时页面顶部给出明确警告：此时该任务的自动状态变更已被暂停
const hasUnknown = computed(() => effects.value.some((item) => item.effect_status === 'UNKNOWN'));

// 状态文案走 i18n，未知状态回退成原始值而不是空白
function statusLabel(status: string): string {
  const key = `agent.taskEffects.status.${status}`;
  const label = t(key);
  return label === key ? status : label;
}

// 流转展示：原状态 → 目标状态，缺失一侧用占位符，避免看起来像空记录
function transitionLabel(effect: TaskEffect): string {
  const from = effect.from_status ?? t('common.unknown');
  const to = effect.to_status ?? t('common.unknown');
  return `${from} → ${to}`;
}

// 加载效果列表；失败只提示，不清空已有数据（刷新失败不该让面板空白）
async function load(): Promise<void> {
  if (props.taskId === null) {
    effects.value = [];
    return;
  }
  loading.value = true;
  error.value = '';
  try {
    effects.value = await getTaskEffects(props.taskId);
  } catch (err) {
    error.value = t('agent.taskEffects.loadFailed');
    console.error(err);
  } finally {
    loading.value = false;
  }
}

// 提交核查结论：依据去空白后必填；成功后立刻重载，让状态与审计一致
async function resolve(effect: TaskEffect, resolution: EffectResolution): Promise<void> {
  const trimmed = note.value.trim();
  if (!trimmed) {
    feedback.value = t('agent.taskEffects.noteRequired');
    return;
  }
  submitting.value = true;
  feedback.value = '';
  try {
    await resolveTaskEffect(effect.id, { resolution, note: trimmed });
    feedback.value = t('agent.taskEffects.resolved');
    note.value = '';
    await load();
  } catch (err) {
    feedback.value = t('agent.taskEffects.resolveFailed');
    console.error(err);
  } finally {
    submitting.value = false;
  }
}

// 切换任务时重载；immediate 让首次打开弹窗就能看到记录
watch(
  () => props.taskId,
  () => {
    note.value = '';
    feedback.value = '';
    void load();
  },
  { immediate: true },
);
</script>

<template>
  <section class="task-effects">
    <header class="task-effects__head">
      <h5>{{ t('agent.taskEffects.title') }}</h5>
      <button type="button" class="ghost-button" :disabled="loading" @click="load()">
        {{ t('agent.taskEffects.refresh') }}
      </button>
    </header>

    <p class="task-effects__hint">{{ t('agent.taskEffects.hint') }}</p>
    <!-- UNKNOWN 会暂停该任务的自动状态变更，必须在面板里显式说明 -->
    <p v-if="hasUnknown" class="task-effects__warning" role="alert">
      {{ t('agent.taskEffects.unknownWarning') }}
    </p>

    <div v-if="loading" class="task-effects__hint">{{ t('common.loading') }}</div>
    <div v-else-if="error" class="task-effects__error">{{ error }}</div>
    <div v-else-if="effects.length === 0" class="task-effects__hint">
      {{ t('agent.taskEffects.empty') }}
    </div>

    <ul v-else class="task-effects__list">
      <li v-for="effect in effects" :key="effect.id" class="task-effects__item" :data-status="effect.effect_status">
        <div class="task-effects__row">
          <span class="task-effects__badge" :data-status="effect.effect_status">
            {{ statusLabel(effect.effect_status) }}
          </span>
          <span class="task-effects__transition">{{ transitionLabel(effect) }}</span>
          <span v-if="effect.status_version !== null" class="task-effects__meta">
            {{ t('agent.taskEffects.columns.version') }} #{{ effect.status_version }}
          </span>
          <span v-if="effect.run_id" class="task-effects__meta">{{ effect.run_id }}</span>
        </div>

        <p v-if="effect.reconciled_at" class="task-effects__meta">
          {{ t('agent.taskEffects.columns.reconciled') }}:
          {{ effect.reconciled_by || t('common.unknown') }}
          · {{ formatBackendDateTime(effect.reconciled_at) }}
          <template v-if="effect.reconciliation_note">· {{ effect.reconciliation_note }}</template>
        </p>

        <!-- 只有 UNKNOWN 出现处置区：其它状态不提供改写入，避免误把正常运行当成待核查 -->
        <div v-if="effect.effect_status === 'UNKNOWN'" class="task-effects__actions">
          <label class="task-effects__label" :for="`effect-note-${effect.id}`">
            {{ t('agent.taskEffects.noteLabel') }}
          </label>
          <textarea
            :id="`effect-note-${effect.id}`"
            v-model="note"
            class="task-effects__note"
            :placeholder="t('agent.taskEffects.notePlaceholder')"
            rows="2"
          />
          <div class="task-effects__buttons">
            <button
              type="button"
              class="primary-button"
              :disabled="submitting"
              @click="resolve(effect, 'EFFECT_CONFIRMED')"
            >
              {{ t('agent.taskEffects.resolveConfirmed') }}
            </button>
            <button
              type="button"
              class="ghost-button"
              :disabled="submitting"
              @click="resolve(effect, 'NO_EFFECT_RETRY')"
            >
              {{ t('agent.taskEffects.resolveRetry') }}
            </button>
          </div>
        </div>
      </li>
    </ul>

    <p v-if="feedback" class="task-effects__feedback">{{ feedback }}</p>
  </section>
</template>

<style scoped>
.task-effects {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px;
  border-top: 1px solid var(--border-color, #d0d4dc);
}

.task-effects__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.task-effects__head h5 {
  margin: 0;
  font-size: 13px;
}

.task-effects__hint,
.task-effects__meta {
  color: var(--text-muted, #6b7280);
  font-size: 12px;
  margin: 0;
}

.task-effects__warning {
  margin: 0;
  padding: 6px 8px;
  border-radius: 6px;
  background: rgba(220, 120, 40, 0.12);
  color: var(--text-color, #1f2430);
  font-size: 12px;
}

.task-effects__error,
.task-effects__feedback {
  margin: 0;
  font-size: 12px;
  color: var(--danger-color, #c0392b);
}

.task-effects__list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.task-effects__item {
  border: 1px solid var(--border-color, #d0d4dc);
  border-radius: 6px;
  padding: 8px;
}

.task-effects__row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.task-effects__badge {
  padding: 1px 6px;
  border-radius: 10px;
  font-size: 11px;
  background: rgba(120, 120, 120, 0.15);
}

.task-effects__badge[data-status='UNKNOWN'] {
  background: rgba(220, 120, 40, 0.2);
}

.task-effects__badge[data-status='SUCCEEDED'] {
  background: rgba(60, 160, 90, 0.2);
}

.task-effects__badge[data-status='FAILED'] {
  background: rgba(200, 60, 60, 0.2);
}

.task-effects__transition {
  font-size: 12px;
  font-weight: 600;
}

.task-effects__actions {
  margin-top: 8px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.task-effects__label {
  font-size: 12px;
}

.task-effects__note {
  width: 100%;
  resize: vertical;
  font: inherit;
  padding: 6px;
  border: 1px solid var(--border-color, #d0d4dc);
  border-radius: 4px;
}

.task-effects__buttons {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}
</style>
