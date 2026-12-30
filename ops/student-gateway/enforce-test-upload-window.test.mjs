import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";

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
  assert.match(
    screen,
    /const answerUploaded = meta\?\.answerSheetUploaded === true \|\| Boolean\(meta\?\.uploadedAnswerUrl\);/,
  );
  assert.match(screen, /const marksOpen = meta\?\.marksSubmissionAllowed === true;/);
  assert.match(screen, /const refreshed = await refreshMeta\(\);/);
  assert.doesNotMatch(screen, /setUploadedUrl\(url\)/);
  assert.doesNotMatch(screen, /answerUrl: uploadedUrl/);
  assert.match(service, /answerUrl: res\?\.answerUrl \|\| ''/);
  assert.doesNotMatch(service, /\.\.\.\(opts\.answerUrl/);
});

test("APK OTA applies and verifies the protected upload patch before publishing", async () => {
  const workflowPath = fileURLToPath(
    new URL("../../.github/workflows/publish-apk-ota.yml", import.meta.url),
  );
  const workflow = await read(workflowPath);
  const patchStep = workflow.indexOf("enforce-test-upload-window.mjs");
  const publishStep = workflow.indexOf("eas-cli@");
  assert.ok(patchStep >= 0, "OTA must apply the protected upload patch");
  assert.ok(publishStep > patchStep, "the patch must run before the EAS publish");
  assert.match(workflow, /node --test .*enforce-test-upload-window\.test\.mjs/);
  assert.match(workflow, /node --check lib\/answer-upload\.js/);

  const recoveryPath = fileURLToPath(
    new URL("../../.github/workflows/deploy-student-gateway-recovery.yml", import.meta.url),
  );
  const recovery = await read(recoveryPath);
  assert.doesNotMatch(recovery, /continue-on-error:\s*true/);
  assert.doesNotMatch(recovery, /npm run typecheck\s*\|\|\s*true/);
  assert.doesNotMatch(recovery, /ota-preflight\.cjs --publish\s*\|\|\s*true/);
  assert.match(recovery, /npm run typecheck/);
  assert.match(recovery, /node tools\/ota-preflight\.cjs --publish/);
});
