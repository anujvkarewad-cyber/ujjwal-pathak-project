#!/usr/bin/env bash
# Post-deploy smoke test. Runs against the LIVE service and exits non-zero if
# anything the mentor app depends on is missing. Run this after EVERY deploy:
#
#     ./scripts/verify-deploy.sh                 # default service
#     ./scripts/verify-deploy.sh https://host    # any URL
#
# It answers the two questions that cost us a day:
#   1. did the SPA build with the Apps Script URL (not the mock adapter)?
#   2. is the backend endpoint set the app calls actually deployed?
set -uo pipefail

URL="${1:-https://ujjwal-pathak-app-566076646952.asia-south1.run.app}"
fail=0
ok()   { printf '  \033[32m✓\033[0m %s\n' "$1"; }
bad()  { printf '  \033[31m✗\033[0m %s\n' "$1"; fail=1; }

echo "verify-deploy: $URL"

# 1. health
health=$(curl -fsS --max-time 30 "$URL/api/health" 2>/dev/null) || health=""
if [[ "$health" == *'"ok":true'* ]]; then
  ok "health: $health"
  if printf '%s' "$health" | python3 -c 'import json,sys; d=json.load(sys.stdin); sys.exit(0 if int(d.get("questions", 0)) < 6000 else 1)'; then
    ok "health question count confirms Nov-27 Live Quiz pool is purged"
  else
    bad "health question count still includes Live Quiz pool: $health"
  fi
else
  bad "health endpoint failed: ${health:-no response}"
fi

# 2. the served bundle
bundle=$(curl -fsS --max-time 60 "$URL/" | grep -o '/static/js/main\.[a-z0-9]*\.js' | head -1)
if [[ -z "$bundle" ]]; then
  bad "index.html did not reference a main bundle"
else
  js=$(curl -fsS --max-time 120 "$URL$bundle")
  size=$(printf '%s' "$js" | wc -c | tr -d ' ')
  ok "bundle $bundle ($size bytes)"

  # 2a. Apps Script URL baked in — without it the app silently runs on mock data
  if [[ "$js" == *"script.google.com/macros/s/"*"/exec"* ]]; then
    ok "Apps Script URL is baked in (real roster/profile data)"
  else
    bad "Apps Script URL MISSING from the bundle — every apiCall page would show mock data"
  fi

  # 2b. endpoints the mentor flow needs
  for marker in "/api/mentor-workspace/send" "/api/notes-inbox" "/api/messages/reply"; do
    if [[ "$js" == *"$marker"* ]]; then ok "bundle calls $marker"; else bad "bundle never calls $marker"; fi
  done

  # 2c. the one-tap send button label (proves the direct-send build)
  if [[ "$js" == *"Send now"* ]]; then ok "one-tap send UI present"; else bad "one-tap send UI missing"; fi

  # 2d. the removed review detour must be gone
  if [[ "$js" == *"Review reply"* ]]; then bad "old 'Review reply' detour is still in the bundle"; else ok "old 'Review reply' detour removed"; fi

  # 2d-bis. removed Live Quiz tab / API client must not remain in the bundle
  if [[ "$js" == *"/api/live-quiz-admin"* || "$js" == *"nav-live-quiz"* ]]; then
    bad "removed Live Quiz UI/client is still in the bundle"
  else
    ok "Live Quiz UI/client removed from bundle"
  fi

  # 2e. per-student access switch in Daily tracker · Dates (the data-testid prefix
  # survives minification, so this is proof the SPA was built from current source)
  if [[ "$js" == *"access-toggle-"* ]]; then ok "per-student access switch shipped"; else bad "per-student access switch MISSING — an older SPA is still being served"; fi
  # 2g. student start-day progress & timeline UI in Target Plans
  if [[ "$js" == *"start-day-progress"* && "$js" == *"start-day-timeline"* ]]; then ok "student start-day progress & timeline UI present"; else bad "student start-day progress & timeline UI MISSING from bundle"; fi

  # Release-specific checks: these must be present before a new revision is
  # considered live. The older generic access-toggle marker also existed in the
  # stale bundle and was not enough to prove the current source was deployed.
  for marker in "Published files" "Edit audience" \
                "Optional. Leave blank to use an automatic chapter-based name." \
                "test-chapter-group" "Choose at least one chapter for this subject." \
                "Test batches" "Test groups" \
                "Select one or more batches, or choose All Batches." \
                "Select Group 1, Group 2, or Both. All Groups includes everyone." \
                "Choose at least one chapter for this test." \
                "After this test window closes, any uploaded question paper and answer sheet will appear in student Materials under" \
                "This chapter selection filters the MCQ question bank for" \
                "sq-chapter-locked-cohort" \
                "After Result Batch 1 With Classes" \
                "Last 25 days planner batch" \
                "live-quiz-studio" \
                "UMP0000 Live Test Gate Active" \
                "upload-answer-key-pdf-label" \
                "question-timer-select" \
                "student-tracker-history" \
                "student-tests-summary" \
                "student-solved-summary" \
                "tracker-load-more" \
                "solved-load-more" \
                "Daily Tracker submissions" \
                "Given tests" \
                "Pending tests" \
                "Solved Questions & Chapters" \
                "sq-export-pdf" \
                "Export PDF" \
                "Chapter Summary" \
                "Chap. submitted" \
                "Student-wise Submission Report" \
                "Submitted work" \
                "Submission Sheet Details" \
                "Status / chapter progress" \
                "Chapters:" \
                "Pending / not submitted" \
                "Exempt subjects" \
                "Phone not recorded" \
                "cohort-" \
                "Finished"; do
    if [[ "$js" == *"$marker"* ]]; then ok "bundle includes '$marker'"; else bad "bundle is missing '$marker' — stale frontend is still serving"; fi
  done
  # 2e-bis. the Students page number column, called out separately because it
  # shipped three times in a bundle that did not contain it. A missing marker here
  # means the served JS predates the feature - rebuild, do not re-deploy.
  if [[ "$js" == *"Phone not recorded"* ]]; then
    ok "Students page carries the contact-number column"
  else
    bad "served bundle has no contact-number column — it predates the phone feature, so the deployed frontend is stale"
  fi

  # 2f. the solved-questions CSV export was replaced by the designed PDF report
  if [[ "$js" == *"sq-export-csv"* ]]; then bad "old solved-questions CSV export is still in the bundle"; else ok "solved-questions CSV export removed"; fi
  # 2g. advisory only: the old batch-wide pill must not come back
  if [[ "$js" == *"ON/OFF"* ]]; then echo "  ! advisory: a batch-wide 'ON/OFF' control appears in this bundle — confirm it is not the removed batch access switch"; fi
fi

# 3. backend surface — openapi.json is the authoritative route list
spec=$(curl -fsS --max-time 30 "$URL/openapi.json" 2>/dev/null) || spec=""
if [[ -z "$spec" ]]; then
  bad "openapi.json unavailable"
else
  for path in /api/mentor-workspace/send /api/mentor-workspace/review /api/notes-inbox \
              /api/notes-inbox/skip /api/notes-inbox/unskip /api/messages/send /api/messages/reply \
              /api/student-targets/all-progress /api/student-dashboard/solved-question-chapters \
              /api/student-dashboard/students/{student_id}/activity \
              /api/student-dashboard/students/{student_id}/history/{kind} \
              /api/test-history/{student_id}/summary \
              /api/student-auth/ump9999-status /api/live-quiz/pdf-health \
              /api/live-quiz/mentor/quizzes /api/live-quiz/mentor/parse-pdf \
              /api/live-quiz/mentor/parse-answer-pdf /api/live-quiz/student/list; do
    if printf '%s' "$spec" | grep -q "\"$path\""; then ok "route $path deployed"; else bad "route $path NOT deployed"; fi
  done
  lq_pdf_health=$(curl -fsS --max-time 30 "$URL/api/live-quiz/pdf-health" 2>/dev/null) || lq_pdf_health=""
  if [[ -n "$lq_pdf_health" ]] && printf '%s' "$lq_pdf_health" | python3 -c 'import json,sys; d=json.load(sys.stdin); sys.exit(0 if d.get("ok") and d.get("pymupdf") and d.get("pypdf") and d.get("extractedQuestions") == 1 and d.get("separatePdfSelfTestOk") else 1)'; then
    ok "Live Quiz PDF parser self-test verified live: $lq_pdf_health"
  else
    bad "Live Quiz PDF parser self-test failed: ${lq_pdf_health:-no response}"
  fi
  ump9999_status=$(curl -fsS --max-time 30 "$URL/api/student-auth/ump9999-status" 2>/dev/null) || ump9999_status=""
  # Reset integrity is a release invariant. Current access state is not: mentors
  # can intentionally disable a student (or an attempt window can close) without
  # invalidating the completed reset. Keep that mutable state advisory so it does
  # not roll back an otherwise healthy deployment.
  if [[ -n "$ump9999_status" ]] && printf '%s' "$ump9999_status" | python3 -c 'import json,sys; d=json.load(sys.stdin); sys.exit(0 if d.get("exists") and not d.get("master") and d.get("hasPasswordHash") and d.get("resetApplied") and d.get("loginSelfTestOk") else 1)'; then
    ok "UMP9999 reset integrity verified live: $ump9999_status"
    if ! printf '%s' "$ump9999_status" | python3 -c 'import json,sys; d=json.load(sys.stdin); sys.exit(0 if d.get("accessEnabled") else 1)'; then
      echo "  ! advisory: UMP9999 access is currently OFF; reset integrity is intact and this does not block deployment"
    fi
  else
    bad "UMP9999 reset integrity check failed: ${ump9999_status:-no response}"
  fi
  if printf '%s' "$spec" | python3 -c 'import json,sys; schema=json.load(sys.stdin)["components"]["schemas"]["CreateSolvedQuestionChapterBody"]; props=schema.get("properties", {}); sys.exit(0 if "exclusiveGroup" in props else 1)'; then
    ok "CreateSolvedQuestionChapterBody includes exclusiveGroup cohort scoping"
  else
    bad "CreateSolvedQuestionChapterBody schema missing exclusiveGroup"
  fi
  if printf '%s' "$spec" | python3 -c 'import json,sys; schema=json.load(sys.stdin)["components"]["schemas"]["TestCreate"]; required=schema.get("required", []); sys.exit(0 if "chapters" in required and "title" not in required else 1)'; then
    ok "TestCreate requires chapters and allows an optional title"
  else
    bad "TestCreate schema is stale: chapters must be required and title optional"
  fi
  # every protected route must demand a token (401 without one)
  code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 30 -X POST -H 'Content-Type: application/json' -d '{}' "$URL/api/mentor-workspace/send")
  if [[ "$code" == "401" || "$code" == "403" ]]; then ok "protected routes demand a token ($code)"; else bad "send route answered $code without a token"; fi

  # retired Live Quiz admin router must be absent (404, not 200/401)
  if printf '%s' "$spec" | grep -q '"/api/live-quiz-admin'; then
    bad "retired /api/live-quiz-admin route still in openapi.json"
  else
    ok "retired /api/live-quiz-admin absent from openapi.json"
  fi
  lq_code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 30 "$URL/api/live-quiz-admin/pool")
  if [[ "$lq_code" == "404" ]]; then ok "/api/live-quiz-admin/pool returns 404"; else bad "/api/live-quiz-admin/pool returned $lq_code (expected 404)"; fi
fi

# 4. SPA deep links must serve the app (not a 404) — students/profiles open by URL
for path in "/" "/students" "/students/UMP0011" "/batches" "/target-plans" "/messages" "/notes-inbox" "/daily-live-quiz"; do
  code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 30 "$URL$path")
  if [[ "$code" == "200" ]]; then ok "page $path ($code)"; else bad "page $path returned $code"; fi
done

if [[ $fail -ne 0 ]]; then
  echo
  echo "DEPLOY FAILED VERIFICATION — do not hand this over. Fix, redeploy, run again."
  exit 1
fi
echo
echo "All checks passed."
