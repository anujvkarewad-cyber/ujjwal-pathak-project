import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";

const read = (path) => readFile(path, "utf8");

test("web uploads carry test ID and display closed-window state", async () => {
  const app = await read("app.js");
  const relay = await read("lib/answer-upload.js");
  assert.match(
    app,
    /testId: String\(meta\.testId \|\| test\.testId \|\| test\.id/,
  );
  assert.match(
    app,
    /testId: String\(meta\.testId \|\| test\.testId \|\| test\.id/,
  );
  assert.match(app, /X-Test-Id/);
  assert.match(app, /meta\.readOnly !== true && meta\.status !== 'closed'/);
  assert.match(app, /meta\.lateUploadAllowed === true/);
  assert.doesNotMatch(app, /data-test-upload/);
  assert.match(app, /data-test=/);
  assert.match(app, /Step 2: Upload Answer Sheet/);
  assert.match(app, /data\?\.detail \|\| data\?\.error/);
  assert.match(relay, /\/api\/student-tests\/upload/);
  assert.match(
    relay,
    /https:\/\/ujjwal-pathak-app-566076646952\.asia-south1\.run\.app/,
  );
  assert.match(relay, /protected backend relay failed/);
  assert.match(relay, /headers\['x-test-id'\]/);
  assert.match(relay, /\/api\/uploads\/init/);
  assert.match(relay, /body\.ok !== true/);
  assert.doesNotMatch(relay, /student\.test\.uploadSubmission/);
});

test("APK sends test ID to protected backend and follows backend upload permission", async () => {
  const service = await read("mobile/src/services/mentorTests.ts");
  const screen = await read("mobile/src/screens/MentorTestScreen.tsx");
  assert.match(service, /PYTHON_BACKEND \+ '\/api\/student-tests\/upload'/);
  assert.match(service, /testId: opts\.testId/);
  const uploader = service.match(/export async function uploadAnswerSheet\([\s\S]*?(?=\nexport async function submitSelfMarks)/)?.[0] || "";
  assert.match(uploader, /byExtension: Record<string, string>/);
  assert.match(uploader, /Unsupported answer sheet\. Use PDF, JPEG, PNG, or WebP/);
  assert.match(uploader, /fetch\(PYTHON_BACKEND \+ '\/api\/student-tests\/upload'/);
  assert.doesNotMatch(uploader, /fetch\(APPS_SCRIPT_URL,\s*\{/);
  assert.match(service, /answerUploadAllowed: flag\(src\?\.answerUploadAllowed\)/);
  assert.match(service, /uploadedAnswerUrl\?\.startsWith\('\/'\) \? `\$\{PYTHON_BACKEND\}\$\{uploadedAnswerUrl\}`/);
  assert.match(screen, /uploadAnswerSheet\(\{ testId, base64, mimeType: mime, filename: name \}\)/);
  assert.match(screen, /const uploadOpen = answerUploaded \? meta\?\.answerUploadAllowed === true : meta\?\.answerUploadAllowed !== false/);
  assert.match(screen, /\{uploadOpen \? \(/);
  assert.match(screen, /Uploads are closed for this test/);
});

test("tracker proof limits agree at 15 MiB and use the single-request route", async () => {
  const web = await read("api.js");
  const nodeUpload = await read("lib/proof-upload.js");
  const privateProof = await read("lib/private-proof.js");
  const server = await read("server.js");
  const nativeClient = await read("mobile/src/api/client.ts");
  const nativeScreen = await read("mobile/src/screens/AddStudyLogScreen.tsx");
  const nativeViewer = await read("mobile/src/services/privateProof.ts");
  assert.match(web, /support\?\.maxBytes!==15\*1024\*1024/);
  assert.match(web, /binary\.length>15\*1024\*1024/);
  assert.match(web, /fetch\('\/api\/proof-upload'/);
  assert.match(web, /size>15\*1024\*1024/);
  assert.doesNotMatch(web, /\/api\/upload\/init/);
  assert.match(nodeUpload, /MAX_PROOF_BYTES = 15 \* 1024 \* 1024/);
  assert.match(privateProof, /const MAX = 15 \* 1024 \* 1024/);
  assert.match(server, /Proof must be 15 MB or smaller/);
  assert.match(nativeClient, /support\.maxBytes!==15\*1024\*1024/);
  assert.match(nativeScreen, /const MAX_PROOF_BYTES = 15 \* 1024 \* 1024/);
  assert.match(nativeViewer, /e\.loaded>15\*1024\*1024/);
});
