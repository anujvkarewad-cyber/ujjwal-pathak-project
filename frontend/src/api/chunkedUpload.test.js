// stageFile — chunked staging client (mocked fetch, no network).
import { stageFile } from './chunkedUpload';

const makeFile = (size) => ({
  size,
  name: 'paper.pdf',
  type: 'application/pdf',
  slice: (start, end) => ({ size: Math.max(0, end - start), __slice: [start, end] }),
});

const jsonResponse = (body, ok = true, status = 200) => ({
  ok,
  status,
  json: async () => body,
});

describe('stageFile', () => {
  let calls;
  let handlers;

  beforeEach(() => {
    calls = [];
    handlers = {};
    global.fetch = jest.fn((url, opts = {}) => {
      calls.push({ url: String(url), opts });
      const key = `${opts.method || 'GET'} ${String(url)}`;
      const handler = handlers[key];
      if (!handler) throw new Error(`Unexpected request: ${key}`);
      return Promise.resolve(handler());
    });
  });

  afterEach(() => {
    delete global.fetch;
  });

  it('uploads every chunk and resolves the stagedId', async () => {
    handlers['POST /api/uploads/init'] = () =>
      jsonResponse({ uploadId: 'abc123', chunkSize: 4, chunks: 2 });
    handlers['PUT /api/uploads/abc123/chunks/0'] = () =>
      jsonResponse({ done: false, received: 1, chunks: 2 });
    handlers['PUT /api/uploads/abc123/chunks/1'] = () =>
      jsonResponse({ done: true, stagedId: 'abc123', bytes: 5 });

    const progress = [];
    const stagedId = await stageFile(makeFile(5), {
      onProgress: (loaded, total) => progress.push([loaded, total]),
    });

    expect(stagedId).toBe('abc123');
    const puts = calls.filter((c) => c.opts.method === 'PUT');
    expect(puts).toHaveLength(2);
    expect(progress).toEqual([[4, 5], [5, 5]]);
    // No abort on success.
    expect(calls.some((c) => c.opts.method === 'DELETE')).toBe(false);
  });

  it('surfaces the server detail when init fails and aborts nothing', async () => {
    handlers['POST /api/uploads/init'] = () =>
      jsonResponse({ detail: 'File is larger than the 4 GB server ceiling.' }, false, 413);

    await expect(stageFile(makeFile(10))).rejects.toThrow('4 GB server ceiling');
    expect(calls.filter((c) => c.opts.method === 'PUT')).toHaveLength(0);
  });

  it('aborts the session when a chunk fails', async () => {
    handlers['POST /api/uploads/init'] = () =>
      jsonResponse({ uploadId: 'xyz', chunkSize: 4, chunks: 3 });
    handlers['PUT /api/uploads/xyz/chunks/0'] = () =>
      jsonResponse({ done: false, received: 1, chunks: 3 });
    handlers['PUT /api/uploads/xyz/chunks/1'] = () =>
      jsonResponse({ detail: 'Chunk must be exactly 4 bytes for index 1.' }, false, 400);
    handlers['DELETE /api/uploads/xyz'] = () => jsonResponse({ ok: true });

    await expect(stageFile(makeFile(10))).rejects.toThrow('exactly 4 bytes');
    expect(calls.some((c) => c.opts.method === 'DELETE' && c.url.includes('xyz'))).toBe(true);
  });

  it('rejects empty files without touching the network', async () => {
    await expect(stageFile(makeFile(0))).rejects.toThrow('Choose a file first.');
    expect(calls).toHaveLength(0);
  });
});
