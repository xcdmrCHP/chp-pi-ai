// 文档 API：版本归一化、请求形状
import { describe, expect, it, vi, beforeEach } from 'vitest';

const { requestJsonMock } = vi.hoisted(() => ({ requestJsonMock: vi.fn() }));

vi.mock('../../api', () => ({
  requestJson: requestJsonMock,
  withSearch: (path: string, params: Record<string, unknown>) => {
    const search = new URLSearchParams();
    for (const [k, v] of Object.entries(params)) {
      if (v !== undefined && v !== null) search.set(k, String(v));
    }
    const q = search.toString();
    return q ? `${path}?${q}` : path;
  },
}));

import { addDocumentVersion, createDocument, getDocument } from '../documents';

describe('documents api', () => {
  beforeEach(() => requestJsonMock.mockReset());

  it('创建文档同时返回第 1 版', async () => {
    requestJsonMock.mockResolvedValue({
      document: { id: 1, project_id: 2, title: 't' },
      version: { id: 1, document_id: 1, version_no: 1, content: 'v1' },
    });
    const r = await createDocument(2, { title: 't', content: 'v1' });
    expect(r.version?.version_no).toBe(1);
    const [path, init] = requestJsonMock.mock.calls[0];
    expect(path).toBe('/projects/2/documents/create.json');
    expect(JSON.parse(init.body)).toMatchObject({ title: 't', content: 'v1' });
  });

  it('读取历史版本带上 version 参数', async () => {
    requestJsonMock.mockResolvedValue({ document: { id: 1 }, version: { id: 2, version_no: 3 }, versions: [] });
    await getDocument(1, 3);
    expect(requestJsonMock.mock.calls[0][0]).toBe('/documents/1.json?version=3');
  });

  it('保存新版本携带正文与说明', async () => {
    requestJsonMock.mockResolvedValue({ version: { id: 5, document_id: 1, version_no: 2 } });
    const r = await addDocumentVersion(1, { content: 'v2', note: 'fix' });
    expect(r.version?.version_no).toBe(2);
    const [path, init] = requestJsonMock.mock.calls[0];
    expect(path).toBe('/documents/1/versions/create.json');
    expect(JSON.parse(init.body)).toMatchObject({ content: 'v2', note: 'fix' });
  });
});
