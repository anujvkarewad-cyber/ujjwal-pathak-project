# Student gateway ops

Patch source for the student webapp + APK (applied by deploy and OTA workflows).

- `student-live-quiz.patch` — current gateway feature patch (continuous byte-level upload progress v2.9.17).
- `student-test-timer.patch` — per-student Start Test / End Test timer UI for web + native app; applied after the live-quiz and test-error patches.
- `student-dashboard-recovery.patch` — legacy recovery patch (applied only when it still checks clean).
- `apply-student-test-materials.mjs` — adds QP, answer-sheet, and suggested-scheme links after upload/evaluation; phase 1 remains unchanged. Applied in both the gateway recovery and Android OTA workflows.
- `student-test-materials.test.mjs` — verifies the transformation, post-upload unlock timing, and fail-closed behavior.
- `enforce-test-upload-window.mjs` — routes web and APK answer uploads through `/api/student-tests/upload`, so backend window/makeup enforcement applies; keeps the upload UI available for mentor-reopened paper tests and hides it for other closed tests. The APK screen treats only backend-recorded sheets as uploaded, waits for an authoritative refresh, and does not send a local/caller Drive URL as marks-submission proof. The APK OTA workflow applies this patch before publishing.
- `enforce-test-upload-window.test.mjs` — verifies both clients carry the test ID and use the protected upload endpoint, checks the server-confirmed upload/marks gates, and guards strict OTA typecheck and runtime-preflight steps.
