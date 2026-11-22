/**
 * 任务效果账本的 HTTP 封装（任务状态流转的跨 Run 身份与人工核查）。
 *
 * 独立成文件而不是继续堆进 api.ts：后者已超过行数约定，且这里只有两个端点。
 */
import { requestJson, withSearch } from '../api';

// 效果状态与后端 EffectStatus 对齐
export type TaskEffectStatus = 'PENDING' | 'SUCCEEDED' | 'FAILED' | 'UNKNOWN';

// 单条效果记录（后端白名单字段；均可为空，逐项判空展示）
export type TaskEffect = {
  id: number;
  task_id: number;
  effect_key: string;
  effect_status: TaskEffectStatus;
  status_version: number | null;
  from_status: string | null;
  to_status: string | null;
  run_id: string | null;
  verified_at: string | null;
  reconciliation_note: string | null;
  reconciled_by: string | null;
  reconciled_at: string | null;
  created_at: string | null;
  updated_at: string | null;
};

// 人工核查结论：确认已生效（不重发）或确认未生效（允许后续按新键重试）
export type EffectResolution = 'EFFECT_CONFIRMED' | 'NO_EFFECT_RETRY';

const STATUSES: TaskEffectStatus[] = ['PENDING', 'SUCCEEDED', 'FAILED', 'UNKNOWN'];

// 逐字段收紧未知来源数据，避免后端多传字段被透传到渲染层
function normalizeEffect(raw: unknown): TaskEffect | null {
  const source = (raw ?? {}) as Record<string, unknown>;
  const id = typeof source.id === 'number' && Number.isFinite(source.id) ? source.id : null;
  const status = typeof source.effect_status === 'string' ? source.effect_status : '';
  if (id === null || !STATUSES.includes(status as TaskEffectStatus)) {
    // 缺主键或状态未知的记录无法安全处置，直接丢弃而不是猜一个状态
    return null;
  }
  const text = (value: unknown): string | null => (typeof value === 'string' && value ? value : null);
  const num = (value: unknown): number | null => (typeof value === 'number' && Number.isFinite(value) ? value : null);
  return {
    id,
    task_id: num(source.task_id) ?? 0,
    effect_key: text(source.effect_key) ?? '',
    effect_status: status as TaskEffectStatus,
    status_version: num(source.status_version),
    from_status: text(source.from_status),
    to_status: text(source.to_status),
    run_id: text(source.run_id),
    verified_at: text(source.verified_at),
    reconciliation_note: text(source.reconciliation_note),
    reconciled_by: text(source.reconciled_by),
    reconciled_at: text(source.reconciled_at),
    created_at: text(source.created_at),
    updated_at: text(source.updated_at),
  };
}

// 读取某任务的效果记录（最新在前；后端上限 200）
export async function getTaskEffects(taskId: number, limit = 50): Promise<TaskEffect[]> {
  const data = await requestJson<{ effects?: unknown[] }>(
    withSearch(`/tasks/${taskId}/effects.json`, { limit }),
  );
  const list = Array.isArray(data.effects) ? data.effects : [];
  return list.map(normalizeEffect).filter((item): item is TaskEffect => item !== null);
}

// 提交一条 UNKNOWN 效果的核查结论；依据必填（由后端与表单双重校验）
export async function resolveTaskEffect(
  effectId: number,
  payload: { resolution: EffectResolution; note: string; resolvedBy?: string },
): Promise<void> {
  await requestJson(`/task_effects/${effectId}/resolution.json`, {
    method: 'POST',
    body: JSON.stringify({
      resolution: payload.resolution,
      note: payload.note,
      resolved_by: payload.resolvedBy ?? '',
    }),
  });
}
