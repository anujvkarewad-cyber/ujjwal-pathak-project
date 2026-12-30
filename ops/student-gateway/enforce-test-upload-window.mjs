import { readFile, writeFile } from "node:fs/promises";

const [root = "."] = process.argv.slice(2);
const file = (...parts) => `${root.replace(/\/$/, "")}/${parts.join("/")}`;
async function edit(path, pairs) {
  const filename = file(path);
  let text = await readFile(filename, "utf8");
  for (const [label, from, to] of pairs) {
    if (text.includes(to)) continue;
    const count = text.split(from).length - 1;
    if (count !== 1)
      throw new Error(`${path}: expected one ${label} anchor, found ${count}`);
    text = text.replace(from, to);
  }
  await writeFile(filename, text);
}
async function editOneOf(path, label, pairs) {
  const filename = file(path);
  let text = await readFile(filename, "utf8");
  if (pairs.some(([, to]) => text.includes(to))) return;
  const matches = pairs.filter(([from]) => text.includes(from));
  if (matches.length !== 1)
    throw new Error(
      `${path}: expected one ${label} variant, found ${matches.length}`,
    );
  text = text.replace(matches[0][0], matches[0][1]);
  await writeFile(filename, text);
}

// Web currently uses /api/upload's chunk transport. testId is carried in the
// chunk session metadata and becomes X-Test-Id at the final relay dispatch.
await edit("app.js", [
  [
    "web upload passes test ID",
    "          file, btn, progDiv, errDiv, uploadCurrent,\n          onDone: (url) => {",
    "          file, btn, progDiv, errDiv, uploadCurrent, testId: String(meta.testId || test.testId || test.id || ''),\n          onDone: (url) => {",
  ],
  [
    "web upload signature accepts test ID",
    "function startAnswerUpload({ file, btn, progDiv, errDiv, uploadCurrent, onDone }) {",
    "function startAnswerUpload({ file, btn, progDiv, errDiv, uploadCurrent, testId, onDone }) {",
  ],
  [
    "chunk session carries test ID",
    "    xhr.setRequestHeader('X-Session-Password', actor?.password || '');\n    xhr.setRequestHeader('X-File-Name',",
    "    xhr.setRequestHeader('X-Session-Password', actor?.password || '');\n    xhr.setRequestHeader('X-Test-Id', String(testId || ''));\n    xhr.setRequestHeader('X-File-Name',",
  ],
  [
    "web upload status respects the backend window and late reopen",
    `    const uploadAllowed = () =>\n      answerUploadedNow() ? meta.answerUploadAllowed === true : meta.answerUploadAllowed !== false;`,
    `    const uploadAllowed = () =>\n      answerUploadedNow() ? meta.answerUploadAllowed === true :\n        meta.answerUploadAllowed !== false &&\n        ((meta.readOnly !== true && meta.status !== 'closed') || meta.lateUploadAllowed === true);`,
  ],
  [
    "web renders backend error",
    "showFailure('Upload could not be confirmed. Keep the original file and try again.'); return;",
    "showFailure(data?.detail || data?.error || 'Upload could not be confirmed. Keep the original file and try again.'); return;",
  ],
  [
    "web accepts backend URL response",
    "const result = data?.result;",
    "const result = data?.url || data?.result;",
  ],
]);

// The gateway relay itself must use the authoritative API. The old Apps Script
// action does not check test windows. The backend endpoint applies window and
// makeup-time checks before persisting the file.
const answerLib = `/** Deadline-enforced answer sheet relay for paper tests. */
export const MAX_ANSWER_BYTES = 34 * 1024 * 1024;
const ALLOWED = new Set(['application/pdf', 'image/jpeg', 'image/png', 'image/webp']);

export async function handleAnswerUpload({ method, headers, readBody, mentorApiUrl }) {
  if (method !== 'PUT') return { status: 405, body: { error: 'PUT required' } };
  const length = Number(headers['content-length'] || 0);
  if (length > MAX_ANSWER_BYTES) return { status: 413, body: { error: 'Answer sheet exceeds the 34 MB relay limit.' } };
  const bytes = await readBody(MAX_ANSWER_BYTES + 1);
  return processAnswerUpload({ headers, bytes, mentorApiUrl });
}

export async function processAnswerUpload({ headers, bytes, mentorApiUrl }) {
  const studentId = String(headers['x-student-id'] || '').trim().toUpperCase();
  const password = String(headers['x-session-password'] || '');
  const testId = String(headers['x-test-id'] || '').trim();
  const requestedMime = String(headers['content-type'] || '').split(';')[0].trim().toLowerCase();
  const rawName = String(headers['x-file-name'] || 'answer');
  let decodedName;
  try { decodedName = decodeURIComponent(rawName); } catch { decodedName = rawName; }
  const extension = decodedName.split('.').pop().toLowerCase();
  const extensionMime = { pdf: 'application/pdf', jpg: 'image/jpeg', jpeg: 'image/jpeg', png: 'image/png', webp: 'image/webp' }[extension];
  const mimeType = requestedMime === 'application/octet-stream' || !requestedMime ? (extensionMime || requestedMime) : requestedMime;
  if (!/^[A-Z0-9_-]{3,32}$/.test(studentId)) return { status: 400, body: { error: 'Invalid student ID' } };
  if (!password) return { status: 400, body: { error: 'Login required.' } };
  if (testId.length < 2 || testId.length > 96) return { status: 400, body: { error: 'Invalid test ID.' } };
  if (!ALLOWED.has(mimeType)) return { status: 415, body: { error: 'Only PDF, JPEG, PNG or WebP answers are accepted' } };
  if (!bytes?.length || bytes.length > MAX_ANSWER_BYTES) return { status: 413, body: { error: 'Answer sheet must be between 1 byte and 34 MB.' } };
  const filename = decodedName.split(/[\\\\/]/).pop().replace(/[^a-zA-Z0-9._-]/g, '_').slice(0, 180);
  // Use the same canonical backend origin as the student test client. The
  // gateway's legacy MENTOR_API_URL can be unset or point at the Apps Script
  // relay host; that caused the browser to receive a generic 503.
  const base = 'https://ujjwal-pathak-app-566076646952.asia-south1.run.app';
  let stagedId = null;
  try {
    let payload;
    if (bytes.length <= 20 * 1024 * 1024) {
      payload = { studentId, password, testId, base64: Buffer.from(bytes).toString('base64'), mimeType, filename };
    } else {
      const initRes = await fetch(base + '/api/uploads/init', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ size: bytes.length, name: filename, mime: mimeType }), signal: AbortSignal.timeout(120000) });
      const plan = await initRes.json().catch(() => ({}));
      if (!initRes.ok || !plan.uploadId || !plan.chunkSize) return { status: initRes.status || 502, body: { error: plan.detail || plan.error || 'Could not stage answer sheet.' } };
      stagedId = plan.uploadId;
      for (let i = 0; i < plan.chunks; i += 1) {
        const chunk = bytes.subarray(i * plan.chunkSize, Math.min((i + 1) * plan.chunkSize, bytes.length));
        const chunkRes = await fetch(base + '/api/uploads/' + encodeURIComponent(stagedId) + '/chunks/' + i, { method: 'PUT', headers: { 'Content-Type': 'application/octet-stream' }, body: chunk, signal: AbortSignal.timeout(120000) });
        const chunkData = await chunkRes.json().catch(() => ({}));
        if (!chunkRes.ok) return { status: chunkRes.status, body: { error: chunkData.detail || chunkData.error || 'Answer upload chunk failed.' } };
      }
      payload = { studentId, password, testId, stagedId, mimeType, filename };
    }
    const response = await fetch(base + '/api/student-tests/upload', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload), signal: AbortSignal.timeout(120000) });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) return { status: response.status, body: { error: body.detail || body.error || 'Upload rejected.' } };
    if (body.ok !== true || typeof body.url !== 'string' || !body.url.trim()) return { status: 502, body: { error: 'Upload could not be confirmed. Keep your original file.' } };
    return { status: 200, body: { ok: true, url: body.url, result: body.url } };
  } catch (err) {
    console.error('[answer] protected backend relay failed:', err?.name || 'Error');
    return { status: 503, body: { error: 'Upload service is unavailable. Keep your original file and retry.' } };
  } finally {
    if (stagedId) fetch(base + '/api/uploads/' + encodeURIComponent(stagedId), { method: 'DELETE' }).catch(() => {});
  }
}
`;
await writeFile(file("lib/answer-upload.js"), answerLib);
await edit("server.js", [
  [
    "answer upload limit error matches relay cap",
    'sendJson(res, 413, { error: "Answer sheet must be 10 MB or smaller" });',
    'sendJson(res, 413, { error: "Answer sheet must be 34 MB or smaller" });',
  ],
]);

await edit("test/student-test-upload-status.test.mjs", [
  [
    "web upload status test matches late-reopen gate",
    "assert.match(app, /answerUploadedNow\\(\\) \\? meta\\.answerUploadAllowed === true : meta\\.answerUploadAllowed !== false/);",
    "assert.match(app, /answerUploadedNow\\(\\) \\? meta\\.answerUploadAllowed === true :/);\n  assert.match(app, /meta\\.lateUploadAllowed === true/);",
  ],
]);

await writeFile(file("test/answer-upload.test.mjs"), `import assert from 'node:assert/strict';
import test from 'node:test';
import { handleAnswerUpload, MAX_ANSWER_BYTES } from '../lib/answer-upload.js';

const FILE = Buffer.from('synthetic-answer-sheet-bytes');
const BACKEND = 'https://ujjwal-pathak-app-566076646952.asia-south1.run.app';

async function exercise({ method = 'PUT', mime = 'application/pdf', studentId = 'UMP0001', password = 'synthetic-password', testId = 'paper-test', bytes = FILE, contentLength = bytes.length, plan = null, upstream = { ok: true, url: '/api/student-tests/answer-sheet/AS-test' } } = {}) {
  const calls = [];
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, init = {}) => {
    calls.push({ url: String(url), init });
    if (String(url).endsWith('/api/uploads/init')) return { ok: true, json: async () => plan || { uploadId: 'stage-test', chunkSize: bytes.length, chunks: 1 } };
    if (String(url).includes('/api/uploads/stage-test/chunks/')) return { ok: true, json: async () => ({ ok: true }) };
    if (String(url).endsWith('/api/uploads/stage-test')) return { ok: true, json: async () => ({ ok: true }) };
    return { ok: upstream.ok, status: upstream.ok ? 200 : 409, json: async () => upstream };
  };
  let read = false;
  try {
    const response = await handleAnswerUpload({
      method,
      headers: {
        'content-length': String(contentLength),
        'content-type': mime,
        'x-student-id': studentId,
        'x-session-password': password,
        'x-test-id': testId,
        'x-file-name': encodeURIComponent('answer.pdf'),
      },
      readBody: async () => { read = true; return bytes; },
      mentorApiUrl: 'ignored-old-config.invalid',
    });
    return { response, calls, wasRead: read };
  } finally {
    globalThis.fetch = originalFetch;
  }
}

test('rejects non-PUT requests before reading or contacting the backend', async () => {
  const h = await exercise({ method: 'POST' });
  assert.equal(h.response.status, 405);
  assert.equal(h.wasRead, false);
  assert.equal(h.calls.length, 0);
});

test('enforces relay size before reading the request body', async () => {
  const h = await exercise({ contentLength: MAX_ANSWER_BYTES + 1 });
  assert.equal(h.response.status, 413);
  assert.equal(h.wasRead, false);
  assert.equal(h.calls.length, 0);
});

test('rejects missing student credentials before relay', async () => {
  const badId = await exercise({ studentId: 'x' });
  assert.equal(badId.response.status, 400);
  assert.equal(badId.calls.length, 0);
  const noPassword = await exercise({ password: '' });
  assert.equal(noPassword.response.status, 400);
  assert.equal(noPassword.calls.length, 0);
});

test('rejects missing test ID and unsupported MIME before relay', async () => {
  const missing = await exercise({ testId: '' });
  assert.equal(missing.response.status, 400);
  assert.equal(missing.calls.length, 0);
  const unsupported = await exercise({ mime: 'image/heic' });
  assert.equal(unsupported.response.status, 415);
  assert.equal(unsupported.calls.length, 0);
});

test('forwards PDF, JPEG, PNG and WebP to the protected upload API', async () => {
  for (const mime of ['application/pdf', 'image/jpeg', 'image/png', 'image/webp']) {
    const h = await exercise({ mime });
    assert.equal(h.response.status, 200, mime);
    assert.equal(h.response.body.ok, true, mime);
    assert.equal(h.response.body.url, '/api/student-tests/answer-sheet/AS-test', mime);
    assert.equal(h.calls.length, 1, mime);
    assert.equal(h.calls[0].url, BACKEND + '/api/student-tests/upload', mime);
    const payload = JSON.parse(h.calls[0].init.body);
    assert.equal(payload.testId, 'paper-test', mime);
    assert.equal(payload.studentId, 'UMP0001', mime);
    assert.equal(payload.mimeType, mime, mime);
    assert.equal(Buffer.from(payload.base64, 'base64').equals(FILE), true, mime);
  }
});

test('infers PDF MIME when a browser provides only a generic content type', async () => {
  const h = await exercise({ mime: 'application/octet-stream' });
  assert.equal(h.response.status, 200);
  assert.equal(JSON.parse(h.calls[0].init.body).mimeType, 'application/pdf');
});

test('stages files above the inline threshold, then finalizes with test-scoped credentials', async () => {
  const large = Buffer.alloc(20 * 1024 * 1024 + 1, 7);
  const h = await exercise({ bytes: large, contentLength: large.length });
  assert.equal(h.response.status, 200);
  assert.equal(h.calls[0].url, BACKEND + '/api/uploads/init');
  assert.equal(h.calls[1].url, BACKEND + '/api/uploads/stage-test/chunks/0');
  const finalCall = h.calls.find((call) => call.url.endsWith('/api/student-tests/upload'));
  assert.ok(finalCall);
  const payload = JSON.parse(finalCall.init.body);
  assert.equal(payload.stagedId, 'stage-test');
  assert.equal(payload.testId, 'paper-test');
  assert.equal(payload.base64, undefined);
});

test('does not claim success if the protected backend rejects the upload', async () => {
  const h = await exercise({ upstream: { ok: false, detail: 'test window closed' } });
  assert.equal(h.response.status, 409);
  assert.match(h.response.body.error, /test window closed/);
});
`);

await edit("mobile/src/services/mentorTests.ts", [
  [
    "mobile documents the protected answer-upload path",
    `/**
 * Native Mentor Tests flow (v1.15.0).
 * Mirrors the web contracts exactly:
 *  - Python backend: POST /api/student-tests/list|paper|submit with {studentId, password}
 *  - Apps Script:    {action:'student.test.uploadSubmission', payload:{base64,mimeType,filename}}
 *                    {action:'student.test.record', payload:{...}} (fire-and-forget sheet row)
 * React Native has no CORS, so both are called directly (no /api/proxy hop).
 */`,
    `/**
 * Native Mentor Tests flow (v1.15.0).
 * Student-test reads, marks, and answer-sheet writes use the authenticated
 * Python backend; only the non-blocking mentor sheet-row record still uses
 * Apps Script. Student uploads carry a test ID and honor backend upload rules.
 */`,
  ],
  [
    "mobile uploader documents backend route",
    "/** Direct Apps Script base64 upload (same payload shape as the web app). Returns the Drive share URL. */",
    "/** Authenticated paper-test answer upload; returns the server-confirmed file URL. */",
  ],
  [
    "mobile resolves relative uploaded-sheet URLs for native viewing",
    "  const uploadedAnswerUrl = str(src?.uploadedAnswerUrl);\n  return {",
    "  const uploadedAnswerUrl = str(src?.uploadedAnswerUrl);\n  const resolvedUploadedAnswerUrl = uploadedAnswerUrl?.startsWith('/') ? `${PYTHON_BACKEND}${uploadedAnswerUrl}` : uploadedAnswerUrl;\n  return {",
  ],
  [
    "mobile maps the resolved uploaded-sheet URL",
    "    uploadedAnswerUrl,\n    uploadedAnswerFilename:",
    "    uploadedAnswerUrl: resolvedUploadedAnswerUrl,\n    uploadedAnswerFilename:",
  ],
  [
    "mobile uploader accepts test ID",
    "export async function uploadAnswerSheet(opts: {\n  base64: string;",
    "export async function uploadAnswerSheet(opts: {\n  testId: string;\n  base64: string;",
  ],
  [
    "mobile validates and normalizes supported answer MIME types",
    "  if (!await stillOwner()) throw new Error('Session changed. Keep the original file.');\n  // This preserves the existing Script wire contract, NOT proof of Script-side\n  // authentication/private ACLs. Those require the authoritative source.",
    "  if (!await stillOwner()) throw new Error('Session changed. Keep the original file.');\n  const declaredMime = String(opts.mimeType || '').split(';')[0].trim().toLowerCase();\n  const extension = String(opts.filename || '').split('.').pop()?.toLowerCase() || '';\n  const byExtension: Record<string, string> = { pdf: 'application/pdf', jpg: 'image/jpeg', jpeg: 'image/jpeg', png: 'image/png', webp: 'image/webp' };\n  const mimeType = declaredMime && declaredMime !== 'application/octet-stream' ? declaredMime : (byExtension[extension] || declaredMime);\n  if (!['application/pdf', 'image/jpeg', 'image/png', 'image/webp'].includes(mimeType)) {\n    throw new Error('Unsupported answer sheet. Use PDF, JPEG, PNG, or WebP.');\n  }\n  // The old Apps Script contract is intentionally replaced by the authenticated backend endpoint below.",
  ],
  [
    "mobile uses the authoritative backend upload endpoint",
    "    res = await fetch(APPS_SCRIPT_URL, {\n      method: 'POST', body: JSON.stringify({ action: 'student.test.uploadSubmission', payload: opts }),\n      signal: controller.signal,\n    });",
    "    res = await fetch(PYTHON_BACKEND + '/api/student-tests/upload', {\n      method: 'POST', headers: { 'Content-Type': 'application/json' },\n      body: JSON.stringify({ ...actor, testId: opts.testId, base64: opts.base64, mimeType, filename: opts.filename }),\n      signal: controller.signal,\n    });",
  ],
  [
    "mobile removes obsolete direct Apps Script upload commentary",
    "  // Apps Script converts the base64 payload server-side and can be slow on\n  // mobile networks; bound the wait so a stalled connection surfaces as an\n  // actionable error instead of an endless spinner (previously: forever).",
    "  // Keep the same bounded wait for the protected backend round-trip so a stalled\n  // connection surfaces as an actionable error instead of an endless spinner.",
  ],
  [
    "mobile exposes backend upload errors",
    "    throw new Error('Upload could not be confirmed. Keep the original file and check before retrying.');",
    "    throw new Error(String(data?.detail || data?.error || 'Upload could not be confirmed. Keep the original file and check before retrying.'));",
  ],
  [
    "mobile response accepts backend URL",
    "  const result = data?.result;\n  const url = typeof result === 'string' ? result : result?.url;",
    "  const result = data?.url || data?.result;\n  const url = typeof result === 'string' ? result : result?.url;",
  ],
  [
    "mobile makes backend-relative upload URL absolute for native use",
    "  return url;\n\n}\n\nexport async function submitSelfMarks",
    "  return url.startsWith('/') ? `${PYTHON_BACKEND}${url}` : url;\n\n}\n\nexport async function submitSelfMarks",
  ],
]);

await edit("test/answer-upload-boundary.test.mjs", [
  [
    "web regression passes test ID through upload",
    "context.startAnswerUpload({file:context.file,btn:context.btn,progDiv:context.progDiv,errDiv:context.errDiv,uploadCurrent:context.uploadCurrent,onDone:context.onDone});",
    "context.startAnswerUpload({file:context.file,btn:context.btn,progDiv:context.progDiv,errDiv:context.errDiv,uploadCurrent:context.uploadCurrent,testId:'paper-test',onDone:context.onDone});",
  ],
  [
    "web regression captures request headers",
    "let calls=0,renders=0;const sent=[];",
    "let calls=0,renders=0;const sent=[],requests=[];",
  ],
  [
    "web regression records XHR request",
    "calls++;sent.push(body);",
    "calls++;sent.push(body);requests.push(this);",
  ],
  [
    "web regression exposes request for assertions",
    "return{...context,calls,renders,fill,textEl,sent,state};",
    "return{...context,calls,renders,fill,textEl,sent,requests,state};",
  ],
]);
await edit("test/answer-upload-boundary.test.mjs", [
  [
    "web regression asserts test ID header",
    "test('sends the raw file to the same-origin relay, never base64',async()=>{",
    "test('sends the raw file to the same-origin relay with test ID, never base64',async()=>{const h=await run({result:{url:'https://synthetic.invalid/file'}});assert.equal(h.requests[0].headers['X-Test-Id'],'paper-test');assert.equal(h.requests[0].url,'/api/answer-upload');assert.equal(h.sent[0],h.file);});\ntest('sends the raw file to the same-origin relay, never base64',async()=>{",
  ],
]);

await edit("mobile/test/answer-upload-boundary.test.cjs", [
  [
    "mobile regression captures request",
    "function harness(packet,status=200,change=false,missing=false){let epoch=0,calls=0,actor=",
    "function harness(packet,status=200,change=false,missing=false){let epoch=0,calls=0,last=null,actor=",
  ],
  [
    "mobile regression captures URL and body",
    "fetch:async()=>{calls++;if(change){",
    "fetch:async(url,init)=>{calls++;last={url,init};if(change){",
  ],
  [
    "mobile regression exposes captured request",
    "return{run:()=>e.uploadAnswerSheet({base64:'c3ludGhldGlj',filename:'synthetic.pdf',mimeType:'application/pdf'}),calls:()=>calls};}",
    "return{run:()=>e.uploadAnswerSheet({testId:'test-closed',base64:'c3ludGhldGlj',filename:'synthetic.pdf',mimeType:'application/pdf'}),calls:()=>calls,last:()=>last};}",
  ],
  [
    "mobile regression asserts backend rejection detail is actionable",
    "test('answer upload non200 never confirms a returned URL',async()=>{const h=harness({result:{url:'https://synthetic.invalid/file'}},403);await assert.rejects(h.run());assert.equal(h.calls(),1);});",
    "test('answer upload surfaces backend window rejection without confirming a URL',async()=>{const h=harness({detail:'The test window is closed.'},409);await assert.rejects(h.run(),/test window is closed/i);assert.equal(h.calls(),1);});\ntest('answer upload non200 never confirms a returned URL',async()=>{const h=harness({result:{url:'https://synthetic.invalid/file'}},403);await assert.rejects(h.run());assert.equal(h.calls(),1);});",
  ],
  [
    "mobile regression asserts protected upload payload",
    "for(const packet of [{result:{url:'https://synthetic.invalid/file'}},{result:'https://synthetic.invalid/file'}])test('existing confirmed answer upload formats preserved',async()=>{const h=harness(packet);assert.equal(await h.run(),'https://synthetic.invalid/file');assert.equal(h.calls(),1);});",
    "test('mobile upload posts test-scoped payload to protected backend',async()=>{const h=harness({ok:true,url:'https://synthetic.invalid/file'});assert.equal(await h.run(),'https://synthetic.invalid/file');const r=h.last();assert.ok(r.url.endsWith('/api/student-tests/upload'));assert.equal(r.init.method,'POST');const body=JSON.parse(r.init.body);assert.equal(body.testId,'test-closed');assert.equal(body.base64,'c3ludGhldGlj');assert.equal(body.filename,'synthetic.pdf');assert.equal(body.mimeType,'application/pdf');assert.equal(r.url.includes('script.google.com'),false);});\ntest('mobile resolves backend-relative uploaded-sheet URL',async()=>{const h=harness({ok:true,url:'/api/student-tests/answer-sheet/AS-test'});assert.equal(await h.run(),'https://ujjwal-pathak-app-566076646952.asia-south1.run.app/api/student-tests/answer-sheet/AS-test');});\nfor(const packet of [{result:{url:'https://synthetic.invalid/file'}},{result:'https://synthetic.invalid/file'}])test('existing confirmed answer upload formats preserved',async()=>{const h=harness(packet);assert.equal(await h.run(),'https://synthetic.invalid/file');assert.equal(h.calls(),1);});",
  ],
]);

// The current mobile screen already derives uploadOpen from authoritative
// backend permissions and renders either the picker or the closed-window state.
// Keep that UI intact; only ensure its upload request includes the active test ID.
await editOneOf(
  "mobile/src/screens/MentorTestScreen.tsx",
  "mobile passes test ID",
  [[
    "const url = await uploadAnswerSheet({ base64, mimeType: mime, filename: name });",
    "const url = await uploadAnswerSheet({ testId, base64, mimeType: mime, filename: name });",
  ]],
);

// A Drive URL returned by the legacy transport is not a submission record. Keep
// the native screen server-driven: refresh must replace (not merge with) local
// state, and a newly uploaded sheet is shown only after the backend confirms it.
await edit("mobile/src/screens/MentorTestScreen.tsx", [
  [
    "mobile refresh uses only authoritative upload state",
    `  /** Best-effort re-sync with the server after an upload/marks submit.
   *  Local state already reflects the action; a failed refresh never rolls it back. */
  const refreshMeta = async () => {
    try {
      const m = await getPaperMeta(testId);
      setMeta(m);
      if (m.previousEvaluation) setEvaluated(m.previousEvaluation);
      if (m.uploadedAnswerUrl) setUploadedUrl((current) => current || m.uploadedAnswerUrl || '');
      if (m.selfMarksSubmitted && !m.previousEvaluation) {
        setSelfSubmitted((current) => current || { marks: m.selfMarks, remarks: m.selfRemarks });
      }
    } catch {
      /* keep the locally confirmed state */
    }
  };`,
    `  /** Re-sync with the server after an upload/marks submit.
   *  Only a server response can establish or clear the saved sheet. */
  const refreshMeta = async () => {
    try {
      const m = await getPaperMeta(testId);
      setMeta(m);
      if (m.previousEvaluation) setEvaluated(m.previousEvaluation);
      // Replace, rather than merge with, any local value. A stale Drive URL
      // must never survive a server response that has no saved upload.
      setUploadedUrl(m.uploadedAnswerUrl || '');
      if (m.selfMarksSubmitted && !m.previousEvaluation) {
        setSelfSubmitted((current) => current || { marks: m.selfMarks, remarks: m.selfRemarks });
      }
      return m;
    } catch {
      // Keep the last server-confirmed state; never promote a local URL.
      return null;
    }
  };`,
  ],
  [
    "mobile uploaded state requires a server record",
    "  const answerUploaded = Boolean(uploadedUrl) || meta?.answerSheetUploaded === true;",
    "  const answerUploaded = meta?.answerSheetUploaded === true || Boolean(meta?.uploadedAnswerUrl);",
  ],
  [
    "mobile marks documentation requires explicit backend permission",
    `  // Upload status and marks permissions are separate gates:
  //  - upload re-opens only on an explicit answerUploadAllowed (late reopen);
  //  - marks open on explicit permission, or legacy unlock (uploaded/submitted/evaluated).`,
    `  // Upload status and marks permissions are separate gates:
  //  - upload re-opens only on an explicit answerUploadAllowed (late reopen);
  //  - marks open only when the backend explicitly allows marks submission.`,
  ],
  [
    "mobile marks require explicit backend permission",
    `  const marksOpen =
    meta?.marksSubmissionAllowed !== false &&
    (meta?.marksSubmissionAllowed === true || answerUploaded || Boolean(selfSubmitted) || Boolean(evaluated));`,
    "  const marksOpen = meta?.marksSubmissionAllowed === true;",
  ],
  [
    "mobile upload waits for authoritative confirmation",
    `      const url = await uploadAnswerSheet({ testId, base64, mimeType: mime, filename: name });
      setUploadedUrl(url);
      // Pull the authoritative upload status/permissions from the server so
      // the form state (uploaded, late-reopen, filename) matches the backend.
      void refreshMeta();`,
    `      await uploadAnswerSheet({ testId, base64, mimeType: mime, filename: name });
      const refreshed = await refreshMeta();
      if (!refreshed || (!refreshed.answerSheetUploaded && !refreshed.uploadedAnswerUrl)) {
        throw new Error('Upload was not confirmed on the server. Keep the original file and try again.');
      }`,
  ],
  [
    "mobile marks submission omits local answer URL",
    "      await submitSelfMarks({ testId, selfMarks: marks, remarks, answerUrl: uploadedUrl || undefined });",
    "      await submitSelfMarks({ testId, selfMarks: marks, remarks });",
  ],
]);

// The submit service must not forward a caller-supplied link either. The backend
// resolves the saved upload, and the optional mentor sheet-row record uses the
// URL returned by that authoritative submit response.
await edit("mobile/src/services/mentorTests.ts", [
  [
    "mobile submit documents ignored legacy URL",
    "  /** Optional — the backend can resolve the link from the saved upload itself. */",
    "  /** Legacy input is ignored; the backend resolves the saved upload itself. */",
  ],
  [
    "mobile submit does not forward caller URL",
    `    // Only attach a link we actually have; never send an empty string that
    // could overwrite the server-side saved upload reference.
    ...(opts.answerUrl && opts.answerUrl.trim() ? { answerUrl: opts.answerUrl } : {}),`,
    `    // The backend resolves the saved upload itself. Caller-supplied links are
    // deliberately ignored: they are not proof of a backend-recorded sheet.`,
  ],
  [
    "mobile mentor record uses server submit URL",
    "          answerUrl: opts.answerUrl || '',",
    "          answerUrl: res?.answerUrl || '',",
  ],
]);

// Keep the mobile contract tests aligned with the fail-closed behavior.
await edit("mobile/test/student-test-upload-status.test.cjs", [
  [
    "mobile contract rejects caller URL forwarding",
    "  assert.equal(again.body.answerUrl, 'https://drive.google.com/file/d/STUDENT-SHEET/view');",
    "  assert.equal('answerUrl' in again.body, false, 'a client-supplied link is not submission proof');",
  ],
  [
    "mobile contract requires server upload state",
    String.raw`  assert.match(source, /const answerUploaded = Boolean\(uploadedUrl\) \|\| meta\?\.answerSheetUploaded === true;/);`,
    String.raw`  assert.match(source, /const answerUploaded = meta\?\.answerSheetUploaded === true \|\| Boolean\(meta\?\.uploadedAnswerUrl\);/);`,
  ],
  [
    "mobile contract requires explicit marks permission",
    String.raw`  assert.match(source, /meta\?\.marksSubmissionAllowed !== false/);`,
    String.raw`  assert.match(source, /const marksOpen = meta\?\.marksSubmissionAllowed === true;/);`,
  ],
  [
    "mobile contract removes legacy marks fallback",
    String.raw`  assert.match(source, /meta\?\.marksSubmissionAllowed === true \|\| answerUploaded/);`,
    String.raw`  assert.doesNotMatch(source, /meta\?\.marksSubmissionAllowed !== false/);`,
  ],
  [
    "mobile contract omits answer URL from screen submit",
    String.raw`  assert.match(source, /answerUrl: uploadedUrl \|\| undefined/);`,
    String.raw`  assert.match(source, /await submitSelfMarks\(\{ testId, selfMarks: marks, remarks \}\);/);`,
  ],
]);
