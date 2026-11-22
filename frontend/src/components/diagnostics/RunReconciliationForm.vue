<script setup lang="ts">
// 人工核查表单：仅 NEEDS_RECONCILIATION 且未核查的运行可提交；两个结论语义严格分开
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import FormField from '../ui/FormField.vue';
import RunStatusTag from './RunStatusTag.vue';
import type { RunSummary, RunReconciliationResolution } from '../../api/runDiagnostics';

const props = defineProps<{
  run: RunSummary;
  submitting: boolean;
}>();

const emit = defineEmits<{
  submit: [payload: { resolution: RunReconciliationResolution; note: string }];
}>();

const { t } = useI18n();

// 核查备注：证据必填，去空白后非空才允许提交
const note = ref('');
// 当前选中的结论（两个按钮语义分开，选中后统一提交）
const resolution = ref<RunReconciliationResolution | null>(null);
// 冲突提示（409）：不自动重发，要求刷新后重新确认
const conflict = ref(false);

// 可操作性门槛：待核查状态且尚未核查过
const actionable = computed(() => props.run.status === 'NEEDS_RECONCILIATION' && props.run.reconciled_at === null);

// 备注 trim 后非空才有效
const noteValid = computed(() => note.value.trim().length > 0);
// 提交可用性：结论已选 + 备注有效 + 不在提交中
const canSubmit = computed(() => resolution.value !== null && noteValid.value && !props.submitting);

// 选择结论（两个按钮互斥，选择不直接提交）
function chooseResolution(value: RunReconciliationResolution): void {
  resolution.value = value;
}

async function handleSubmit(): Promise<void> {
  if (!canSubmit.value || resolution.value === null) {
    return;
  }
  emit('submit', { resolution: resolution.value, note: note.value.trim() });
}

// 父组件在冲突后调用，展示刷新提示
function markConflict(): void {
  conflict.value = true;
}

defineExpose({ markConflict });
</script>

<template>
  <section class="recon-form">
    <header class="recon-form__header">
      <h3 class="recon-form__title">{{ t('diagnostics.reconciliation.title') }}</h3>
      <RunStatusTag :status="run.status" />
    </header>

    <p class="recon-form__notice" role="note">
      {{ t('diagnostics.timelineNotProof') }}
    </p>

    <p v-if="!actionable" class="recon-form__done">
      {{ run.reconciled_at !== null
        ? t('diagnostics.reconciliation.alreadyResolved', { time: run.reconciled_at })
        : t('diagnostics.reconciliation.notActionable') }}
    </p>
    <p v-if="run.reconciliation_note" class="recon-form__note">
      {{ t('diagnostics.reconciliation.priorNote') }}: {{ run.reconciliation_note }}
    </p>

    <template v-if="actionable">
      <div class="recon-form__options">
        <button
          type="button"
          class="recon-form__option"
          :class="{ 'recon-form__option--active': resolution === 'NO_EFFECT_RETRY' }"
          @click="chooseResolution('NO_EFFECT_RETRY')"
        >
          <strong>{{ t('diagnostics.reconciliation.noEffectTitle') }}</strong>
          <span>{{ t('diagnostics.reconciliation.noEffectDesc') }}</span>
        </button>
        <button
          type="button"
          class="recon-form__option"
          :class="{ 'recon-form__option--active': resolution === 'EFFECT_CONFIRMED_DONE' }"
          @click="chooseResolution('EFFECT_CONFIRMED_DONE')"
        >
          <strong>{{ t('diagnostics.reconciliation.effectTitle') }}</strong>
          <span>{{ t('diagnostics.reconciliation.effectDesc') }}</span>
        </button>
      </div>

      <FormField :label="t('diagnostics.reconciliation.noteLabel')" :hint="t('diagnostics.reconciliation.noteHint')">
        <textarea
          v-model="note"
          class="gu-textarea recon-form__note-input"
          rows="3"
          :placeholder="t('diagnostics.reconciliation.notePlaceholder')"
        ></textarea>
      </FormField>

      <p v-if="conflict" class="recon-form__conflict" role="alert">
        {{ t('diagnostics.reconciliation.conflict') }}
      </p>

      <div class="recon-form__actions">
        <button
          type="button"
          class="primary-button"
          :disabled="!canSubmit"
          @click="handleSubmit"
        >
          {{ submitting ? t('diagnostics.reconciliation.submitting') : t('diagnostics.reconciliation.submit') }}
        </button>
      </div>
    </template>
  </section>
</template>

<style scoped>
.recon-form {
  display: grid;
  gap: 12px;
  padding: 16px;
  border: 1px solid var(--panel-border);
  border-radius: 12px;
}

.recon-form__header {
  display: flex;
  align-items: center;
  gap: 10px;
}

.recon-form__title {
  margin: 0;
  font-size: 0.95rem;
}

.recon-form__notice {
  margin: 0;
  padding: 8px 12px;
  border-radius: 8px;
  background: rgba(255, 170, 0, 0.08);
  font-size: 0.78rem;
}

.recon-form__done,
.recon-form__note {
  margin: 0;
  color: var(--muted);
  font-size: 0.8rem;
}

.recon-form__options {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}

.recon-form__option {
  display: grid;
  gap: 4px;
  padding: 12px;
  text-align: left;
  border: 1px solid var(--panel-border);
  border-radius: 10px;
  background: var(--panel-bg);
  cursor: pointer;
  font-size: 0.78rem;
}

.recon-form__option--active {
  border-color: var(--accent-color, #4c6ef5);
}

.recon-form__option span {
  color: var(--muted);
}

.recon-form__note-input {
  width: 100%;
}

.recon-form__conflict {
  margin: 0;
  padding: 8px 12px;
  border-radius: 8px;
  background: rgba(220, 60, 60, 0.1);
  font-size: 0.8rem;
}

.recon-form__actions {
  display: flex;
  justify-content: flex-end;
}

@media (max-width: 640px) {
  .recon-form__options {
    grid-template-columns: 1fr;
  }
}
</style>
