/**
 * 运行诊断模块的 HTTP 封装。
 *
 * 设计意图：诊断接口（运行列表、详情、事件与人工核查）是独立的
 * 的只读+人工核查契约，与 api.ts 的常规业务接口解耦；本文件只做「契约→类型」
 * 的薄封装，复用 api.ts 导出的共享请求函数，不引入页面状态。
 */

import { requestJson, withSearch } from '../api';

// 运行状态枚举（与后端 RunSummary.status 白名单一致）
export type RunStatus =
  | 'CLAIMED'
  | 'RUNNING'
  | 'SUCCEEDED'
  | 'FAILED'
  | 'CANCELLED'
  | 'NEEDS_RECONCILIATION';

// 人工核查结论：未生效（允许后续重试）或已生效（本次完成）
export type RunReconciliationResolution = 'NO_EFFECT_RETRY' | 'EFFECT_CONFIRMED_DONE';

// 后端白名单内的运行摘要字段（均可空，前端逐项判空展示）
// 注意：run_id 是业务字符串（如 job-7-a2），不是自增主键；id 才是数字主键。
export type RunSummary = {
  run_id: string | null;
  id: number | null;
  job_id: number | null;
  job_attempt_no: number | null;
  agent_id: number | null;
  team_id: number | null;
  status: RunStatus | null;
  error_category: string | null;
  started_at: string | null;
  finished_at: string | null;
  reconciled_at: string | null;
  reconciliation_resolution: RunReconciliationResolution | null;
  reconciliation_note: string | null;
  room_uuid: string | null;
  room_key_snapshot: string | null;
};

// 运行列表页：按 id 倒序 + has_more 游标分页
export type RunListPage = {
  runs: RunSummary[];
  has_more: boolean;
};

// 单条诊断事件的契约字段（payload 安全字段由后端裁剪，前端不展示全文）
export type RunDiagnosticEventDto = {
  seq: number;
  event_type: string;
  occurred_at: string | null;
  payload: Record<string, unknown>;
};

// 事件补读页：含连续性判定所需的账本状态
export type RunEventsPage = {
  events: RunDiagnosticEventDto[];
  has_more: boolean;
  next_after_seq: number | null;
  persisted_through_seq: number | null;
  ledger_sequence_status: 'continuous' | 'gap_detected';
  completeness_status: 'unknown';
};

// 人工核查提交结果
export type ReconciliationResult = {
  run_id: string | null;
  resolution: RunReconciliationResolution;
};

// 核查冲突：运行已变化，前端必须刷新后由用户重新确认，禁止自动重发
export class RunReconciliationConflictError extends Error {
  constructor() {
    super('run reconciliation conflict');
    this.name = 'RunReconciliationConflictError';
  }
}

// 逐字段收紧未知来源数据，避免后端多传字段被透传到渲染层
function normalizeRunSummary(raw: unknown): RunSummary {
  const source = (raw ?? {}) as Record<string, unknown>;
  const status = typeof source.status === 'string' ? source.status : '';
  const resolution = typeof source.reconciliation_resolution === 'string' ? source.reconciliation_resolution : '';
  const numeric = (value: unknown): number | null => (typeof value === 'number' && Number.isFinite(value) ? value : null);
  const text = (value: unknown): string | null => (typeof value === 'string' && value ? value : null);
  return {
    run_id: text(source.run_id),
    id: numeric(source.id),
    job_id: numeric(source.job_id),
    job_attempt_no: numeric(source.job_attempt_no),
    agent_id: numeric(source.agent_id),
    team_id: numeric(source.team_id),
    status: (['CLAIMED', 'RUNNING', 'SUCCEEDED', 'FAILED', 'CANCELLED', 'NEEDS_RECONCILIATION'] as const).includes(status as RunStatus)
      ? (status as RunStatus)
      : null,
    error_category: text(source.error_category),
    started_at: text(source.started_at),
    finished_at: text(source.finished_at),
    reconciled_at: text(source.reconciled_at),
    reconciliation_resolution: (['NO_EFFECT_RETRY', 'EFFECT_CONFIRMED_DONE'] as const).includes(resolution as RunReconciliationResolution)
      ? (resolution as RunReconciliationResolution)
      : null,
    reconciliation_note: text(source.reconciliation_note),
    room_uuid: text(source.room_uuid),
    room_key_snapshot: text(source.room_key_snapshot),
  };
}

// 运行列表（before_id 游标倒序分页；筛选条件可自由组合）
export async function getRunsPage(options: {
  beforeId?: number;
  limit?: number;
  teamId?: number;
  agentId?: number;
  jobId?: number;
}): Promise<RunListPage> {
  const data = await requestJson<{ runs?: unknown[]; has_more?: unknown }>(
    withSearch('/runs/list.json', {
      before_id: options.beforeId,
      limit: options.limit,
      team_id: options.teamId,
      agent_id: options.agentId,
      job_id: options.jobId,
    }),
  );
  const runs = Array.isArray(data.runs) ? data.runs.map(normalizeRunSummary) : [];
  return { runs, has_more: data.has_more === true };
}

// 运行详情；404 由共享封装抛错，由调用方转为「不存在」提示
export async function getRunDetail(runId: string): Promise<RunSummary> {
  // 运行标识是业务字符串，必须编码再拼路径，避免含特殊字符时拼出错误 URL。
  return normalizeRunSummary(await requestJson<unknown>(`/runs/${encodeURIComponent(runId)}.json`));
}

// 事件补读页（after_seq 游标正向分页，供游标状态机合并）
export async function getRunEventsPage(runId: string, options?: { afterSeq?: number; limit?: number }): Promise<RunEventsPage> {
  const data = await requestJson<Record<string, unknown>>(
    withSearch(`/runs/${encodeURIComponent(runId)}/events.json`, {
      after_seq: options?.afterSeq,
      limit: options?.limit,
    }),
  );
  const rawEvents = Array.isArray(data.events) ? data.events : [];
  const events: RunDiagnosticEventDto[] = [];
  for (const raw of rawEvents) {
    const source = (raw ?? {}) as Record<string, unknown>;
    const seq = typeof source.seq === 'number' && Number.isFinite(source.seq) ? source.seq : null;
    const eventType = typeof source.event_type === 'string' && source.event_type ? source.event_type : null;
    if (seq === null || eventType === null) {
      // 缺 seq/类型的帧无法参与连续性判定，直接丢弃
      continue;
    }
    const payload = (typeof source.payload === 'object' && source.payload !== null ? source.payload : {}) as Record<string, unknown>;
    events.push({
      seq,
      event_type: eventType,
      occurred_at: typeof source.occurred_at === 'string' && source.occurred_at ? source.occurred_at : null,
      // 只挑白名单里的摘要字段：正文、参数、输出与错误原文一律不进渲染层
      payload: pickSafePayload(payload),
    });
  }
  const ledgerStatus = data.ledger_sequence_status === 'gap_detected' ? 'gap_detected' : 'continuous';
  return {
    events,
    has_more: data.has_more === true,
    next_after_seq: typeof data.next_after_seq === 'number' ? data.next_after_seq : null,
    persisted_through_seq: typeof data.persisted_through_seq === 'number' ? data.persisted_through_seq : null,
    ledger_sequence_status: ledgerStatus,
    completeness_status: 'unknown',
  };
}

// 事件 payload 的安全摘要键：只保留角色、工具名、计数与布尔标志
const SAFE_PAYLOAD_KEYS = ['role', 'tool_name', 'count', 'success', 'completed', 'cancelled', 'truncated'] as const;

// 逐键白名单拷贝，未知键一律丢弃（后端已裁剪，前端再兜一层防回归）
function pickSafePayload(source: Record<string, unknown>): Record<string, unknown> {
  const picked: Record<string, unknown> = {};
  for (const key of SAFE_PAYLOAD_KEYS) {
    const value = source[key];
    if (typeof value === 'string' || typeof value === 'number' || typeof value === 'boolean') {
      picked[key] = value;
    }
  }
  return picked;
}

// 提交人工核查；后端业务错误码 reconciliation_stale_run → 冲突异常，调用方提示刷新且不自动重发
export async function submitRunReconciliation(payload: {
  jobId: number;
  resolution: RunReconciliationResolution;
  note: string;
  resolvedBy?: string;
  expectedRunId: string;
  expectedJobAttemptNo: number;
}): Promise<ReconciliationResult> {
  try {
    const data = await requestJson<{ run_id?: unknown; resolution?: unknown }>(
      `/schedule_jobs/${payload.jobId}/reconciliation.json`,
      {
        method: 'POST',
        body: JSON.stringify({
          resolution: payload.resolution,
          note: payload.note,
          resolved_by: payload.resolvedBy,
          expected_run_id: payload.expectedRunId,
          expected_job_attempt_no: payload.expectedJobAttemptNo,
        }),
      },
    );
    const resolution = typeof data.resolution === 'string' ? data.resolution : '';
    return {
      run_id: typeof data.run_id === 'string' && data.run_id ? data.run_id : null,
      resolution: (['NO_EFFECT_RETRY', 'EFFECT_CONFIRMED_DONE'] as const).includes(resolution as RunReconciliationResolution)
        ? (resolution as RunReconciliationResolution)
        : payload.resolution,
    };
  } catch (error) {
    if (error instanceof Error && isConflictError(error)) {
      throw new RunReconciliationConflictError();
    }
    throw error;
  }
}

// 共享封装把 HTTP 错误压成 Error（含 status、errorCode 与 error_desc），这里只认明确冲突
function isConflictError(error: Error): boolean {
  const tagged = error as Error & { errorCode?: string; status?: number };
  return tagged.errorCode === 'reconciliation_stale_run'
    || tagged.errorCode === 'reconciliation_not_resolvable'
    || tagged.status === 409;
}
