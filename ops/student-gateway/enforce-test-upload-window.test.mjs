import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";

const read = (path) => readFile(path, "utf8");

test("web uploads carry test ID and display closed-window state", async () => {
  const app = await read("app.js");
  const channel = await read("web-tests.js");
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
  assert.match(app, /meta\.readOnly === true \|\| meta\.status === 'closed'/);
  assert.match(app, /meta\.lateUploadAllowed !== true/);
  assert.match(app, /test\.answerUploadAllowed \? .*Upload answer sheet/);
  assert.match(app, /data-test-upload/);
  assert.match(channel, /lateUploadAllowed: item\.lateUploadAllowed === true/);
  assert.match(channel, /answerUploadAllowed: item\.answerUploadAllowed === true/);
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

test("APK upload uses backend deadline enforcement and hides closed-window picker", async () => {
  const service = await read("mobile/src/services/mentorTests.ts");
  const screen = await read("mobile/src/screens/MentorTestScreen.tsx");
  assert.match(service, /PYTHON_BACKEND \+ '\/api\/student-tests\/upload'/);
  assert.match(service, /X-Test-Id/);
  assert.match(
    service,
    /readOnly: \(meta\.readOnly === true \|\| meta\.status === 'closed'\) && meta\.lateUploadAllowed !== true/,
  );
  assert.match(screen, /testId: meta\?\.testId \|\| testId/);
  assert.match(screen, /uploading \|\| evaluated \|\| meta\?\.readOnly/);
  assert.match(screen, /!meta\?\.readOnly \? \(/);
  assert.match(screen, /meta\?\.readOnly \? \(/);
  assert.match(screen, /answer-sheet upload is disabled/i);
});
