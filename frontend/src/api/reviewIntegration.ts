/**
 * 审查与本地集成的 HTTP 封装（批次 3-C）。
 *
 * 与 api.ts 分开：这里只有审查/集成域端点，避免继续膨胀主 API 文件。
 */
import { requestJson } from '../api';

// 任务 diff：相对集成基线的变更
export type TaskDiff = {
  task_id: number;
  repository_id: number;
  base: string;
  branch: string;
  stat: string;
  diff: string;
  truncated: boolean;
};

// 集成条目：逐仓库结果
export type IntegrationItem = {
  id: number;
  batch_id: number;
  task_id: number;
  repository_id: number;
  source_branch: string;
  target_branch: string;
  baseline_commit: string | null;
  result_commit: string | null;
  status: string;
  error_message: string | null;
};

// 集成批次
export type IntegrationBatch = {
  id: number;
  project_id: number;
  status: string;
  target_branch: string;
  note: string;
  created_at: string | null;
  items?: IntegrationItem[];
};

// 读取任务 diff；未绑定仓库或没有 worktree 时后端返回 400，由调用方展示
export async function getTaskDiff(taskId: number): Promise<TaskDiff> {
  const data = await requestJson<{ diff?: unknown }>(`/tasks/${taskId}/diff.json`);
  const src = (data.diff ?? {}) as Record<string, unknown>;
  const text = (v: unknown): string => (typeof v === 'string' ? v : '');
  const num = (v: unknown): number | null => (typeof v === 'number' && Number.isFinite(v) ? v : null);
  return {
    task_id: num(src.task_id) ?? taskId,
    repository_id: num(src.repository_id) ?? 0,
    base: text(src.base),
    branch: text(src.branch),
    stat: text(src.stat),
    diff: text(src.diff),
    truncated: src.truncated === true,
  };
}

// 人类操作者审批：approve=true 通过（→DONE），false 打回（→IN_PROGRESS）
export async function reviewTask(
  taskId: number,
  payload: { approve: boolean; note?: string },
): Promise<{ success: boolean; status?: string; message?: string; error_code?: string }> {
  const data = await requestJson<Record<string, unknown>>(`/tasks/${taskId}/review.json`, {
    method: 'POST',
    body: JSON.stringify({ approve: payload.approve, note: payload.note ?? '' }),
  });
  return {
    success: data.success === true,
    status: typeof data.status === 'string' ? data.status : undefined,
    message: typeof data.message === 'string' ? data.message : undefined,
    error_code: typeof data.error_code === 'string' ? data.error_code : undefined,
  };
}

// 归一化集成条目
function normalizeItem(raw: unknown): IntegrationItem | null {
  const src = (raw ?? {}) as Record<string, unknown>;
  const num = (v: unknown): number | null => (typeof v === 'number' && Number.isFinite(v) ? v : null);
  const text = (v: unknown): string => (typeof v === 'string' ? v : '');
  const id = num(src.id);
  if (id === null) {
    return null;
  }
  return {
    id,
    batch_id: num(src.batch_id) ?? 0,
    task_id: num(src.task_id) ?? 0,
    repository_id: num(src.repository_id) ?? 0,
    source_branch: text(src.source_branch),
    target_branch: text(src.target_branch),
    baseline_commit: typeof src.baseline_commit === 'string' ? src.baseline_commit : null,
    result_commit: typeof src.result_commit === 'string' ? src.result_commit : null,
    status: text(src.status),
    error_message: typeof src.error_message === 'string' ? src.error_message : null,
  };
}

// 归一化批次
function normalizeBatch(raw: unknown): IntegrationBatch | null {
  const src = (raw ?? {}) as Record<string, unknown>;
  const id = typeof src.id === 'number' && Number.isFinite(src.id) ? src.id : null;
  if (id === null) {
    return null;
  }
  const items = Array.isArray(src.items) ? src.items : [];
  return {
    id,
    project_id: typeof src.project_id === 'number' ? src.project_id : 0,
    status: typeof src.status === 'string' ? src.status : '',
    target_branch: typeof src.target_branch === 'string' ? src.target_branch : '',
    note: typeof src.note === 'string' ? src.note : '',
    created_at: typeof src.created_at === 'string' ? src.created_at : null,
    items: items.map(normalizeItem).filter((i): i is IntegrationItem => i !== null),
  };
}

// 触发集成：单任务传一个 id，批次传多个
export async function createIntegrationBatch(payload: {
  projectId: number;
  taskIds: number[];
  note?: string;
}): Promise<{ batch: IntegrationBatch | null; items: IntegrationItem[] }> {
  const data = await requestJson<{ batch?: unknown; items?: unknown[] }>(
    '/integration/batches/create.json',
    {
      method: 'POST',
      body: JSON.stringify({
        project_id: payload.projectId,
        task_ids: payload.taskIds,
        note: payload.note ?? '',
      }),
    },
  );
  const items = Array.isArray(data.items) ? data.items : [];
  return {
    batch: normalizeBatch(data.batch),
    items: items.map(normalizeItem).filter((i): i is IntegrationItem => i !== null),
  };
}

// 项目最近的集成批次
export async function listIntegrationBatches(projectId: number): Promise<IntegrationBatch[]> {
  const data = await requestJson<{ batches?: unknown[] }>(
    `/projects/${projectId}/integration/batches.json`,
  );
  const list = Array.isArray(data.batches) ? data.batches : [];
  return list.map(normalizeBatch).filter((b): b is IntegrationBatch => b !== null);
}

// 回滚批次：只重置集成分支到 baseline
export async function rollbackIntegrationBatch(
  batchId: number,
  note = '',
): Promise<{ batch: IntegrationBatch | null }> {
  const data = await requestJson<{ batch?: unknown }>(
    `/integration/batches/${batchId}/rollback.json`,
    { method: 'POST', body: JSON.stringify({ note }) },
  );
  return { batch: normalizeBatch(data.batch) };
}