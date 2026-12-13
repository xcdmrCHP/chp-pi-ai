<script setup lang="ts">
/**
 * 任务审查区块：查看变更 diff、审批（通过/打回）、触发单任务集成。
 *
 * 审批只对 REVIEWING 任务开放（后端同样限制），按钮在后端返回「不在待审查状态」时
 * 显示原因而不是假装成功。集成默认关闭，后端拒绝时如实提示。
 */
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import {
  createIntegrationBatch,
  getTaskDiff,
  reviewTask,
  type TaskDiff,
} from '../../api/reviewIntegration';

const props = defineProps<{
  /** 任务 id；null 表示未选中。 */
  taskId: number | null;
  /** 任务状态；只有 REVIEWING 可审批。 */
  status: string | null;
  /** 任务绑定的项目 id；为空时不能集成。 */
  projectId: number | null;
}>();

const emit = defineEmits<{
  /** 状态或集成结果变化后通知父组件刷新详情。 */
  changed: [];
}>();

const { t } = useI18n();

const diff = ref<TaskDiff | null>(null);
const loading = ref(false);
const busy = ref(false);
const feedback = ref('');
const note = ref('');

// 只有待审查任务能审批：其它状态后端会拒绝，这里提前禁用避免误点。
const canReview = computed(() => props.status === 'REVIEWING');
// 集成要求绑定项目；任务是否已 DONE 由后端校验，前端只做提示性判断。
const canIntegrate = computed(() => props.projectId !== null && props.status === 'DONE');

// 加载 diff；未绑定仓库/无 worktree 时后端返回 400，这里展示可读原因。
async function loadDiff(): Promise<void> {
  if (props.taskId === null) {
    diff.value = null;
    return;
  }
  loading.value = true;
  feedback.value = '';
  try {
    diff.value = await getTaskDiff(props.taskId);
  } catch (error) {
    diff.value = null;
    feedback.value = error instanceof Error && error.message ? error.message : t('review.diffFailed');
    console.error(error);
  } finally {
    loading.value = false;
  }
}

// 提交审批结论
async function submitReview(approve: boolean): Promise<void> {
  if (props.taskId === null) {
    return;
  }
  busy.value = true;
  feedback.value = '';
  try {
    const result = await reviewTask(props.taskId, { approve, note: note.value.trim() });
    if (!result.success) {
      feedback.value = result.message ?? result.error_code ?? t('review.failed');
      return;
    }
    feedback.value = approve ? t('review.approved') : t('review.rejected');
    emit('changed');
  } catch (error) {
    feedback.value = error instanceof Error && error.message ? error.message : t('review.failed');
    console.error(error);
  } finally {
    busy.value = false;
  }
}

// 单任务集成
async function integrate(): Promise<void> {
  if (props.taskId === null || props.projectId === null) {
    return;
  }
  busy.value = true;
  feedback.value = '';
  try {
    const result = await createIntegrationBatch({
      projectId: props.projectId,
      taskIds: [props.taskId],
      note: note.value.trim(),
    });
    const status = result.batch?.status ?? '';
    feedback.value = t('review.integrationDone', { status });
    emit('changed');
  } catch (error) {
    feedback.value = error instanceof Error && error.message ? error.message : t('review.integrationFailed');
    console.error(error);
  } finally {
    busy.value = false;
  }
}

// 切换任务时重置并加载 diff（diff 是手动触发的重操作，这里只在任务变化时清空）
watch(
  () => props.taskId,
  () => {
    diff.value = null;
    feedback.value = '';
    note.value = '';
  },
  { immediate: true },
);
</script>

<template>
  <section class="task-review">
    <h5>{{ t('review.title') }}</h5>
    <p class="task-review__hint">{{ t('review.hint') }}</p>

    <div class="task-review__actions">
      <button type="button" class="ghost-button" :disabled="loading || taskId === null" @click="loadDiff">
        {{ t('review.loadDiff') }}
      </button>
    </div>

    <div v-if="loading" class="task-review__muted">{{ t('common.loading') }}</div>
    <template v-else-if="diff">
      <p class="task-review__muted">{{ diff.base }}...{{ diff.branch }}</p>
      <pre class="task-review__stat">{{ diff.stat }}</pre>
      <pre class="task-review__diff">{{ diff.diff }}</pre>
      <p v-if="diff.truncated" class="task-review__muted">{{ t('review.truncated') }}</p>
    </template>

    <label class="task-review__field">
      {{ t('review.note') }}
      <textarea v-model="note" rows="2" :placeholder="t('review.notePlaceholder')" />
    </label>

    <div class="task-review__buttons">
      <button
        type="button"
        class="primary-button"
        :disabled="busy || !canReview"
        :title="canReview ? '' : t('review.onlyReviewing')"
        @click="submitReview(true)"
      >
        {{ t('review.approve') }}
      </button>
      <button
        type="button"
        class="ghost-button"
        :disabled="busy || !canReview"
        :title="canReview ? '' : t('review.onlyReviewing')"
        @click="submitReview(false)"
      >
        {{ t('review.reject') }}
      </button>
      <button
        type="button"
        class="ghost-button"
        :disabled="busy || !canIntegrate"
        :title="canIntegrate ? '' : t('review.integrationNeedsDone')"
        @click="integrate()"
      >
        {{ t('review.integrate') }}
      </button>
    </div>

    <p v-if="feedback" class="task-review__feedback">{{ feedback }}</p>
  </section>
</template>

<style scoped>
.task-review {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 12px;
  border-top: 1px solid var(--border-color, #d0d4dc);
}

.task-review h5 {
  margin: 0;
  font-size: 13px;
}

.task-review__hint,
.task-review__muted {
  margin: 0;
  color: var(--text-muted, #6b7280);
  font-size: 12px;
}

.task-review__actions,
.task-review__buttons {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

.task-review__field {
  display: flex;
  flex-direction: column;
  gap: 3px;
  font-size: 12px;
}

.task-review__field textarea {
  font: inherit;
  padding: 6px;
  border: 1px solid var(--border-color, #d0d4dc);
  border-radius: 4px;
  resize: vertical;
}

.task-review__stat,
.task-review__diff {
  margin: 0;
  max-height: 240px;
  overflow: auto;
  padding: 8px;
  background: rgba(120, 120, 120, 0.08);
  border-radius: 4px;
  font-size: 12px;
  white-space: pre-wrap;
}

.task-review__feedback {
  margin: 0;
  font-size: 12px;
}
</style>