import { readFile, writeFile } from "node:fs/promises";

const [root = "."] = process.argv.slice(2);
const path = (...parts) => `${root.replace(/\/$/, "")}/${parts.join("/")}`;
async function transform(file, replacements) {
  const filename = path(file);
  let source = await readFile(filename, "utf8");
  for (const [label, from, to] of replacements) {
    if (source.includes(to)) continue;
    const count = source.split(from).length - 1;
    if (count !== 1)
      throw new Error(`${file}: expected one ${label} anchor, found ${count}`);
    source = source.replace(from, to);
  }
  await writeFile(filename, source);
}

await transform("app.js", [
  [
    "web upload passes test ID",
    "startAnswerUpload({ file, btn, progDiv, errDiv, uploadCurrent, onDone:",
    "startAnswerUpload({ file, btn, progDiv, errDiv, uploadCurrent, testId: test.testId || test.id, onDone:",
  ],
  [
    "web upload disables on closed window",
    '      // Upload Logic\n      player.querySelector("#upload-btn").onclick = () => {',
    `      // Closed tests stay readable, but their upload controls are disabled in the UI.
      if (meta.readOnly) {
          const uploadBtn = player.querySelector("#upload-btn");
          const answerFile = player.querySelector("#answer-file");
          if (uploadBtn) { uploadBtn.disabled = true; uploadBtn.textContent = "Window closed — upload disabled"; }
          if (answerFile) answerFile.disabled = true;
          const notice = document.createElement("p");
          notice.className = "muted";
          notice.textContent = "This paper is read-only because the test window has closed.";
          player.querySelector("#upload-btn")?.parentNode?.insertBefore(notice, player.querySelector("#upload-btn").nextSibling);
      }

      // Upload Logic
      player.querySelector("#upload-btn").onclick = () => {`,
  ],
  [
    "web transport accepts test ID",
    "function startAnswerUpload({ file, btn, progDiv, errDiv, uploadCurrent, onDone }) {",
    "function startAnswerUpload({ file, btn, progDiv, errDiv, uploadCurrent, testId, onDone }) {",
  ],
  [
    "web transport sends test ID",
    `    xhr.setRequestHeader('X-Student-Id', actor?.studentId || '');
    xhr.setRequestHeader('X-Session-Password', actor?.password || '');`,
    `    xhr.setRequestHeader('X-Student-Id', actor?.studentId || '');
    xhr.setRequestHeader('X-Session-Password', actor?.password || '');
    xhr.setRequestHeader('X-Test-Id', String(testId || ''));`,
  ],
  [
    "web shows server upload rejection",
    "showFailure('Upload could not be confirmed. Keep the original file and try again.'); return;",
    "showFailure(data?.error || 'Upload could not be confirmed. Keep the original file and try again.'); return;",
  ],
]);

const answerLibPath = path("lib/answer-upload.js");
let answerLib = await readFile(answerLibPath, "utf8");
const answerStart = answerLib.indexOf(
  "export async function handleAnswerUpload(",
);
const answerEnd = answerLib.indexOf("\n}", answerStart);
if (answerStart < 0 || answerEnd < 0)
  throw new Error("lib/answer-upload.js: could not locate handler boundaries");
if (
  !answerLib.slice(answerStart, answerEnd).includes("/api/student-tests/upload")
) {
  const replacement = `export async function handleAnswerUpload({ method, headers, readBody, mentorApiUrl }) {
  if (method !== "PUT") return { status: 405, body: { error: "PUT required" } };
  const declared = Number(headers["content-length"] || 0);
  if (declared > MAX_ANSWER_BYTES) return { status: 413, body: { error: "Answer sheet must be 10 MB or smaller" } };
  const mimeType = String(headers["content-type"] || "").split(";")[0].toLowerCase();
  if (!ALLOWED_ANSWER_TYPES.has(mimeType)) return { status: 415, body: { error: "Only PDF, JPEG, PNG or WebP answers are accepted" } };
  const studentId = String(headers["x-student-id"] || "").trim().toUpperCase();
  const password = String(headers["x-session-password"] || "");
  const testId = String(headers["x-test-id"] || "").trim();
  if (!/^[A-Z0-9_-]{3,40}$/.test(studentId)) return { status: 400, body: { error: "Invalid student ID" } };
  if (!/^[A-Za-z0-9_-]{2,96}$/.test(testId)) return { status: 400, body: { error: "Test ID is required for answer-sheet upload" } };
  if (!mentorApiUrl) return { status: 503, body: { error: "Test upload service is unavailable. Please try again." } };
  const bytes = await readBody(MAX_ANSWER_BYTES + 1);
  if (!bytes.length || bytes.length > MAX_ANSWER_BYTES) return { status: 413, body: { error: "Answer sheet must be between 1 byte and 10 MB" } };
  const filename = safeAnswerFileName(studentId, headers["x-file-name"]);
  try {
    // The backend owns the effective window/makeup check and only stores the
    // file if this test is still open for this student. Do not relay to Apps
    // Script: that legacy route had no test ID or deadline enforcement.
    const upstream = await fetch(new URL("/api/student-tests/upload", mentorApiUrl), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ studentId, password, testId, base64: Buffer.from(bytes).toString("base64"), mimeType, filename }),
      signal: AbortSignal.timeout(120000),
    });
    const data = await upstream.json().catch(() => null);
    if (!upstream.ok) {
      const detail = typeof data?.detail === "string" ? data.detail : "Answer-sheet upload was rejected.";
      return { status: upstream.status, body: { error: detail } };
    }
    if (data?.ok !== true || typeof data?.url !== "string" || !data.url.trim()) {
      return { status: 502, body: { error: "Upload could not be confirmed. Keep the original file and check before retrying." } };
    }
    return { status: 200, body: { result: data.url } };
  } catch (err) {
    console.error("[answer] relay to test backend failed:", err && err.name);
    return { status: 502, body: { error: "Upload could not be confirmed. Keep the original file and check before retrying." } };
  }
}`;
  answerLib =
    answerLib.slice(0, answerStart) +
    replacement +
    answerLib.slice(answerEnd + 2);
  await writeFile(answerLibPath, answerLib);
}

const mobileServicePath = path("mobile/src/services/mentorTests.ts");
let mobileService = await readFile(mobileServicePath, "utf8");
const uploadStart = mobileService.indexOf(
  "export async function uploadAnswerSheet(opts: {",
);
const submitStart = mobileService.indexOf(
  "\nexport async function submitSelfMarks",
  uploadStart,
);
if (uploadStart < 0 || submitStart < 0)
  throw new Error(
    "mobile/src/services/mentorTests.ts: upload function boundaries missing",
  );
if (
  !mobileService
    .slice(uploadStart, submitStart)
    .includes("/api/student-tests/upload")
) {
  const replacement = `export async function uploadAnswerSheet(opts: {
  testId: string;
  base64: string;
  mimeType: string;
  filename: string;
}): Promise<string> {
  const generation = getSessionGeneration();
  const actor = await creds();
  const stillOwner = async () => {
    const current = await getSavedSession();
    return generation === getSessionGeneration() && current?.studentId === actor.studentId && current?.password === actor.password;
  };
  if (!await stillOwner()) throw new Error('Session changed. Keep the original file.');
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), UPLOAD_TIMEOUT_MS);
  try {
    const res = await fetch(PYTHON_BACKEND + '/api/student-tests/upload', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ...actor, ...opts }),
      signal: controller.signal,
    });
    const data = await res.json().catch(() => null);
    if (!await stillOwner()) throw new Error('Session changed. Keep the original file.');
    if (!res.ok) throw new Error(String(data?.detail || data?.error || 'Upload rejected (' + res.status + ').'));
    if (data?.ok !== true || typeof data?.url !== 'string' || !data.url.trim()) {
      throw new Error('Upload could not be confirmed. Keep the original file and check before retrying.');
    }
    return data.url;
  } catch (e) {
    if (controller.signal.aborted) throw new Error('Upload timed out after 2 minutes. Check your connection, keep the original file, then try again.');
    throw e;
  } finally {
    clearTimeout(timer);
  }
}`;
  mobileService =
    mobileService.slice(0, uploadStart) +
    replacement +
    mobileService.slice(submitStart);
}
for (const [label, from, to] of [
  [
    "mobile metadata exposes readOnly",
    `  previousEvaluationUnavailable?: boolean;\n  title?: string;`,
    `  previousEvaluationUnavailable?: boolean;\n  readOnly?: boolean;\n  title?: string;`,
  ],
  [
    "mobile metadata maps readOnly",
    `    previousEvaluation,\n    previousEvaluationUnavailable,\n    title: meta.title ? String(meta.title) : undefined,`,
    `    previousEvaluation,\n    previousEvaluationUnavailable,\n    readOnly: meta.readOnly === true || meta.status === 'closed',\n    title: meta.title ? String(meta.title) : undefined,`,
  ],
]) {
  if (mobileService.includes(to)) continue;
  if (!mobileService.includes(from))
    throw new Error(
      `mobile/src/services/mentorTests.ts: expected ${label} anchor`,
    );
  mobileService = mobileService.replace(from, to);
}
await writeFile(mobileServicePath, mobileService);

await transform("mobile/src/screens/MentorTestScreen.tsx", [
  [
    "mobile blocks upload when closed",
    `  const pickAndUpload = async (source: 'camera' | 'gallery' | 'file') => {
    if (uploading || evaluated) return;`,
    `  const pickAndUpload = async (source: 'camera' | 'gallery' | 'file') => {
    if (uploading || evaluated || meta?.readOnly) return;`,
  ],
  [
    "mobile upload passes test ID",
    "uploadAnswerSheet({ base64, mimeType: mime, filename: name })",
    "uploadAnswerSheet({ testId, base64, mimeType: mime, filename: name })",
  ],
  [
    "mobile closed-window notice replaces picker",
    `              <Card style={styles.card}>
                {answerUrl ? (`,
    `              <Card style={styles.card}>
                {meta?.readOnly ? (
                  <View style={styles.lockedBox}>
                    <Ionicons name="lock-closed" size={18} color={colors.muted} />
                    <Text style={styles.muted}>The test window is closed. This paper is read-only; answer-sheet upload is disabled.</Text>
                  </View>
                ) : answerUrl ? (`,
  ],
  [
    "mobile closed state explains read-only paper",
    "<Text style={styles.muted}>After you upload the answer sheet, the answer key, marking scheme and marks submission open up.</Text>",
    "<Text style={styles.muted}>{meta?.readOnly ? 'The test window is closed; this paper is read-only.' : 'After you upload the answer sheet, the answer key, marking scheme and marks submission open up.'}</Text>",
  ],
]);
