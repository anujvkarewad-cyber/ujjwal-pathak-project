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
    "startAnswerUpload({ file, btn, progDiv, errDiv, uploadCurrent, onDone:",
    "startAnswerUpload({ file, btn, progDiv, errDiv, uploadCurrent, testId: String(meta.testId || test.testId || test.id || ''), onDone:",
  ],
  [
    "web upload signature accepts test ID",
    "function startAnswerUpload({ file, btn, progDiv, errDiv, uploadCurrent, onDone }) {",
    "function startAnswerUpload({ file, btn, progDiv, errDiv, uploadCurrent, testId, onDone }) {",
  ],
  [
    "chunk session carries test ID",
    "        'X-Session-Password': actor?.password || '',\n        'X-File-Name':",
    "        'X-Session-Password': actor?.password || '',\n        'X-Test-Id': String(testId || ''),\n        'X-File-Name':",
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
  [
    "web preserves reopened upload UI and explains ordinary closed tests",
    "      // Setup Viewer Button\n      player.querySelectorAll('.test-viewer-btn').forEach(btn => {",
    `      if ((meta.readOnly === true || meta.status === 'closed') && meta.lateUploadAllowed !== true) {\n        const upload = player.querySelector('#upload-btn')?.parentElement;\n        if (upload) upload.remove();\n        const notice = document.createElement('p');\n        notice.className = 'muted';\n        notice.textContent = 'The test window is closed. The question paper remains available in read-only mode.';\n        player.querySelector('.card')?.appendChild(notice);\n      }\n\n      // Setup Viewer Button\n      player.querySelectorAll('.test-viewer-btn').forEach(btn => {`,
  ],
  [
    "closed UI does not bind missing button",
    '      player.querySelector("#upload-btn").onclick = () => {',
    '      const uploadButton = player.querySelector("#upload-btn");\n      if (uploadButton) uploadButton.onclick = () => {',
  ],
]);

await edit("web-tests.js", [
  [
    "web test model exposes mentor-reopened upload",
    "      hasPaper: !!item.hasPaper,\n      status: item.status || \"open\",",
    "      hasPaper: !!item.hasPaper,\n      lateUploadAllowed: item.lateUploadAllowed === true,\n      answerUploadAllowed: item.answerUploadAllowed === true,\n      status: item.status || \"open\",",
  ],
]);

await edit("app.js", [
  [
    "web roster advertises reopened paper upload",
    `          + "<button type='button' class='btn-primary sm' data-test='" + escapeHtml(test.id) + "' style='margin:0 8px 8px 0;'>" + escapeHtml(label) + "</button>"\n          + renderMentorRemark(test.mentorRemark)`,
    `          + "<button type='button' class='btn-primary sm' data-test='" + escapeHtml(test.id) + "' style='margin:0 8px 8px 0;'>" + escapeHtml(label) + "</button>"\n          + (test.kind === 'paper-test' && test.answerUploadAllowed ? "<button type='button' class='btn-primary sm' data-test-upload='" + escapeHtml(test.id) + "' style='margin:0 8px 8px 0;background:#7c3aed;'>📤 Upload answer sheet</button>" : "")\n          + renderMentorRemark(test.mentorRemark)`,
  ],
  [
    "reopened paper upload CTA opens upload flow",
    `      list.querySelectorAll("[data-test]").forEach((btn) => {\n        btn.onclick = () => startWebTest(tests.find((item) => item.id === btn.dataset.test), player);\n      });`,
    `      list.querySelectorAll("[data-test]").forEach((btn) => {\n        btn.onclick = () => startWebTest(tests.find((item) => item.id === btn.dataset.test), player);\n      });\n      list.querySelectorAll("[data-test-upload]").forEach((btn) => {\n        btn.onclick = () => startWebTest(tests.find((item) => item.id === btn.dataset.testUpload), player);\n      });`,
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
  if (length > MAX_ANSWER_BYTES) return { status: 413, body: { error: 'Answer sheet exceeds the 20 MB limit.' } };
  const bytes = await readBody(MAX_ANSWER_BYTES + 1);
  return processAnswerUpload({ headers, bytes, mentorApiUrl });
}

export async function processAnswerUpload({ headers, bytes, mentorApiUrl }) {
  const studentId = String(headers['x-student-id'] || '').trim().toUpperCase();
  const password = String(headers['x-session-password'] || '');
  const testId = String(headers['x-test-id'] || '').trim();
  const mimeType = String(headers['content-type'] || '').split(';')[0].toLowerCase();
  if (!/^[A-Z0-9_-]{3,40}$/.test(studentId)) return { status: 400, body: { error: 'Invalid student ID' } };
  if (!testId) return { status: 400, body: { error: 'Test ID is required.' } };
  if (!ALLOWED.has(mimeType)) return { status: 415, body: { error: 'Only PDF, JPEG, PNG or WebP answers are accepted' } };
  if (!bytes?.length || bytes.length > MAX_ANSWER_BYTES) return { status: 413, body: { error: 'Answer sheet must be between 1 byte and 34 MB.' } };
  const filename = decodeURIComponent(String(headers['x-file-name'] || 'answer')).split(/[\\\\/]/).pop().replace(/[^a-zA-Z0-9._-]/g, '_').slice(0, 180);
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

await edit("mobile/src/services/mentorTests.ts", [
  [
    "mobile meta exposes closed state",
    "  previousEvaluationUnavailable?: boolean;\n  title?: string;",
    "  previousEvaluationUnavailable?: boolean;\n  lateUploadAllowed?: boolean;\n  readOnly?: boolean;\n  testId?: string;\n  title?: string;",
  ],
  [
    "mobile maps readOnly with late-upload exception",
    "    previousEvaluationUnavailable,\n    title: meta.title",
    "    previousEvaluationUnavailable,\n    readOnly: (meta.readOnly === true || meta.status === 'closed') && meta.lateUploadAllowed !== true,\n    testId: String(meta.testId || ''),\n    title: meta.title",
  ],
  [
    "mobile uploader accepts test ID",
    "export async function uploadAnswerSheet(opts: {\n  base64?: string;",
    "export async function uploadAnswerSheet(opts: {\n  testId: string;\n  base64?: string;",
  ],
  [
    "mobile chunk session carries test ID",
    "      'X-Session-Password': actor.password,\n      'X-File-Name':",
    "      'X-Session-Password': actor.password,\n      'X-Test-Id': opts.testId,\n      'X-File-Name':",
  ],
  [
    "mobile chunk result accepts backend URL",
    "    const data = final.body;\n    const result = data?.result;",
    "    const data = final.body;\n    const result = data?.url || data?.result;",
  ],
  [
    "mobile uses deadline-protected backend",
    "    res = await fetch(APPS_SCRIPT_URL, {\n      method: 'POST', body: JSON.stringify({ action: 'student.test.uploadSubmission', payload: { base64, mimeType: opts.mimeType, filename: opts.filename } }),\n      signal: controller.signal,\n    });",
    "    res = await fetch(PYTHON_BACKEND + '/api/student-tests/upload', {\n      method: 'POST', headers: { 'Content-Type': 'application/json' },\n      body: JSON.stringify({ ...actor, testId: opts.testId, base64, mimeType: opts.mimeType, filename: opts.filename }),\n      signal: controller.signal,\n    });",
  ],
  [
    "mobile single upload accepts backend URL",
    "  const result = data?.result;\n  const url = typeof result === 'string' ? result : result?.url;",
    "  const result = data?.url || data?.result;\n  const url = typeof result === 'string' ? result : result?.url;",
  ],
]);

await edit("mobile/test/answer-chunked-upload.test.cjs", [
  [
    "mobile regression mock accepts protected upload endpoint",
    `    if(u.includes('script.google.com')){\n      return{ok:true,json:async()=>({result:'https://synthetic.invalid/direct'})};\n    }`,
    `    if(u.endsWith('/api/student-tests/upload')){\n      return{ok:true,json:async()=>({ok:true,url:'https://synthetic.invalid/direct'})};\n    }`,
  ],
  [
    "mobile regression asserts protected legacy upload",
    `test('legacy base64 single-shot contract is unchanged for callers without a URI',async()=>{\n  const h=harness();\n  const url=await h.raw().uploadAnswerSheet({base64:'c3ludGhldGlj',mimeType:'application/pdf',filename:'synthetic.pdf'});\n  assert.equal(url,'https://synthetic.invalid/direct');\n  assert.equal(h.fetches.filter(f=>f.u.includes('script.google.com')).length,1);\n  assert.equal(h.fetches.some(f=>f.u.includes('/api/upload/')),false);\n  const payload=JSON.parse(h.fetches.find(f=>f.u.includes('script.google.com')).init.body).payload;\n  assert.equal(payload.base64,'c3ludGhldGlj');\n  assert.equal(payload.filename,'synthetic.pdf');\n});`,
    `test('single-shot answer upload also uses the deadline-protected endpoint',async()=>{\n  const h=harness();\n  const url=await h.raw().uploadAnswerSheet({testId:'test-closed',base64:'c3ludGhldGlj',mimeType:'application/pdf',filename:'synthetic.pdf'});\n  assert.equal(url,'https://synthetic.invalid/direct');\n  assert.equal(h.fetches.some(f=>f.u.includes('script.google.com')),false);\n  const request=h.fetches.find(f=>f.u.endsWith('/api/student-tests/upload'));\n  assert.ok(request);\n  const payload=JSON.parse(request.init.body);\n  assert.equal(payload.testId,'test-closed');\n  assert.equal(payload.base64,'c3ludGhldGlj');\n  assert.equal(payload.filename,'synthetic.pdf');\n});`,
  ],
]);

await editOneOf(
  "mobile/src/screens/MentorTestScreen.tsx",
  "mobile passes resolved test ID",
  [
    [
      "const url = await uploadAnswerSheet({\n          uri,",
      "const url = await uploadAnswerSheet({\n          testId: meta?.testId || testId,\n          uri,",
    ],
    [
      "const url = await uploadAnswerSheet({ uri, size, mimeType: mime, filename: name });",
      "const url = await uploadAnswerSheet({ testId: meta?.testId || testId, uri, size, mimeType: mime, filename: name });",
    ],
    [
      "uploadAnswerSheet({ base64, mimeType: mime, filename: name })",
      "uploadAnswerSheet({ testId: meta?.testId || testId, base64, mimeType: mime, filename: name })",
    ],
  ],
);

await edit("mobile/src/screens/MentorTestScreen.tsx", [
  [
    "mobile prevents closed-window pick",
    "    if (uploading || evaluated) return;",
    "    if (uploading || evaluated || meta?.readOnly) return;",
  ],
  [
    "mobile hides upload button when closed",
    `                    <PrimaryButton
                      label="⬆️ Upload Answer Sheet"
                      icon="cloud-upload-outline"
                      loading={uploading}
                      onPress={() => (Platform.OS === 'web' ? setUploadError('Uploads are available in the phone app (preview mode here).') : setPickerOpen((o) => !o))}
                    />`,
    `                    {!meta?.readOnly ? (
                      <PrimaryButton
                        label="⬆️ Upload Answer Sheet"
                        icon="cloud-upload-outline"
                        loading={uploading}
                        onPress={() => (Platform.OS === 'web' ? setUploadError('Uploads are available in the phone app (preview mode here).') : setPickerOpen((o) => !o))}
                      />
                    ) : null}`,
  ],
  [
    "mobile shows closed-window message",
    "                    {pickerOpen ? (",
    `                    {meta?.readOnly ? (\n                      <View style={styles.lockedBox}><Ionicons name="lock-closed" size={18} color={colors.muted} /><Text style={styles.muted}>The test window is closed. This question paper is read-only; answer-sheet upload is disabled.</Text></View>\n                    ) : pickerOpen ? (`,
  ],
]);
