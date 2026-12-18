# Student gateway ops

Patch source for the student webapp + APK (applied by deploy and OTA workflows).

- `student-live-quiz.patch` — current gateway feature patch (exemptions v2.9.8).
- `student-test-timer.patch` — per-student Start Test / End Test timer UI for web + native app; apply after `student-live-quiz.patch`.
- `student-dashboard-recovery.patch` — legacy recovery patch (applied only when it still checks clean).
