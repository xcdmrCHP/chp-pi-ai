/**
 * 项目与仓库的 HTTP 封装（批次 3-A/3-B-1 的 Web 入口）。
 *
 * 独立成文件而不是塞进 api.ts：后者已超行数约定，且这里只有项目域端点。
 */
import { requestJson, withSearch } from '../api';

// 项目记录（后端白名单字段，均可空时逐项判空展示）
export type Project = {
  id: number;
  name: string;
  root_path: string;
  description: string;
  repository_count?: number;
  created_at: string | null;
  updated_at: string | null;
};

// 仓库记录
export type Repository = {
  id: number;
  project_id: number;
  name: string;
  path: string;
  default_branch: string | null;
  enabled: boolean;
  created_at: string | null;
  updated_at: string | null;
};

// 任务绑定结果
export type TaskBinding = {
  task_id: number;
  project_id: number | null;
  repository_id: number | null;
};

// 逐字段收紧未知来源数据，避免后端多传字段被透传
function num(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}
function text(value: unknown): string {
  return typeof value === 'string' ? value : '';
}

function normalizeProject(raw: unknown): Project | null {
  const src = (raw ?? {}) as Record<string, unknown>;
  const id = num(src.id);
  if (id === null) {
    return null;
  }
  return {
    id,
    name: text(src.name),
    root_path: text(src.root_path),
    description: text(src.description),
    repository_count: num(src.repository_count) ?? undefined,
    created_at: typeof src.created_at === 'string' ? src.created_at : null,
    updated_at: typeof src.updated_at === 'string' ? src.updated_at : null,
  };
}

function normalizeRepository(raw: unknown): Repository | null {
  const src = (raw ?? {}) as Record<string, unknown>;
  const id = num(src.id);
  const projectId = num(src.project_id);
  if (id === null || projectId === null) {
    return null;
  }
  return {
    id,
    project_id: projectId,
    name: text(src.name),
    path: text(src.path),
    default_branch: typeof src.default_branch === 'string' && src.default_branch ? src.default_branch : null,
    enabled: src.enabled !== false,
    created_at: typeof src.created_at === 'string' ? src.created_at : null,
    updated_at: typeof src.updated_at === 'string' ? src.updated_at : null,
  };
}

// 项目列表
export async function getProjects(): Promise<Project[]> {
  const data = await requestJson<{ projects?: unknown[] }>('/projects/list.json');
  const list = Array.isArray(data.projects) ? data.projects : [];
  return list.map(normalizeProject).filter((item): item is Project => item !== null);
}

// 创建项目
export async function createProject(payload: {
  name: string;
  rootPath: string;
  description?: string;
}): Promise<Project | null> {
  const data = await requestJson<{ project?: unknown }>('/projects/create.json', {
    method: 'POST',
    body: JSON.stringify({
      name: payload.name,
      root_path: payload.rootPath,
      description: payload.description ?? '',
    }),
  });
  return normalizeProject(data.project);
}

// 项目详情（含仓库列表）
export async function getProjectDetail(projectId: number): Promise<{ project: Project | null; repositories: Repository[] }> {
  const data = await requestJson<{ project?: unknown; repositories?: unknown[] }>(
    `/projects/${projectId}.json`,
  );
  const repos = Array.isArray(data.repositories) ? data.repositories : [];
  return {
    project: normalizeProject(data.project),
    repositories: repos.map(normalizeRepository).filter((item): item is Repository => item !== null),
  };
}

// 更新项目
export async function updateProject(
  projectId: number,
  payload: { name?: string; rootPath?: string; description?: string },
): Promise<Project | null> {
  const body: Record<string, unknown> = {};
  if (payload.name !== undefined) body.name = payload.name;
  if (payload.rootPath !== undefined) body.root_path = payload.rootPath;
  if (payload.description !== undefined) body.description = payload.description;
  const data = await requestJson<{ project?: unknown }>(`/projects/${projectId}.json`, {
    method: 'PUT',
    body: JSON.stringify(body),
  });
  return normalizeProject(data.project);
}

// 删除项目（有绑定任务时后端拒绝，前端只负责展示错误）
export async function deleteProject(projectId: number): Promise<void> {
  await requestJson(`/projects/${projectId}.json`, { method: 'DELETE' });
}

// 项目下仓库列表
export async function listRepositories(projectId: number): Promise<Repository[]> {
  const data = await requestJson<{ repositories?: unknown[] }>(
    `/projects/${projectId}/repositories/list.json`,
  );
  const list = Array.isArray(data.repositories) ? data.repositories : [];
  return list.map(normalizeRepository).filter((item): item is Repository => item !== null);
}

// 登记仓库
export async function createRepository(
  projectId: number,
  payload: { name: string; path: string; defaultBranch?: string },
): Promise<Repository | null> {
  const data = await requestJson<{ repository?: unknown }>(
    `/projects/${projectId}/repositories/create.json`,
    {
      method: 'POST',
      body: JSON.stringify({
        name: payload.name,
        path: payload.path,
        default_branch: payload.defaultBranch,
      }),
    },
  );
  return normalizeRepository(data.repository);
}

// 更新仓库
export async function updateRepository(
  projectId: number,
  repositoryId: number,
  payload: { name?: string; path?: string; defaultBranch?: string; enabled?: boolean },
): Promise<Repository | null> {
  const body: Record<string, unknown> = {};
  if (payload.name !== undefined) body.name = payload.name;
  if (payload.path !== undefined) body.path = payload.path;
  if (payload.defaultBranch !== undefined) body.default_branch = payload.defaultBranch;
  if (payload.enabled !== undefined) body.enabled = payload.enabled;
  const data = await requestJson<{ repository?: unknown }>(
    `/projects/${projectId}/repositories/${repositoryId}.json`,
    { method: 'PUT', body: JSON.stringify(body) },
  );
  return normalizeRepository(data.repository);
}

// 删除仓库
export async function deleteRepository(projectId: number, repositoryId: number): Promise<void> {
  await requestJson(`/projects/${projectId}/repositories/${repositoryId}.json`, {
    method: 'DELETE',
  });
}

// 设置/清除任务的项目与仓库绑定；projectId 为 null 表示解绑
export async function bindTask(
  taskId: number,
  payload: { projectId: number | null; repositoryId: number | null },
): Promise<TaskBinding> {
  const data = await requestJson<Record<string, unknown>>(`/tasks/${taskId}/binding.json`, {
    method: 'PUT',
    body: JSON.stringify({ project_id: payload.projectId, repository_id: payload.repositoryId }),
  });
  return {
    task_id: num(data.task_id) ?? taskId,
    project_id: num(data.project_id),
    repository_id: num(data.repository_id),
  };
}

// 列出任务 worktree（只读展示）
export async function listTaskWorktrees(taskId: number): Promise<Array<Record<string, unknown>>> {
  const data = await requestJson<{ worktrees?: unknown[] }>(
    withSearch(`/tasks/${taskId}/worktree.json`, {}),
  );
  const list = Array.isArray(data.worktrees) ? data.worktrees : [];
  // 只保留对象形态的记录，并把每项收敛成 Record，避免 unknown 直接进入渲染层。
  return list.filter((item): item is Record<string, unknown> => typeof item === 'object' && item !== null);
}
