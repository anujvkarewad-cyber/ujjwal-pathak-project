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

// The web tracker already sends a single authenticated PUT. Its UI advertises
// 15 MiB for PDF/non-compressible proofs, but several clients and the private
// storage service were capped at 10 MiB, so valid tracker submissions were
// rejected only after the student pressed Submit. Align every layer at 15 MiB.
// Keep this a single request: the old in-memory chunk sessions are not safe
// across Cloud Run instances.
await edit("api.js", [
  ["web tracker capability limit", "support?.maxBytes!==10*1024*1024", "support?.maxBytes!==15*1024*1024"],
  ["web tracker upload limit", "binary.length>10*1024*1024", "binary.length>15*1024*1024"],
  ["web tracker upload error", "Study proof must be between 1 byte and 10 MB.", "Study proof must be between 1 byte and 15 MB."],
  ["web tracker proof viewer limit", "size>10*1024*1024", "size>15*1024*1024"],
  ["web tracker proof viewer error", "Proof exceeds 10 MB.", "Proof exceeds 15 MB."],
]);
await edit("lib/private-proof.js", [[
  "private proof storage and retrieval limit",
  "const MAX = 10 * 1024 * 1024;",
  "const MAX = 15 * 1024 * 1024;",
]]);
await edit("lib/proof-upload.js", [
  ["private proof upload limit", "export const MAX_PROOF_BYTES = 10 * 1024 * 1024;", "export const MAX_PROOF_BYTES = 15 * 1024 * 1024;"],
  ["private proof declared-size error", "Proof must be 10 MB or smaller", "Proof must be 15 MB or smaller"],
  ["private proof body-size error", "Proof must be between 1 byte and 10 MB", "Proof must be between 1 byte and 15 MB"],
]);
await edit("server.js", [
  ["proof upload route limit error", 'Proof must be 10 MB or smaller', 'Proof must be 15 MB or smaller'],
  ["preview capability limit", 'maxBytes: 10 * 1024 * 1024', 'maxBytes: 15 * 1024 * 1024'],
  ["preview upload body limit", 'readBody(req, 10 * 1024 * 1024)', 'readBody(req, 15 * 1024 * 1024)'],
]);
await edit("mobile/src/api/client.ts", [[
  "native tracker negotiated limit",
  "support.maxBytes!==10*1024*1024",
  "support.maxBytes!==15*1024*1024",
]]);
await edit("mobile/src/screens/AddStudyLogScreen.tsx", [
  ["native tracker selected-file limit", "const MAX_PROOF_BYTES = 10 * 1024 * 1024;", "const MAX_PROOF_BYTES = 15 * 1024 * 1024;"],
  ["native tracker file-size error", "Study proof must be 10 MB or smaller.", "Study proof must be 15 MB or smaller."],
  ["native tracker picker size label", "Maximum file size: 10 MB", "Maximum file size: 15 MB"],
]);
await edit("mobile/src/screens/SolvedQuestionsScreen.tsx", [
  ["native solved-proof selected-file limit", "const MAX_PROOF_BYTES = 10 * 1024 * 1024;", "const MAX_PROOF_BYTES = 15 * 1024 * 1024;"],
  ["native solved-proof file-size error", "Practice sheet proof must be 10 MB or smaller.", "Practice sheet proof must be 15 MB or smaller."],
  ["native solved-proof picker size label", "Attach solved sheet photo or PDF (max 10 MB)", "Attach solved sheet photo or PDF (max 15 MB)"],
]);
await edit("mobile/src/services/privateProof.ts", [
  ["native proof viewer progress limit", "e.loaded>10*1024*1024", "e.loaded>15*1024*1024"],
  ["native proof viewer response limit", "bytes.byteLength>10*1024*1024", "bytes.byteLength>15*1024*1024"],
]);
await edit("mobile/test/proof-auth-ack.test.cjs", [[
  "native proof capability fixture limit",
  "maxBytes:10485760",
  "maxBytes:15728640",
]]);
await edit("test/private-proof-client.test.mjs", [[
  "web proof capability fixture limit",
  "maxBytes:10485760",
  "maxBytes:15728640",
]]);
await edit("test/private-proof.test.mjs", [[
  "private proof retrieval over-limit fixture",
  "11*1024*1024",
  "16*1024*1024",
]]);
await edit("test/private-proof.test.mjs", [[
  "owner-script fallback strips public grants",
  "  if(init.method==='PATCH'&&url.includes(`/files/${FILE}?`))return Response.json({id:FILE,appProperties:{umpOwner:OWNER,umpPurpose:'study-proof',umpSchema:'private-v1'}});",
  "  if(init.method==='PATCH'&&url.includes(`/files/${FILE}?`))return Response.json({id:FILE,appProperties:{umpOwner:OWNER,umpPurpose:'study-proof',umpSchema:'private-v1'}});\n  if(url.includes(`/files/${FILE}/permissions?`))return Response.json({permissions:[{id:'public-grant',type:'anyone'}]});\n  if(init.method==='DELETE'&&url.includes(`/permissions/public-grant?`))return new Response(null,{status:204});",
]]);
await edit("test/private-proof.test.mjs", [
  [
    "Node capability advertises the matching 15 MB limit",
    "assert.equal(result.body.private,true);assert.equal(calls.some(x=>x.url.includes('/upload/')),false);",
    "assert.equal(result.body.private,true);assert.equal(result.body.maxBytes,15*1024*1024);assert.equal(calls.some(x=>x.url.includes('/upload/')),false);",
  ],
  [
    "Worker capability advertises the matching 15 MB limit",
    "assert.equal((await response.json()).private,true);assert.equal(calls.some(x=>x.url.includes('/upload/')),false);",
    "const body=await response.json();assert.equal(body.private,true);assert.equal(body.maxBytes,15*1024*1024);assert.equal(calls.some(x=>x.url.includes('/upload/')),false);",
  ],
]);
await edit("mobile/test/proof-auth-ack.test.cjs", [[
  "native client rejects stale 10 MB capability",
  "test('actual native proof client requires confirmed successful upload',async()=>{const h=harness();assert.equal((await h.api.uploadProof(input)).proofUrl,'/api/proof-file?fileId=synthetic_file');assert.equal(h.calls(),1);});",
  "test('actual native proof client requires confirmed successful upload',async()=>{const h=harness();assert.equal((await h.api.uploadProof(input)).proofUrl,'/api/proof-file?fileId=synthetic_file');assert.equal(h.calls(),1);});\ntest('native proof client refuses stale 10 MB capability before file bytes',async()=>{const h=harness();h.capability({protocol:'private-v1',private:true,maxBytes:10485760});await assert.rejects(h.api.uploadProof(input),/unavailable/i);assert.equal(h.calls(),0);});",
]]);
await edit("test/private-proof-client.test.mjs", [[
  "web client rejects stale 10 MB capability",
  "if(String(url).includes('proof-capabilities'))return Response.json(mode==='old-server'?{}:{protocol:'private-v1',private:true,maxBytes:15728640});",
  "if(String(url).includes('proof-capabilities'))return Response.json(mode==='old-server'?{}:mode==='stale-limit'?{protocol:'private-v1',private:true,maxBytes:10485760}:{protocol:'private-v1',private:true,maxBytes:15728640});",
]]);
await edit("test/private-proof-client.test.mjs", [
  [
    "web tracker rejects stale 10 MB capability",
    "test('web never sends file bytes to an old gateway without the private capability',async()=>{const h=harness();h.setMode('old-server');await assert.rejects(h.api.addStudyLog('UMP0001',entry));assert.equal(h.calls.length,1);assert.equal(h.calls[0].url,'/api/proof-capabilities');});",
    "test('web never sends file bytes to an old gateway without the private capability',async()=>{const h=harness();h.setMode('old-server');await assert.rejects(h.api.addStudyLog('UMP0001',entry));assert.equal(h.calls.length,1);assert.equal(h.calls[0].url,'/api/proof-capabilities');});\ntest('web tracker refuses stale 10 MB capability before file bytes',async()=>{const h=harness();h.setMode('stale-limit');await assert.rejects(h.api.addStudyLog('UMP0001',entry));assert.equal(h.calls.length,1);assert.equal(h.calls[0].url,'/api/proof-capabilities');});",
  ],
  [
    "web solved questions proves receipt before submit",
    "test('web tracker refuses stale 10 MB capability before file bytes',async()=>{const h=harness();h.setMode('stale-limit');await assert.rejects(h.api.addStudyLog('UMP0001',entry));assert.equal(h.calls.length,1);assert.equal(h.calls[0].url,'/api/proof-capabilities');});",
    "test('web tracker refuses stale 10 MB capability before file bytes',async()=>{const h=harness();h.setMode('stale-limit');await assert.rejects(h.api.addStudyLog('UMP0001',entry));assert.equal(h.calls.length,1);assert.equal(h.calls[0].url,'/api/proof-capabilities');});\ntest('web solved-question proof is uploaded privately before the record is saved',async()=>{const h=harness();const payload={date:entry.date,solvedQuestions:[{subject:'DT',count:5,sheetName:'Practice',sheetFile:entry.proofFile}]};const result=await h.api.addSolvedQuestions('UMP0001',payload);assert.equal(result.success,true);assert.equal(h.calls.length,3);assert.equal(h.calls[0].url,'/api/proof-capabilities');assert.equal(h.calls[1].url,'/api/proof-upload');assert.equal(h.calls[1].init.headers['X-Proof-Protocol'],'private-v1');const sent=JSON.parse(h.calls[2].init.body);assert.equal(sent.action,'addSolvedQuestions');assert.equal(sent.payload.date,entry.date);assert.equal(sent.payload.solvedQuestions[0].count,5);assert.equal(sent.payload.solvedQuestions[0].proofUrl,'/api/proof-file?fileId=synthetic_file');assert.equal(sent.payload.solvedQuestions[0].sheetFile,undefined);assert.equal(JSON.stringify(sent).includes(entry.proofFile.base64),false);});",
  ],
]);
await edit("test/proof-upload.test.mjs", [
  [
    "private proof max exported for boundary test",
    "import { handleProofUpload, proofConfig } from '../lib/proof-upload.js';",
    "import { handleProofUpload, proofConfig, MAX_PROOF_BYTES } from '../lib/proof-upload.js';",
  ],
  [
    "private proof max boundary regression",
    "test('unverified Apps Script config is recognized but never enables proof upload',()=>{",
    "test('rejects proof above the advertised 15 MB limit before reading bytes',async()=>{\n const result=await handleProofUpload({method:'PUT',headers:{'x-proof-protocol':'private-v1','content-length':String(MAX_PROOF_BYTES+1)},readBody:async()=>{throw Error('body must not be read');},mentorApiUrl:'https://mentor.invalid',env:{GOOGLE_SERVICE_ACCOUNT_EMAIL:'storage@example.invalid',GOOGLE_SERVICE_ACCOUNT_PRIVATE_KEY:'synthetic',DRIVE_PROOF_FOLDER_ID:'private_folder'}});\n assert.equal(result.status,413);assert.match(result.body.error,/15 MB/);\n});\ntest('unverified Apps Script config is recognized but never enables proof upload',()=>{",
  ],
]);

const mobileApiSource = await readFile(file("mobile/src/api/client.ts"), "utf8");
if (!mobileApiSource.includes('createUploadTask(config.proofUploadUrl')) {
  throw new Error("mobile/src/api/client.ts: tracker proof upload is not recognizable");
}
const privateProofClientTest = await readFile(file("test/private-proof-client.test.mjs"), "utf8");
if (!privateProofClientTest.includes("maxBytes:15728640")) {
  throw new Error("test/private-proof-client.test.mjs: proof capability fixture was not updated");
}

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
