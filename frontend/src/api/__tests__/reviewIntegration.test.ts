// 审查与集成 API：字段收敛、请求形状
import { describe, expect, it, vi, beforeEach } from 'vitest';

const { requestJsonMock } = vi.hoisted(() => ({ requestJsonMock: vi.fn() }));

vi.mock('../../api', () => ({ requestJson: requestJsonMock }));

import {
  createIntegrationBatch,
  getTaskDiff,
  reviewTask,
  rollbackIntegrationBatch,
} from '../reviewIntegration';

describe('reviewIntegration api', () => {
  beforeEach(() => requestJsonMock.mockReset());

  it('diff 归一化并保留截断标记', async () => {
    requestJsonMock.mockResolvedValue({
      diff: { task_id: 1, repository_id: 2, base: 'main', branch: 'chp/task-1', stat: ' a | 1 +', diff: '+x', truncated: true },
    });
    const d = await getTaskDiff(1);
    expect(d).toMatchObject({ base: 'main', branch: 'chp/task-1', truncated: true });
  });

  it('审批请求体形状', async () => {
    requestJsonMock.mockResolvedValue({ success: true, status: 'DONE' });
    const r = await reviewTask(5, { approve: true, note: 'ok' });
    expect(r.success).toBe(true);
    const [path, init] = requestJsonMock.mock.calls[0];
    expect(path).toBe('/tasks/5/review.json');
    expect(JSON.parse(init.body)).toEqual({ approve: true, note: 'ok' });
  });

  it('集成创建携带任务数组', async () => {
    requestJsonMock.mockResolvedValue({ batch: { id: 1, status: 'SUCCEEDED' }, items: [{ id: 1, status: 'MERGED' }] });
    const result = await createIntegrationBatch({ projectId: 2, taskIds: [3, 4], note: 'n' });
    expect(result.batch?.status).toBe('SUCCEEDED');
    const [path, init] = requestJsonMock.mock.calls[0];
    expect(path).toBe('/integration/batches/create.json');
    expect(JSON.parse(init.body)).toEqual({ project_id: 2, task_ids: [3, 4], note: 'n' });
  });

  it('回滚走 POST 并在路径带批次 id', async () => {
    requestJsonMock.mockResolvedValue({ batch: { id: 9, status: 'ROLLED_BACK' } });
    const r = await rollbackIntegrationBatch(9, 'why');
    expect(r.batch?.status).toBe('ROLLED_BACK');
    const [path, init] = requestJsonMock.mock.calls[0];
    expect(path).toBe('/integration/batches/9/rollback.json');
    expect(init.method).toBe('POST');
  });
});
