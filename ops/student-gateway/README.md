# Student gateway ops

Patch source for the student webapp + APK (applied by deploy and OTA workflows).

- `student-live-quiz.patch` — current gateway feature patch (exemptions v2.9.8).
- `student-dashboard-recovery.patch` — legacy recovery patch (applied only when it still checks clean).
- `apply-student-test-materials.mjs` — keeps paper, answer-sheet, and suggested-scheme links available after upload/evaluation.
- `student-test-materials.test.mjs` — verifies the post-upload materials behavior.
- `enforce-test-upload-window.mjs` — routes web and APK answer uploads through `/api/student-tests/upload`, so backend window/makeup enforcement applies; disables closed-window upload UI.
- `enforce-test-upload-window.test.mjs` — verifies both clients carry the test ID and use the protected upload endpoint.
