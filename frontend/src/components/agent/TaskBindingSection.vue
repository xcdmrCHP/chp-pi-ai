<script setup lang="ts">
/**
 * 任务的项目与仓库绑定区块（批次 3-A 的 Web 入口）。
 *
 * 绑定只改元数据，不改任务状态；绑定仓库后任务执行时会用独立 worktree。
 * 组件单独拆出：任务详情弹窗已承担详情与时间线，绑定是低频操作，独立状态更好维护。
 */
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import {
  bindTask,
  getProjects,
  listRepositories,
  type Project,
  type Repository,
} from '../../api/projects';

const props = defineProps<{
  /** 任务 id；null 表示未选中。 */
  taskId: number | null;
  /** 当前绑定的项目；来自任务详情。 */
  projectId: number | null;
  /** 当前绑定的仓库；来自任务详情。 */
  repositoryId: number | null;
}>();

const emit = defineEmits<{
  /** 绑定变更后通知父组件刷新任务详情，保证展示与实际一致。 */
  changed: [];
}>();

const { t } = useI18n();

const projects = ref<Project[]>([]);
const repositories = ref<Repository[]>([]);
// 表单选中值用字符串保存，便于直接绑定到 <select>；空串表示未绑定
const selectedProject = ref<string>('');
const selectedRepository = ref<string>('');
const busy = ref(false);
const feedback = ref('');

// 有项目才允许选仓库；未选项目时仓库下拉禁用
const canPickRepository = computed(() => selectedProject.value !== '');

// 按项目加载仓库；切换项目时清空仓库选择，避免残留上一个项目的仓库 id
async function loadRepositories(projectId: string): Promise<void> {
  if (!projectId) {
    repositories.value = [];
    selectedRepository.value = '';
    return;
  }
  repositories.value = await listRepositories(Number(projectId));
}

// 用 props 回填表单
async function syncFromProps(): Promise<void> {
  selectedProject.value = props.projectId === null ? '' : String(props.projectId);
  selectedRepository.value = props.repositoryId === null ? '' : String(props.repositoryId);
  await loadRepositories(selectedProject.value);
}

// 项目下拉变化时重新加载仓库并清空仓库选择
async function onProjectChange(): Promise<void> {
  selectedRepository.value = '';
  await loadRepositories(selectedProject.value);
}

// 保存绑定；空串转 null 表示解绑
async function save(): Promise<void> {
  if (props.taskId === null) {
    return;
  }
  busy.value = true;
  feedback.value = '';
  try {
    await bindTask(props.taskId, {
      projectId: selectedProject.value ? Number(selectedProject.value) : null,
      repositoryId: selectedRepository.value ? Number(selectedRepository.value) : null,
    });
    feedback.value = t('projects.binding.saved');
    emit('changed');
  } catch (error) {
    feedback.value = t('projects.binding.failed');
    console.error(error);
  } finally {
    busy.value = false;
  }
}

// 首次打开与任务切换时加载项目列表并回填
watch(
  () => props.taskId,
  async () => {
    feedback.value = '';
    if (props.taskId === null) {
      return;
    }
    try {
      projects.value = await getProjects();
    } catch (error) {
      console.error(error);
    }
    await syncFromProps();
  },
  { immediate: true },
);

// 外部刷新了任务详情（如核查后）也回填，避免表单与实际脱节
watch(
  () => [props.projectId, props.repositoryId],
  async () => {
    if (props.taskId !== null) {
      await syncFromProps();
    }
  },
);
</script>

<template>
  <section class="task-binding">
    <h5>{{ t('projects.binding.title') }}</h5>
    <p class="task-binding__hint">{{ t('projects.binding.hint') }}</p>

    <label class="task-binding__field">
      {{ t('projects.binding.project') }}
      <select v-model="selectedProject" @change="onProjectChange">
        <option value="">{{ t('projects.binding.none') }}</option>
        <option v-for="p in projects" :key="p.id" :value="String(p.id)">{{ p.name }}</option>
      </select>
    </label>

    <label class="task-binding__field">
      {{ t('projects.binding.repository') }}
      <select v-model="selectedRepository" :disabled="!canPickRepository">
        <option value="">{{ t('projects.binding.none') }}</option>
        <option v-for="r in repositories" :key="r.id" :value="String(r.id)">{{ r.name }}</option>
      </select>
    </label>

    <div class="task-binding__actions">
      <button type="button" class="primary-button" :disabled="busy" @click="save">
        {{ t('projects.binding.save') }}
      </button>
      <span v-if="feedback" class="task-binding__feedback">{{ feedback }}</span>
    </div>
  </section>
</template>

<style scoped>
.task-binding {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 12px;
  border-top: 1px solid var(--border-color, #d0d4dc);
}

.task-binding h5 {
  margin: 0;
  font-size: 13px;
}

.task-binding__hint {
  margin: 0;
  font-size: 12px;
  color: var(--text-muted, #6b7280);
}

.task-binding__field {
  display: flex;
  flex-direction: column;
  gap: 3px;
  font-size: 12px;
}

.task-binding__field select {
  padding: 6px;
  border: 1px solid var(--border-color, #d0d4dc);
  border-radius: 4px;
  font: inherit;
}

.task-binding__actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.task-binding__feedback {
  font-size: 12px;
  color: var(--text-color, #1f2430);
}
</style>
