// Chunked file staging — lifts the ~20 MB single-request transport ceiling.
//
// Protocol (backend/routers/chunked_uploads.py):
//   POST /api/uploads/init        {size, name, mime} -> {uploadId, chunkSize, chunks}
//   PUT  /api/uploads/{id}/chunks/{i}   raw slice     -> {done} (last chunk)
//   flow endpoints then accept {stagedId: uploadId} instead of inline base64.
//
// Staged files expire after 15 minutes; auth is enforced by the flow endpoint
// that consumes the stagedId, not here.

const CHUNK_SIZE_FALLBACK = 8 * 1024 * 1024;

/**
 * Upload `file` in chunks and resolve to its stagedId.
 * @param {File} file
 * @param {{ onProgress?: (loaded: number, total: number) => void, baseUrl?: string }} [opts]
 * @returns {Promise<string>} stagedId
 */
export async function stageFile(file, { onProgress, baseUrl = '' } = {}) {
  if (!file || typeof file.size !== 'number' || file.size < 1) {
    throw new Error('Choose a file first.');
  }
  const initRes = await fetch(`${baseUrl}/api/uploads/init`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      size: file.size,
      name: file.name || 'file',
      mime: file.type || 'application/pdf',
    }),
  });
  const init = await initRes.json().catch(() => ({}));
  if (!initRes.ok) {
    throw new Error(init?.detail || `Upload could not start (HTTP ${initRes.status})`);
  }
  const { uploadId, chunkSize = CHUNK_SIZE_FALLBACK, chunks } = init;

  try {
    for (let index = 0; index < chunks; index += 1) {
      const start = index * chunkSize;
      const blob = file.slice(start, Math.min(start + chunkSize, file.size));
      const res = await fetch(`${baseUrl}/api/uploads/${uploadId}/chunks/${index}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/octet-stream' },
        body: blob,
      });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(body?.detail || `Chunk ${index + 1}/${chunks} failed (HTTP ${res.status})`);
      }
      if (onProgress) onProgress(Math.min(start + blob.size, file.size), file.size);
      if (body.done && body.stagedId) return body.stagedId;
    }
    // Server said "done" on the final chunk; if it never did, surface it.
    throw new Error('Upload finished unexpectedly. Try again.');
  } catch (err) {
    // Best-effort abort so partial parts do not linger until TTL.
    fetch(`${baseUrl}/api/uploads/${uploadId}`, { method: 'DELETE' }).catch(() => {});
    throw err;
  }
}
