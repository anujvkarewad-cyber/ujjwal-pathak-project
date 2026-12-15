# Student gateway ops

Patch source for the student webapp + APK (applied by deploy and OTA workflows).

- `student-live-quiz.patch` — current gateway feature patch (continuous byte-level upload progress v2.9.17).
- `student-dashboard-recovery.patch` — legacy recovery patch (applied only when it still checks clean).
- `apply-student-test-materials.mjs` — adds QP, answer-sheet, and suggested-scheme links after upload/evaluation; phase 1 remains unchanged. Applied in both the gateway recovery and Android OTA workflows.
- `student-test-materials.test.mjs` — verifies the transformation, post-upload unlock timing, and fail-closed behavior.
