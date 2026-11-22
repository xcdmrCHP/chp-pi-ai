// 任务效果 API 封装测试：字段白名单、非法记录丢弃、提交体形状
import { describe, expect, it, vi, beforeEach } from 'vitest';

const { requestJsonMock } = vi.hoisted(() => ({ requestJsonMock: vi.fn() }));

vi.mock('../../api', () => ({
  requestJson: requestJsonMock,
  withSearch: (path: string, params: Record<string, unknown>) => {
    const search = new URLSearchParams();
    for (const [key, value] of Object.entries(params)) {
      if (value !== undefined && value !== null) {
        search.set(key, String(value));
      }
    }
    const query = search.toString();
    return query ? `${path}?${query}` : path;
  },
}));

import { getTaskEffects, resolveTaskEffect } from '../taskEffects';

describe('taskEffects api', () => {
  beforeEach(() => {
    requestJsonMock.mockReset();
  });

  it('只保留白名单字段，未知状态或缺主键的记录被丢弃', async () => {
    requestJsonMock.mockResolvedValue({
      effects: [
        {
          id: 7,
          task_id: 3,
          effect_key: 'v1:3:4:TODO->IN_PROGRESS',
          effect_status: 'UNKNOWN',
          status_version: 4,
          from_status: 'TODO',
          to_status: 'IN_PROGRESS',
          run_id: 'job-9-a2',
          verified_at: null,
          reconciliation_note: null,
          reconciled_by: null,
          reconciled_at: null,
          created_at: '2026-01-01T00:00:00Z',
          updated_at: '2026-01-01T00:00:00Z',
          // 后端不该多传，但即使传了也不能透传到渲染层
          session_ref: 'secret-session',
        },
        { id: 8, effect_status: 'NOT_A_STATUS' },
        { effect_status: 'UNKNOWN' },
      ],
    });

    const effects = await getTaskEffects(3);

    expect(effects).toHaveLength(1);
    expect(effects[0].effect_key).toBe('v1:3:4:TODO->IN_PROGRESS');
    expect(Object.keys(effects[0])).not.toContain('session_ref');
  });

  it('请求带上任务 id 与 limit', async () => {
    requestJsonMock.mockResolvedValue({ effects: [] });

    await getTaskEffects(12, 20);

    expect(requestJsonMock).toHaveBeenCalledWith('/tasks/12/effects.json?limit=20');
  });

  it('核查提交携带结论与依据', async () => {
    requestJsonMock.mockResolvedValue({ status: 'ok' });

    await resolveTaskEffect(5, { resolution: 'EFFECT_CONFIRMED', note: '工单 88 已确认' });

    const [path, init] = requestJsonMock.mock.calls[0];
    expect(path).toBe('/task_effects/5/resolution.json');
    expect(init.method).toBe('POST');
    expect(JSON.parse(init.body)).toEqual({
      resolution: 'EFFECT_CONFIRMED',
      note: '工单 88 已确认',
      resolved_by: '',
    });
  });
});
