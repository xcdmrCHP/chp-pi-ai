<script setup lang="ts">
/**
 * 项目文档面板：文档列表、新建、查看历史版本、保存为新版本。
 *
 * 只提供「新增版本」，不提供覆盖保存——历史版本是知识库的审计依据，不能改。
 */
import { ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import {
  addDocumentVersion,
  createDocument,
  deleteDocument,
  getDocument,
  listDocuments,
  type DocumentVersionMeta,
  type ProjectDocument,
} from '../../api/documents';

const props = defineProps<{
  /** 项目 id；null 表示未选中项目。 */
  projectId: number | null;
}>();

const { t } = useI18n();

const documents = ref<ProjectDocument[]>([]);
const selected = ref<ProjectDocument | null>(null);
const content = ref('');
const note = ref('');
const versions = ref<DocumentVersionMeta[]>([]);
const viewingVersion = ref<number | null>(null);
const newTitle = ref('');
const newContent = ref('');
const busy = ref(false);
const feedback = ref('');

// 加载项目文档列表
async function load(projectId: number): Promise<void> {
  try {
    documents.value = await listDocuments(projectId);
  } catch (error) {
    feedback.value = t('documents.failed');
    console.error(error);
  }
}

// 选中文档并载入最新版本正文
async function selectDocument(doc: ProjectDocument): Promise<void> {
  try {
    const detail = await getDocument(doc.id);
    selected.value = detail.document ?? doc;
    content.value = detail.version?.content ?? '';
    versions.value = detail.versions;
    viewingVersion.value = detail.version?.version_no ?? null;
    note.value = '';
  } catch (error) {
    feedback.value = t('documents.failed');
    console.error(error);
  }
}

// 查看历史版本：只替换编辑框内容，保存时仍会生成新版本而不是回写历史。
async function viewVersion(versionNo: number): Promise<void> {
  if (!selected.value || !Number.isFinite(versionNo)) {
    return;
  }
  try {
    const detail = await getDocument(selected.value.id, versionNo);
    content.value = detail.version?.content ?? '';
    viewingVersion.value = versionNo;
  } catch (error) {
    feedback.value = t('documents.failed');
    console.error(error);
  }
}

// 新建文档
async function create(): Promise<void> {
  if (!props.projectId || !newTitle.value.trim()) {
    return;
  }
  busy.value = true;
  try {
    const result = await createDocument(props.projectId, {
      title: newTitle.value.trim(),
      content: newContent.value,
    });
    newTitle.value = '';
    newContent.value = '';
    feedback.value = t('documents.created');
    await load(props.projectId);
    if (result.document) {
      await selectDocument(result.document);
    }
  } catch (error) {
    feedback.value = t('documents.failed');
    console.error(error);
  } finally {
    busy.value = false;
  }
}

// 保存为新版本
async function saveVersion(): Promise<void> {
  if (!selected.value) {
    return;
  }
  busy.value = true;
  try {
    await addDocumentVersion(selected.value.id, { content: content.value, note: note.value.trim() });
    feedback.value = t('documents.saved');
    note.value = '';
    await selectDocument(selected.value);
    if (props.projectId) {
      await load(props.projectId);
    }
  } catch (error) {
    feedback.value = t('documents.failed');
    console.error(error);
  } finally {
    busy.value = false;
  }
}

// 删除文档（连带全部版本）
async function remove(): Promise<void> {
  if (!selected.value) {
    return;
  }
  busy.value = true;
  try {
    await deleteDocument(selected.value.id);
    selected.value = null;
    content.value = '';
    versions.value = [];
    if (props.projectId) {
      await load(props.projectId);
    }
  } catch (error) {
    feedback.value = t('documents.failed');
    console.error(error);
  } finally {
    busy.value = false;
  }
}

// 项目切换时重置并加载
watch(
  () => props.projectId,
  async (projectId) => {
    selected.value = null;
    documents.value = [];
    content.value = '';
    versions.value = [];
    feedback.value = '';
    if (projectId !== null) {
      await load(projectId);
    }
  },
  { immediate: true },
);
</script>

<template>
  <section class="project-docs">
    <h3>{{ t('documents.title') }}</h3>
    <p class="project-docs__hint">{{ t('documents.hint') }}</p>

    <div v-if="documents.length === 0" class="project-docs__muted">{{ t('documents.empty') }}</div>
    <ul v-else class="project-docs__list">
      <li v-for="doc in documents" :key="doc.id">
        <button type="button" class="project-docs__item" @click="selectDocument(doc)">
          {{ doc.title }}
          <span class="project-docs__muted">v{{ doc.latest_version ?? 0 }}</span>
        </button>
      </li>
    </ul>

    <form class="project-docs__form" @submit.prevent="create">
      <h4>{{ t('documents.createTitle') }}</h4>
      <label>{{ t('documents.docTitle') }}<input v-model="newTitle" type="text" required /></label>
      <label>{{ t('documents.content') }}<textarea v-model="newContent" rows="3" /></label>
      <button type="submit" class="primary-button" :disabled="busy">{{ t('documents.create') }}</button>
    </form>

    <div v-if="selected" class="project-docs__detail">
      <div class="project-docs__detail-head">
        <strong>{{ selected.title }}</strong>
        <button type="button" class="ghost-button" :disabled="busy" @click="remove">{{ t('documents.delete') }}</button>
      </div>

      <label class="project-docs__field">
        {{ t('documents.versions') }}
        <select @change="viewVersion(Number(($event.target as HTMLSelectElement).value))">
          <option v-for="v in versions" :key="v.version_no" :value="v.version_no" :selected="v.version_no === viewingVersion">
            v{{ v.version_no }} {{ v.note }}
          </option>
        </select>
      </label>

      <textarea v-model="content" rows="6" class="project-docs__content" />
      <label class="project-docs__field">{{ t('documents.note') }}<input v-model="note" type="text" /></label>
      <button type="button" class="primary-button" :disabled="busy" @click="saveVersion">
        {{ t('documents.saveVersion') }}
      </button>
    </div>

    <p v-if="feedback" class="project-docs__feedback">{{ feedback }}</p>
  </section>
</template>

<style scoped>
.project-docs { display: flex; flex-direction: column; gap: 6px; }
.project-docs__hint, .project-docs__muted { margin: 0; color: var(--text-muted, #6b7280); font-size: 12px; }
.project-docs__list { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 4px; }
.project-docs__item { width: 100%; text-align: left; display: flex; justify-content: space-between; gap: 8px; padding: 6px 8px; border: 1px solid var(--border-color, #d0d4dc); border-radius: 6px; background: transparent; cursor: pointer; }
.project-docs__form { display: flex; flex-direction: column; gap: 6px; padding: 10px; border: 1px dashed var(--border-color, #d0d4dc); border-radius: 6px; }
.project-docs__form h4 { margin: 0; font-size: 13px; }
.project-docs__form label, .project-docs__field { display: flex; flex-direction: column; gap: 3px; font-size: 12px; }
.project-docs__form input, .project-docs__form textarea, .project-docs__field input, .project-docs__field select, .project-docs__content { font: inherit; padding: 6px; border: 1px solid var(--border-color, #d0d4dc); border-radius: 4px; }
.project-docs__detail { display: flex; flex-direction: column; gap: 6px; }
.project-docs__detail-head { display: flex; justify-content: space-between; align-items: center; }
.project-docs__feedback { margin: 0; font-size: 12px; }
</style>