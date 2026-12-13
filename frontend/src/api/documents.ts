/**
 * 项目文档知识的 HTTP 封装（批次 4：版本化文档）。
 *
 * 编辑永远新增版本：前端不提供"覆盖保存"，只提供"保存为新版本"。
 */
import { requestJson, withSearch } from '../api';

// 文档身份
export type ProjectDocument = {
  id: number;
  project_id: number;
  title: string;
  created_by: string;
  updated_at: string | null;
  latest_version?: number;
};

// 版本快照（含正文）
export type DocumentVersion = {
  id: number;
  document_id: number;
  version_no: number;
  content: string;
  note: string;
  created_by: string;
  created_at: string | null;
};

// 版本元信息（列表用，不含正文）
export type DocumentVersionMeta = {
  version_no: number;
  note: string;
  created_by: string;
  created_at: string | null;
};

function num(v: unknown): number | null {
  return typeof v === 'number' && Number.isFinite(v) ? v : null;
}
function text(v: unknown): string {
  return typeof v === 'string' ? v : '';
}

function normalizeDocument(raw: unknown): ProjectDocument | null {
  const src = (raw ?? {}) as Record<string, unknown>;
  const id = num(src.id);
  if (id === null) {
    return null;
  }
  return {
    id,
    project_id: num(src.project_id) ?? 0,
    title: text(src.title),
    created_by: text(src.created_by),
    updated_at: typeof src.updated_at === 'string' ? src.updated_at : null,
    latest_version: num(src.latest_version) ?? undefined,
  };
}

function normalizeVersion(raw: unknown): DocumentVersion | null {
  const src = (raw ?? {}) as Record<string, unknown>;
  const id = num(src.id);
  const versionNo = num(src.version_no);
  if (id === null || versionNo === null) {
    return null;
  }
  return {
    id,
    document_id: num(src.document_id) ?? 0,
    version_no: versionNo,
    content: text(src.content),
    note: text(src.note),
    created_by: text(src.created_by),
    created_at: typeof src.created_at === 'string' ? src.created_at : null,
  };
}

// 项目文档列表
export async function listDocuments(projectId: number): Promise<ProjectDocument[]> {
  const data = await requestJson<{ documents?: unknown[] }>(`/projects/${projectId}/documents.json`);
  const list = Array.isArray(data.documents) ? data.documents : [];
  return list.map(normalizeDocument).filter((d): d is ProjectDocument => d !== null);
}

// 新建文档（同时产生第 1 版）
export async function createDocument(
  projectId: number,
  payload: { title: string; content?: string; note?: string; createdBy?: string },
): Promise<{ document: ProjectDocument | null; version: DocumentVersion | null }> {
  const data = await requestJson<{ document?: unknown; version?: unknown }>(
    `/projects/${projectId}/documents/create.json`,
    {
      method: 'POST',
      body: JSON.stringify({
        title: payload.title,
        content: payload.content ?? '',
        note: payload.note ?? '',
        created_by: payload.createdBy ?? '',
      }),
    },
  );
  return { document: normalizeDocument(data.document), version: normalizeVersion(data.version) };
}

// 读取文档（可指定历史版本）
export async function getDocument(
  documentId: number,
  versionNo?: number,
): Promise<{ document: ProjectDocument | null; version: DocumentVersion | null; versions: DocumentVersionMeta[] }> {
  const path = withSearch(`/documents/${documentId}.json`, { version: versionNo ?? undefined });
  const data = await requestJson<{ document?: unknown; version?: unknown; versions?: unknown[] }>(path);
  const rawVersions = Array.isArray(data.versions) ? data.versions : [];
  return {
    document: normalizeDocument(data.document),
    version: normalizeVersion(data.version),
    versions: rawVersions.map((raw) => {
      const src = (raw ?? {}) as Record<string, unknown>;
      return {
        version_no: num(src.version_no) ?? 0,
        note: text(src.note),
        created_by: text(src.created_by),
        created_at: typeof src.created_at === 'string' ? src.created_at : null,
      };
    }),
  };
}

// 保存为新版本
export async function addDocumentVersion(
  documentId: number,
  payload: { content: string; note?: string; createdBy?: string },
): Promise<{ version: DocumentVersion | null }> {
  const data = await requestJson<{ version?: unknown }>(`/documents/${documentId}/versions/create.json`, {
    method: 'POST',
    body: JSON.stringify({
      content: payload.content,
      note: payload.note ?? '',
      created_by: payload.createdBy ?? '',
    }),
  });
  return { version: normalizeVersion(data.version) };
}

// 删除文档（连带全部版本）
export async function deleteDocument(documentId: number): Promise<void> {
  await requestJson(`/documents/${documentId}.json`, { method: 'DELETE' });
}
