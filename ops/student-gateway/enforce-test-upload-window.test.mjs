import test from "node:test";
import assert from "node:assert/strict";
import { mkdtemp, mkdir, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { spawnSync } from "node:child_process";

const patcher = fileURLToPath(
  new URL("./enforce-test-upload-window.mjs", import.meta.url),
);
const fixtureFiles = {
  "app.js": `function startPaperTest() {
  startAnswerUpload({ file, btn, progDiv, errDiv, uploadCurrent, onDone: (url) => {} });
      // Upload Logic
      player.querySelector("#upload-btn").onclick = () => {};
}
function startAnswerUpload({ file, btn, progDiv, errDiv, uploadCurrent, onDone }) {
    xhr.setRequestHeader('X-Student-Id', actor?.studentId || '');
    xhr.setRequestHeader('X-Session-Password', actor?.password || '');
    if (!ok) { showFailure('Upload could not be confirmed. Keep the original file and try again.'); return; }
}
`,
  "lib/answer-upload.js": `export async function handleAnswerUpload({ method, headers, readBody, mentorApiUrl, env }) {
  return { status: 200, body: { result: "old upload" } };
}
`,
  "mobile/src/services/mentorTests.ts": `export type PaperMeta = {
  previousEvaluationUnavailable?: boolean;
  title?: string;
};
export async function uploadAnswerSheet(opts: {
  base64: string;
  mimeType: string;
  filename: string;
}): Promise<string> {
  // This preserves the existing Script wire contract, NOT proof of Script-side
  // authentication/private ACLs. Those require the authoritative source.
  // Apps Script converts the base64 payload server-side and can be slow on
  // mobile networks; bound the wait so a stalled connection surfaces as an
  // actionable error instead of an endless spinner (previously: forever).
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), UPLOAD_TIMEOUT_MS);
  let res: Response;
  try {
    res = await fetch(APPS_SCRIPT_URL, {
      method: 'POST', body: JSON.stringify({ action: 'student.test.uploadSubmission', payload: opts }),
      signal: controller.signal,
    });
  } catch (e) { throw e; } finally { clearTimeout(timer); }
  const data = await res.json().catch(() => null);
  if (!await stillOwner()) throw new Error('Session changed. Keep the original file.');
  const result = data?.result;
  const url = typeof result === 'string' ? result : result?.url;
  if (!res.ok || !data || data.error || typeof url !== 'string' || !url.trim()) throw new Error('Upload failed');
  return url;
}
export async function submitSelfMarks() {}
function mapMeta() {
  return {
    previousEvaluation,
    previousEvaluationUnavailable,
    title: meta.title ? String(meta.title) : undefined,
  };
}
`,
  "mobile/src/screens/MentorTestScreen.tsx": `  const pickAndUpload = async (source: 'camera' | 'gallery' | 'file') => {
    if (uploading || evaluated) return;
    const url = await uploadAnswerSheet({ base64, mimeType: mime, filename: name });
  };
              <Card style={styles.card}>
                {answerUrl ? (
                  <View style={styles.okBox} />
                ) : (
                  <PrimaryButton label="Upload" />
                )}
              </Card>
              {unlocked ? (
                <Card style={styles.card}><Text>Unlocked</Text></Card>
              ) : (
                <Card style={styles.card}><Text style={styles.muted}>After you upload the answer sheet, the answer key, marking scheme and marks submission open up.</Text></Card>
              )}
`,
};

test("web and APK answer uploads use the deadline-protected test upload endpoint", async () => {
  const dir = await mkdtemp(join(tmpdir(), "test-upload-window-"));
  try {
    for (const [name, contents] of Object.entries(fixtureFiles)) {
      const target = join(dir, name);
      await mkdir(join(target, ".."), { recursive: true });
      await writeFile(target, contents);
    }
    const run = () =>
      spawnSync(process.execPath, [patcher, dir], { encoding: "utf8" });
    const first = run();
    assert.equal(first.status, 0, first.stderr);
    const app = await readFile(join(dir, "app.js"), "utf8");
    const relay = await readFile(join(dir, "lib/answer-upload.js"), "utf8");
    const service = await readFile(
      join(dir, "mobile/src/services/mentorTests.ts"),
      "utf8",
    );
    const screen = await readFile(
      join(dir, "mobile/src/screens/MentorTestScreen.tsx"),
      "utf8",
    );
    assert.match(app, /X-Test-Id/);
    assert.match(app, /data\?\.error \|\| 'Upload could not be confirmed/);
    assert.match(app, /Window closed — upload disabled/);
    assert.match(relay, /api\/student-tests\/upload/);
    assert.match(relay, /x-test-id/);
    assert.match(service, /PYTHON_BACKEND \+ .\/api\/student-tests\/upload./);
    assert.match(service, /testId: string/);
    assert.match(screen, /meta\?\.readOnly/);
    assert.match(screen, /answer-sheet upload is disabled/i);
    const second = run();
    assert.equal(second.status, 0, second.stderr);
    assert.equal(
      await readFile(join(dir, "app.js"), "utf8"),
      app,
      "patcher is idempotent",
    );
  } finally {
    await rm(dir, { recursive: true, force: true });
  }
});

test("patcher fails closed if expected upstream upload code has drifted", async () => {
  const dir = await mkdtemp(join(tmpdir(), "test-upload-window-drift-"));
  try {
    await writeFile(join(dir, "app.js"), "unknown app source");
    const result = spawnSync(process.execPath, [patcher, dir], {
      encoding: "utf8",
    });
    assert.notEqual(result.status, 0);
    assert.match(result.stderr, /web upload passes test ID/);
  } finally {
    await rm(dir, { recursive: true, force: true });
  }
});
