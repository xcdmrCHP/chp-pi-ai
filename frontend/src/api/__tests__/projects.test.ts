// 项目 API 封装测试：字段白名单、非法记录丢弃、请求形状
import { describe, expect, it, vi, beforeEach } from 'vitest';

const { requestJsonMock } = vi.hoisted(() => ({ requestJsonMock: vi.fn() }));

vi.mock('../../api', () => ({
  requestJson: requestJsonMock,
  withSearch: (path: string) => path,
}));

import {
  bindTask,
  createProject,
  createRepository,
  deleteProject,
  getProjects,
  listRepositories,
} from '../projects';

describe('projects api', () => {
  beforeEach(() => {
    requestJsonMock.mockReset();
  });

  it('项目列表丢弃缺主键的记录，保留仓库数量', async () => {
    requestJsonMock.mockResolvedValue({
      projects: [
        { id: 1, name: 'p', root_path: '/r', description: '', repository_count: 2 },
        { name: 'no-id' },
      ],
    });
    const projects = await getProjects();
    expect(projects).toHaveLength(1);
    expect(projects[0]).toMatchObject({ id: 1, name: 'p', repository_count: 2 });
  });

  it('创建项目携带 snake_case 字段', async () => {
    requestJsonMock.mockResolvedValue({ project: { id: 3, name: 'x', root_path: '/x' } });
    await createProject({ name: 'x', rootPath: '/x', description: 'd' });
    const [path, init] = requestJsonMock.mock.calls[0];
    expect(path).toBe('/projects/create.json');
    expect(JSON.parse(init.body)).toEqual({ name: 'x', root_path: '/x', description: 'd' });
  });

  it('仓库列表丢弃缺 project_id 的记录', async () => {
    requestJsonMock.mockResolvedValue({
      repositories: [
        { id: 1, project_id: 2, name: 'frontend', path: '/r', enabled: true },
        { id: 2, name: 'broken' },
      ],
    });
    const repos = await listRepositories(2);
    expect(repos).toHaveLength(1);
    expect(repos[0].name).toBe('frontend');
  });

  it('登记仓库带 default_branch', async () => {
    requestJsonMock.mockResolvedValue({ repository: { id: 1, project_id: 2, name: 'r', path: '/r' } });
    await createRepository(2, { name: 'r', path: '/r', defaultBranch: 'main' });
    const [path, init] = requestJsonMock.mock.calls[0];
    expect(path).toBe('/projects/2/repositories/create.json');
    expect(JSON.parse(init.body)).toEqual({ name: 'r', path: '/r', default_branch: 'main' });
  });

  it('绑定使用 PUT 与 null 表达解绑', async () => {
    requestJsonMock.mockResolvedValue({ task_id: 9, project_id: null, repository_id: null });
    await bindTask(9, { projectId: null, repositoryId: null });
    const [path, init] = requestJsonMock.mock.calls[0];
    expect(path).toBe('/tasks/9/binding.json');
    expect(init.method).toBe('PUT');
    expect(JSON.parse(init.body)).toEqual({ project_id: null, repository_id: null });
  });

  it('删除项目走 DELETE', async () => {
    requestJsonMock.mockResolvedValue({ status: 'ok' });
    await deleteProject(5);
    const [path, init] = requestJsonMock.mock.calls[0];
    expect(path).toBe('/projects/5.json');
    expect(init.method).toBe('DELETE');
  });
});
