<script setup lang="ts">
/**
 * 项目页：项目列表与仓库管理（批次 3-A/3-B-1 的 Web 入口）。
 *
 * 只做元数据操作：建项目、登记/删除仓库。任务绑定在任务详情里做，
 * Worktree 由后端在任务执行时创建，本页只提示其存在。
 */
import { onMounted, ref } from 'vue';
import ProjectDocumentsPanel from '../components/project/ProjectDocumentsPanel.vue';
import { useI18n } from 'vue-i18n';
import {
  listIntegrationBatches,
  rollbackIntegrationBatch,
  type IntegrationBatch,
} from '../api/reviewIntegration';
import {
  createProject,
  createRepository,
  deleteProject,
  deleteRepository,
  getProjectDetail,
  getProjects,
  type Project,
  type Repository,
} from '../api/projects';

const { t } = useI18n();

const projects = ref<Project[]>([]);
const selected = ref<Project | null>(null);
const repositories = ref<Repository[]>([]);
// 集成批次：展示历史与回滚入口；创建集成在任务详情里做（需要具体任务）
const batches = ref<IntegrationBatch[]>([]);
const loading = ref(false);
const busy = ref(false);
const feedback = ref('');

// 表单字段：刻意保持扁平，避免为一个小页面引入表单库
const projectName = ref('');
const projectRoot = ref('');
const projectDesc = ref('');
const repoName = ref('');
const repoPath = ref('');
const repoBranch = ref('');

// 统一错误提示：后端用 TogoException 给出可读文案，放在 requestJson 抛出的 message 里
function report(error: unknown, fallback: string): void {
  feedback.value = error instanceof Error && error.message ? error.message : fallback;
  console.error(error);
}

// 加载项目列表；刷新后尽量保持当前选中项
async function loadProjects(): Promise<void> {
  loading.value = true;
  try {
    projects.value = await getProjects();
    const keep = selected.value ? projects.value.find((item) => item.id === selected.value?.id) : null;
    if (keep) {
      selected.value = keep;
      await loadRepositories(keep.id);
    }
  } catch (error) {
    report(error, t('projects.createFailed'));
  } finally {
    loading.value = false;
  }
}

// 选中项目并加载其仓库与集成批次
async function selectProject(project: Project): Promise<void> {
  selected.value = project;
  await Promise.all([loadRepositories(project.id), loadBatches(project.id)]);
}

// 加载集成批次列表
async function loadBatches(projectId: number): Promise<void> {
  try {
    batches.value = await listIntegrationBatches(projectId);
  } catch (error) {
    report(error, t('projects.integration.failed'));
  }
}

// 回滚某批次：只重置集成分支，随后重载列表
async function rollbackBatch(batch: IntegrationBatch): Promise<void> {
  busy.value = true;
  try {
    await rollbackIntegrationBatch(batch.id, 'rolled back from web');
    feedback.value = t('projects.integration.rolledBack');
    if (selected.value) {
      await loadBatches(selected.value.id);
    }
  } catch (error) {
    report(error, t('projects.integration.failed'));
  } finally {
    busy.value = false;
  }
}

// 加载仓库列表
async function loadRepositories(projectId: number): Promise<void> {
  try {
    repositories.value = await getProjectDetail(projectId).then((detail) => detail.repositories);
  } catch (error) {
    report(error, t('projects.repoFailed'));
  }
}

// 创建项目
async function submitProject(): Promise<void> {
  if (!projectName.value.trim() || !projectRoot.value.trim()) {
    return;
  }
  busy.value = true;
  feedback.value = '';
  try {
    const project = await createProject({
      name: projectName.value.trim(),
      rootPath: projectRoot.value.trim(),
      description: projectDesc.value.trim(),
    });
    projectName.value = '';
    projectRoot.value = '';
    projectDesc.value = '';
    feedback.value = t('projects.created');
    await loadProjects();
    if (project) {
      await selectProject(project);
    }
  } catch (error) {
    report(error, t('projects.createFailed'));
  } finally {
    busy.value = false;
  }
}

// 删除项目
async function removeProject(project: Project): Promise<void> {
  if (!window.confirm(t('projects.deleteConfirm'))) {
    return;
  }
  busy.value = true;
  try {
    await deleteProject(project.id);
    if (selected.value?.id === project.id) {
      selected.value = null;
      repositories.value = [];
      batches.value = [];
    }
    feedback.value = t('projects.projectDeleted');
    await loadProjects();
  } catch (error) {
    report(error, t('projects.createFailed'));
  } finally {
    busy.value = false;
  }
}

// 登记仓库
async function submitRepository(): Promise<void> {
  if (!selected.value || !repoName.value.trim() || !repoPath.value.trim()) {
    return;
  }
  busy.value = true;
  feedback.value = '';
  try {
    await createRepository(selected.value.id, {
      name: repoName.value.trim(),
      path: repoPath.value.trim(),
      defaultBranch: repoBranch.value.trim() || undefined,
    });
    repoName.value = '';
    repoPath.value = '';
    repoBranch.value = '';
    feedback.value = t('projects.repoAdded');
    await loadRepositories(selected.value.id);
    await loadProjects();
  } catch (error) {
    report(error, t('projects.repoFailed'));
  } finally {
    busy.value = false;
  }
}

// 删除仓库
async function removeRepository(repo: Repository): Promise<void> {
  if (!selected.value) {
    return;
  }
  busy.value = true;
  try {
    await deleteRepository(selected.value.id, repo.id);
    feedback.value = t('projects.repoRemoved');
    await loadRepositories(selected.value.id);
    await loadProjects();
  } catch (error) {
    report(error, t('projects.repoFailed'));
  } finally {
    busy.value = false;
  }
}

onMounted(() => {
  void loadProjects();
});
</script>

<template>
  <div class="projects-page scrollbar-thin">
    <header class="projects-page__header">
      <h1>{{ t('projects.listTitle') }}</h1>
      <button type="button" class="ghost-button" :disabled="loading" @click="loadProjects()">
        {{ t('projects.refresh') }}
      </button>
    </header>

    <p class="projects-page__hint">{{ t('projects.hint') }}</p>

    <div class="projects-page__body">
      <aside class="projects-page__list">
        <div v-if="loading && projects.length === 0" class="projects-page__muted">{{ t('common.loading') }}</div>
        <div v-else-if="projects.length === 0" class="projects-page__muted">{{ t('projects.empty') }}</div>
        <button
          v-for="project in projects"
          :key="project.id"
          type="button"
          class="projects-page__item"
          :class="{ 'is-active': selected?.id === project.id }"
          @click="selectProject(project)"
        >
          <span class="projects-page__item-name">{{ project.name }}</span>
          <span class="projects-page__muted">{{ project.repository_count ?? 0 }}</span>
        </button>

        <form class="projects-page__form" @submit.prevent="submitProject">
          <h3>{{ t('projects.createTitle') }}</h3>
          <label>{{ t('projects.name') }}
            <input v-model="projectName" type="text" required />
          </label>
          <label>{{ t('projects.rootPath') }}
            <input v-model="projectRoot" type="text" required />
          </label>
          <label>{{ t('projects.description') }}
            <input v-model="projectDesc" type="text" />
          </label>
          <button type="submit" class="primary-button" :disabled="busy">{{ t('projects.create') }}</button>
        </form>
      </aside>

      <section class="projects-page__detail">
        <div v-if="!selected" class="projects-page__muted">{{ t('projects.selectHint') }}</div>
        <template v-else>
          <div class="projects-page__detail-head">
            <h2>{{ selected.name }}</h2>
            <button type="button" class="ghost-button" :disabled="busy" @click="removeProject(selected)">
              {{ t('projects.deleteProject') }}
            </button>
          </div>
          <p class="projects-page__muted">{{ selected.root_path }}</p>

          <h3>{{ t('projects.repositories') }}</h3>
          <div v-if="repositories.length === 0" class="projects-page__muted">{{ t('projects.noRepositories') }}</div>
          <ul v-else class="projects-page__repos">
            <li v-for="repo in repositories" :key="repo.id" class="projects-page__repo">
              <div>
                <strong>{{ repo.name }}</strong>
                <span class="projects-page__muted">{{ repo.path }}</span>
                <span v-if="repo.default_branch" class="projects-page__muted">@ {{ repo.default_branch }}</span>
              </div>
              <button type="button" class="ghost-button" :disabled="busy" @click="removeRepository(repo)">
                {{ t('projects.removeRepository') }}
              </button>
            </li>
          </ul>

          <ProjectDocumentsPanel :project-id="selected.id" />

          <section class="projects-page__batches">
            <h3>{{ t('projects.integration.title') }}</h3>
            <p class="projects-page__muted">{{ t('projects.integration.hint') }}</p>
            <div v-if="batches.length === 0" class="projects-page__muted">
              {{ t('projects.integration.empty') }}
            </div>
            <ul v-else class="projects-page__repos">
              <li v-for="batch in batches" :key="batch.id" class="projects-page__repo">
                <div>
                  <strong>#{{ batch.id }} {{ batch.status }}</strong>
                  <span class="projects-page__muted">{{ t('projects.integration.target') }}: {{ batch.target_branch }}</span>
                  <span class="projects-page__muted">{{ t('projects.integration.items') }}: {{ batch.items?.length ?? 0 }}</span>
                </div>
                <button
                  type="button"
                  class="ghost-button"
                  :disabled="busy || batch.status === 'ROLLED_BACK'"
                  @click="rollbackBatch(batch)"
                >
                  {{ t('projects.integration.rollback') }}
                </button>
              </li>
            </ul>
            <p class="projects-page__muted">{{ t('projects.integration.disabledHint') }}</p>
          </section>

          <form class="projects-page__form" @submit.prevent="submitRepository">
            <h3>{{ t('projects.addRepository') }}</h3>
            <label>{{ t('projects.repoName') }}
              <input v-model="repoName" type="text" required />
            </label>
            <label>{{ t('projects.repoPath') }}
              <input v-model="repoPath" type="text" required />
            </label>
            <label>{{ t('projects.repoBranch') }}
              <input v-model="repoBranch" type="text" />
            </label>
            <button type="submit" class="primary-button" :disabled="busy">{{ t('projects.addRepository') }}</button>
          </form>
        </template>

        <p v-if="feedback" class="projects-page__feedback">{{ feedback }}</p>
      </section>
    </div>
  </div>
</template>

<style scoped>
.projects-page {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 16px;
  height: 100%;
}

.projects-page__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.projects-page__header h1 {
  margin: 0;
  font-size: 18px;
}

.projects-page__hint,
.projects-page__muted {
  color: var(--text-muted, #6b7280);
  font-size: 12px;
  margin: 0;
}

.projects-page__body {
  display: flex;
  gap: 16px;
  min-height: 0;
  flex: 1;
}

.projects-page__list {
  width: 280px;
  display: flex;
  flex-direction: column;
  gap: 8px;
  overflow-y: auto;
}

.projects-page__item {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  padding: 8px 10px;
  border: 1px solid var(--border-color, #d0d4dc);
  border-radius: 6px;
  background: transparent;
  cursor: pointer;
  text-align: left;
}

.projects-page__item.is-active {
  border-color: var(--accent-color, #4c6ef5);
  background: rgba(76, 110, 245, 0.08);
}

.projects-page__item-name {
  font-weight: 600;
  font-size: 13px;
}

.projects-page__detail {
  flex: 1;
  min-width: 0;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.projects-page__detail-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.projects-page__repos {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.projects-page__repo {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px;
  border: 1px solid var(--border-color, #d0d4dc);
  border-radius: 6px;
}

.projects-page__repo div {
  display: flex;
  gap: 8px;
  align-items: baseline;
  flex-wrap: wrap;
}

.projects-page__form {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 10px;
  border: 1px dashed var(--border-color, #d0d4dc);
  border-radius: 6px;
}

.projects-page__form h3 {
  margin: 0;
  font-size: 13px;
}

.projects-page__form label {
  display: flex;
  flex-direction: column;
  gap: 3px;
  font-size: 12px;
}

.projects-page__form input {
  padding: 6px;
  border: 1px solid var(--border-color, #d0d4dc);
  border-radius: 4px;
  font: inherit;
}

.projects-page__feedback {
  margin: 0;
  font-size: 12px;
  color: var(--text-color, #1f2430);
}
</style>
