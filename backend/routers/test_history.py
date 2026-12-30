"""Student test-history sync (consent-gated) + mentor read endpoints.

Students upload their mentor-test attempts here:
- MCQ tests: auto-graded score (score/total/scorePct).
- Paper tests: the submission record, then the SELF-EVALUATED marks the
  student writes after checking his answer sheet with the answer key and
  marking scheme — this is how the mentor learns what marks the student
  gave himself.

Sync contract mirrors /api/progress-sync (student_sync.py):
- Consent must be ON for the student (Profile → share progress).
- X-Sync-Token = HMAC-SHA256(studentId) when SYNC_SECRET is configured;
  without a secret the endpoint runs in documented dev mode.
- Paper-test entries upsert in place per student+test (one submission,
  marks can be updated); MCQ attempts append (entry id is unique).
"""
import asyncio
import time
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Request

from auth import require_mentor, verify_sync_token
from config import settings
from db import (
    ANALYTICS_AUDIT_SYNC,
    ANALYTICS_CONSENTS,
    ANALYTICS_TEST_HISTORY,
    ANSWER_SHEET_FILES,
    LATE_TEST_UPLOAD_UNLOCKS,
    MENTOR_TESTS,
    STUDENT_ACCOUNTS,
    get_db,
)
from models import TestHistorySyncRequest
from routers import access_events as access_lib
import push as push_service
from push import matches_audience  # still the rule for pushes; the sheet bucket rule below is what the rosters use

router = APIRouter(prefix="/api", tags=["test-history"])

_last_sync: dict = {}

# The Students sheet's Group cell is a BUCKET, not a set: "Group 1", "Group 2" or
# "Both" (live counts 17-Oct-2026 among students with an account: 77 / 54 / 37). A test
# is published to exactly one bucket and only that bucket's students owe it.
#
# This is the owner's rule, stated 17-Oct-2026 after the first sheet-backed version kept
# listing "Both" students under a "Group 2" test (because Both contains group 2) and
# printing them as "Group 1 + Group 2", which read like Group 1 students had been dragged
# into a Group 2 test. They were not, and they are not: a test aimed at Group 2 shows the
# Group 2 rows of that batch, full stop. A test aimed at "Both Groups" shows the "Both"
# rows. Nobody appears in a test they were not published for.
from group_bucket import (
    GROUP_BUCKETS,
    batch_matches as _batch_matches_any,
    bucket_matches as _bucket_matches_any,
    bucket_of as _bucket,
    group_text_of as _group_text,
    resolve_test_audience,
)

SCOPE_TTL_SEC = 120
SCOPE_SHEET_READ_TIMEOUT_SEC = 6.0
_scope_cache: dict = {"at": None, "rows": {}, "ok": False}


def _batch_matches(want, have: str) -> bool:
    """A student's batch against a test's batch(es) - accepts the list and the legacy string."""
    return _batch_matches_any(want, have)


def _header_index(header: list, *names: str) -> int:
    lowered = [str(h or "").strip().casefold() for h in header]
    for name in names:
        if name in lowered:
            return lowered.index(name)
    return -1


async def _sheet_scopes() -> dict:
    """studentId -> {"batch","groups"} straight from the Students tab, cached briefly.

    Read failure is not fatal: the caller falls back to the app's own records and the
    response says so, because a Sheets hiccup must not blank out the submissions page.
    """
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    if _scope_cache["rows"] and _scope_cache["at"] and (now - _scope_cache["at"]).total_seconds() < SCOPE_TTL_SEC:
        return _scope_cache["rows"]
    out: dict[str, dict] = {}
    ok = False
    try:
        from routers.student_auth import _sheet_students_rows

        # Grouping should remain available even when the external roster sheet is
        # responsive only after its much longer general-purpose request timeout.
        # On timeout the existing app-record fallback keeps every submitted attempt
        # visible and marks the response scope as degraded.
        rows = await asyncio.wait_for(_sheet_students_rows(), timeout=SCOPE_SHEET_READ_TIMEOUT_SEC)
        ok = True
        header = rows[0] if rows else []
        i_sid = _header_index(header, "student id", "studentid", "id")
        i_grp = _header_index(header, "group")
        i_batch = _header_index(header, "batch")
        for row in rows[1:]:
            if i_sid < 0 or len(row) <= i_sid:
                continue
            sid = _clean_sid(row[i_sid])
            if not sid:
                continue
            raw_group = str(row[i_grp]).strip() if 0 <= i_grp < len(row) else ""
            out[sid] = {
                "batch": str(row[i_batch]).strip() if 0 <= i_batch < len(row) else "",
                "bucket": _bucket(raw_group),
                # displayed exactly as the sheet writes it: "Both" stays "Both"
                "groupText": _group_text(raw_group),
            }
    except Exception as exc:  # noqa: BLE001 - sheet is an enhancement, never a hard dep
        from logging import getLogger

        getLogger("push.test-history").warning("students sheet unreadable, using app records: %s", exc)
    if ok and out:
        _scope_cache.update(at=now, rows=out, ok=True)
    return out


def _clean_sid(value) -> str:
    return str(value or "").strip().upper()


def _normal_test_title(value) -> str:
    return " ".join(str(value or "").casefold().split())


def _match_test_metadata(entry: dict, tests_by_title: dict[str, list[dict]]) -> Optional[dict]:
    """Recover test metadata when older student attempts carry a stale test ID.

    Student builds have historically sent IDs that no longer match the mentor-test
    document. Exact title is a safe first join; when titles repeat, use matching
    subject/date/batch fields and only accept an unambiguous best candidate.
    """
    candidates = tests_by_title.get(_normal_test_title(entry.get("title")), [])
    if not candidates:
        return None
    if len(candidates) == 1:
        return candidates[0]

    scores: list[tuple[int, dict]] = []
    for candidate in candidates:
        score = 0
        subject = str(entry.get("subject") or "").strip().casefold()
        candidate_subject = str(candidate.get("subject") or "").strip().casefold()
        if subject and candidate_subject:
            if subject != candidate_subject:
                continue
            score += 4

        entry_date = str(entry.get("test_date") or entry.get("testDate") or "")[:10]
        candidate_date = str(candidate.get("test_date") or candidate.get("testDate") or "")[:10]
        if entry_date and candidate_date:
            if entry_date != candidate_date:
                continue
            score += 2

        entry_batch = str(entry.get("batch") or "").strip()
        candidate_batches = candidate.get("batches") or candidate.get("batch") or ""
        if entry_batch and candidate_batches:
            if not _batch_matches(candidate_batches, entry_batch):
                continue
            score += 1
        scores.append((score, candidate))

    if not scores:
        return None
    best_score = max(score for score, _candidate in scores)
    best = [candidate for score, candidate in scores if score == best_score]
    return best[0] if best_score > 0 and len(best) == 1 else None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@router.post("/test-history/sync")
async def sync_test_history(
    body: TestHistorySyncRequest,
    request: Request,
    x_sync_token: str = Header(default=""),
):
    if not verify_sync_token(body.studentId, x_sync_token):
        raise HTTPException(status_code=401, detail="Invalid sync token")

    db = get_db()
    consent = await db[ANALYTICS_CONSENTS].find_one({"studentId": body.studentId})
    if not consent or not consent.get("sharing"):
        raise HTTPException(status_code=403, detail="Sharing is disabled for this student")

    now_ts = time.time()
    last = _last_sync.get(body.studentId, 0)
    if now_ts - last < settings.sync_rate_limit_seconds:
        raise HTTPException(status_code=429, detail="Rate limited")
    _last_sync[body.studentId] = now_ts

    stored = 0
    for entry in body.entries:
        data = entry.model_dump()
        data["entryId"] = entry.id
        data["studentId"] = body.studentId
        if body.studentName:
            data["studentName"] = body.studentName
        if body.batch:
            data["batch"] = body.batch
        data["syncedAt"] = _now()
        await db[ANALYTICS_TEST_HISTORY].update_one(
            {
                "studentId": body.studentId,
                "testId": entry.testId,
                "kind": entry.kind,
                "entryId": entry.id,
            },
            {"$set": data},
            upsert=True,
        )
        stored += 1

    await db[ANALYTICS_AUDIT_SYNC].insert_one(
        {"at": _now(), "studentId": body.studentId, "action": "test_history_sync", "detail": {"entries": stored}}
    )
    return {"ok": True, "accepted": stored}


@router.get("/test-history")
async def list_test_history(
    student_id: Optional[str] = None,
    claims: dict = Depends(require_mentor),
):
    """Mentor view: latest-first test attempts of all students (or one)."""
    db = get_db()
    query = {"studentId": student_id} if student_id else {}
    docs = await db[ANALYTICS_TEST_HISTORY].find(query).sort("at", -1).to_list(None)
    for doc in docs:
        doc.pop("_id", None)
    return {"ok": True, "entries": docs}


@router.get("/test-history/groups")
async def mentor_test_history_groups(claims: dict = Depends(require_mentor)):
    """Mentor view: attempts folded per test + who is still missing.

    Declared BEFORE /test-history/{student_id} on purpose - FastAPI matches in
    registration order, and a route defined after would swallow "groups" as a
    student id and answer with an empty list.
    """
    db = get_db()
    groups = await build_test_groups(db)
    return {
        "ok": True,
        "groups": groups,
        "totalEntries": sum(g["entryCount"] for g in groups),
        "groupLabels": sorted({t for g in groups for t in g["groupLabels"]}),
        **_scope_summary(),
    }


@router.post("/test-history/groups/{test_key}/notify")
async def notify_missing_submissions(
    test_key: str,
    body: dict = Body(default_factory=dict),
    claims: dict = Depends(require_mentor),
):
    """Push ONLY the students listed as "still missing" for one test.

    Deliberately manual: the mentor clicks it per test. There is no auto-send, no
    schedule and no retry here - and it never touches the behaviour-push reminder
    budget, because a mentor asking "submit kar do" is an answer to a real gap, not a
    daily nudge. Students whose app is locked or who have no registered device are
    reported back instead of silently skipped.
    """
    db = get_db()
    groups = await build_test_groups(db)
    group = next((g for g in groups if g["key"] == test_key or g["testId"] == test_key), None)
    if not group:
        raise HTTPException(status_code=404, detail="Unknown test")
    if not group["knownAudience"]:
        raise HTTPException(status_code=400, detail="This record has no test on file, so its audience is unknown")
    missing = [r["studentId"] for r in group["notSubmitted"]]
    if not missing:
        return {"ok": True, "sent": 0, "targets": [], "reason": "everyone in the audience has submitted"}

    title = str(body.get("title") or group["title"] or "Pending test").strip()[:120]
    note = str(body.get("message") or "").strip()[:300]
    text = note or (
        f"{title} is still waiting for your submission. Open the Tests tab to attempt it."
        if group["kind"] != "paper-test" else
        f"Upload your answer for {title} and add the marks you scored."
    )
    registered = set(await push_service.students_with_devices())
    reachable = [sid for sid in missing if sid in registered]
    no_device = [sid for sid in missing if sid not in registered]
    sent = await push_service.push_to_students(
        reachable, f"📝 {title}"[:200], text[:180], link="tests", tag=f"test-missing-{test_key}"[:64],
    )
    await db[ANALYTICS_AUDIT_SYNC].insert_one({
        "at": _now(), "studentId": claims.get("sub") or "mentor", "action": "test_history_notify",
        "detail": {"testKey": test_key, "targets": len(reachable), "sent": sent, "noDevice": no_device},
    })
    return {"ok": True, "sent": sent, "targets": reachable, "noDevice": no_device}


@router.get("/test-history/{student_id}/summary")
async def mentor_student_test_summary(student_id: str, _mentor=Depends(require_mentor)):
    """One student's mentor-test attempts plus assigned tests still pending.

    The flat attempt feed answers "what did this student take"; the grouped feed
    answers "what was this student expected to take".  Keeping both in one
    mentor-authenticated response lets the profile show given and pending tests
    without shipping the whole cohort roster to the browser.
    """
    sid = _clean_sid(student_id)
    if not sid:
        raise HTTPException(status_code=400, detail="A valid student ID is required.")
    db = get_db()
    if not await db[STUDENT_ACCOUNTS].find_one({"studentId": sid}, {"_id": 1}):
        raise HTTPException(status_code=404, detail="Student not found.")
    return {"ok": True, "studentId": sid, **await student_test_summary(db, sid)}


@router.post("/test-history/groups/{test_key}/reopen-uploads")
async def reopen_missing_paper_uploads(test_key: str, claims: dict = Depends(require_mentor)):
    """Grant a one-time, per-student late answer-sheet upload to missing students."""
    db = get_db()
    groups = await build_test_groups(db)
    group = next((item for item in groups if item["key"] == test_key or item["testId"] == test_key), None)
    if not group:
        raise HTTPException(status_code=404, detail="Unknown test")
    if (group.get("kind") or "") != "paper-test" or not group.get("testId"):
        raise HTTPException(status_code=400, detail="Late uploads are only available for paper tests")
    test = await db[MENTOR_TESTS].find_one({"testId": group["testId"], "published": True})
    if not test or not _window_finished(test):
        raise HTTPException(status_code=409, detail="Reopen uploads after the regular test window has closed")

    from routers.student_tests import _account, window_state

    now = datetime.now(timezone.utc)
    now_iso = now.isoformat(timespec="seconds")
    opened: list[dict] = []
    already_open: list[str] = []
    still_open_by_deadline: list[str] = []
    already_uploaded: list[str] = []
    for student in group.get("uploadPending") or []:
        sid = _clean_sid(student.get("studentId"))
        if not sid:
            continue
        if await db[ANSWER_SHEET_FILES].find_one({"studentId": sid, "testId": group["testId"]}):
            already_uploaded.append(sid)
            continue
        account = await _account(db, sid)
        extra = await access_lib.makeup_minutes(db, sid, test, account)
        personal_window = access_lib.shifted_view(test, extra)
        if window_state(personal_window, int(now.timestamp() * 1000)) == "open":
            still_open_by_deadline.append(sid)
            continue
        key = {"studentId": sid, "testId": group["testId"]}
        old = await db[LATE_TEST_UPLOAD_UNLOCKS].find_one(key)
        if old and old.get("status") == "open":
            already_open.append(sid)
            continue
        await db[LATE_TEST_UPLOAD_UNLOCKS].update_one(
            key,
            {
                "$set": {"status": "open", "reopenedAt": now_iso, "openedBy": claims.get("sub") or "mentor"},
                "$setOnInsert": {"studentId": sid, "testId": group["testId"], "createdAt": now_iso},
                "$inc": {"reopenCount": 1},
            },
            upsert=True,
        )
        opened.append({"studentId": sid, "studentName": student.get("studentName") or sid})

    await db[ANALYTICS_AUDIT_SYNC].insert_one({
        "at": now_iso,
        "studentId": claims.get("sub") or "mentor",
        "action": "paper_test_late_upload_reopen",
        "detail": {"testId": group["testId"], "opened": [row["studentId"] for row in opened]},
    })
    return {
        "ok": True,
        "testId": group["testId"],
        "opened": opened,
        "openedCount": len(opened),
        "alreadyOpen": already_open,
        "stillOpenByDeadline": still_open_by_deadline,
        "alreadyUploaded": already_uploaded,
        "message": "Each newly opened student may upload one answer sheet; access closes automatically after that upload.",
    }


@router.get("/test-history/{student_id}")
async def student_test_history(student_id: str, claims: dict = Depends(require_mentor)):
    db = get_db()
    docs = await db[ANALYTICS_TEST_HISTORY].find({"studentId": student_id}).sort("at", -1).to_list(None)
    for doc in docs:
        doc.pop("_id", None)
    return {"ok": True, "studentId": student_id, "entries": docs}


async def student_test_summary(db, student_id: str) -> dict:
    """Fold one student's attempts and select only that student's pending rows."""
    sid = _clean_sid(student_id)
    docs = (
        await db[ANALYTICS_TEST_HISTORY]
        .find({"studentId": sid})
        .sort("at", -1)
        .to_list(None)
    )
    groups = await build_test_groups(db)
    meta_by_key = {
        str(group.get("testId") or group.get("key") or ""): group
        for group in groups
        if group.get("testId") or group.get("key")
    }

    folded: dict[str, list[dict]] = {}
    for doc in docs:
        tid = _clean_sid(doc.get("testId"))
        key = tid or f"title::{str(doc.get('title') or '').strip().lower()}"
        folded.setdefault(key, []).append(doc)

    given: list[dict] = []
    for key, attempts in folded.items():
        attempts = sorted(attempts, key=lambda row: str(row.get("at") or ""), reverse=True)
        if not attempts:
            continue
        latest = attempts[0]
        best = next((row for row in attempts if row.get("scorePct") is not None), latest)
        meta = meta_by_key.get(key) or {}
        answer_url = next(
            (str(row.get("answerUrl") or "").strip() for row in attempts if str(row.get("answerUrl") or "").strip()),
            "",
        )
        given.append({
            "key": key,
            "testId": str(meta.get("testId") or latest.get("testId") or ""),
            "title": meta.get("title") or latest.get("title") or "Untitled test",
            "kind": meta.get("kind") or latest.get("kind") or "",
            "subject": meta.get("subject") or latest.get("subject") or "",
            "testDate": meta.get("testDate") or latest.get("test_date") or "",
            "batch": meta.get("batch") or latest.get("batch") or "",
            "audienceGroup": meta.get("audienceGroup") or "",
            "attempts": len(attempts),
            "lastAt": latest.get("at"),
            "bestAt": best.get("at"),
            "score": best.get("score"),
            "total": best.get("total"),
            "scorePct": best.get("scorePct"),
            "selfMarks": bool(best.get("selfMarks")),
            "answerUrl": answer_url,
            "note": latest.get("note") or latest.get("remarks") or "",
        })
    given.sort(key=lambda row: str(row.get("lastAt") or ""), reverse=True)

    pending: list[dict] = []
    audience_unknown: list[dict] = []
    for group in groups:
        base = {
            "key": group.get("key") or group.get("testId") or "",
            "testId": group.get("testId") or "",
            "title": group.get("title") or "Untitled test",
            "kind": group.get("kind") or "",
            "subject": group.get("subject") or "",
            "testDate": group.get("testDate") or "",
            "batch": group.get("batch") or "",
            "audienceGroup": group.get("audienceGroup") or "",
        }
        if any(str(row.get("studentId") or "").upper() == sid for row in group.get("notSubmitted") or []):
            pending.append(base)
        if any(str(row.get("studentId") or "").upper() == sid for row in group.get("unknownScope") or []):
            audience_unknown.append(base)

    scope = _scope_summary()
    return {
        "given": given,
        "pending": pending,
        "audienceUnknown": audience_unknown,
        "scopeSource": scope["scopeSource"],
        "scopeNote": scope["scopeNote"],
    }


# --------------------------------------------------------------------------- #
# mentor view: submissions grouped per test, with the people who owe one
# --------------------------------------------------------------------------- #


def _window_finished(meta: dict, now: Optional[datetime] = None) -> bool:
    """Has this test's window closed?

    Mirrors student_tests.window_state so the mentor screen and the student app cannot
    disagree about which tests are done. No window_end means "always open" - a test
    without a deadline is never finished, it just keeps collecting submissions.
    """
    end = access_lib.as_utc(meta.get("window_end"), end_of_day=True)
    if end is None:
        return False
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc) > end


async def build_test_groups(db) -> list[dict]:
    """One item per test that has submissions (or is published), with two rosters.

    A flat attempt list cannot answer the only question that matters after a test goes
    out: who has NOT submitted. That needs each student's batch and group, and here that
    lives in the Google Sheet (the app's own group column is empty for 163 of 168
    accounts). The rule, stated by the owner on 17-Oct-2026 after an earlier version
    listed the wrong people:

      * the sheet's Group cell is a bucket - "Group 1", "Group 2" or "Both" - and a
        test published to one bucket is owed by exactly that bucket of that batch;
      * a "Both" student is NOT a Group 2 student for this purpose, so they do not turn
        up in a Group 2 test, and no student is ever labelled "Group 1 + Group 2";
      * the app's records are the fallback only while the sheet is unreadable;
      * a student the sheet gives no group to is never counted as "did not submit" for a
        group test - they are listed under "group not set in the sheet" to be fixed,
        rather than accused of missing something they may never have received.

    Several buckets and several batches at once (authoring form, 14-Dec-2026): the form
    lets the owner tick "Group 1" and "Both" together and every batch. Those selections
    are stored as the ``groups`` / ``batches`` arrays; ``resolve_test_audience`` reads
    them (falling back to the scalar ``group`` / ``batch`` for older tests). Reading only
    the scalar mapped "All Groups" to the *Both* bucket, which reported a 300-student
    test as 77 and hid everyone else - the bug this docstring used to describe as
    intended. The audience now covers every selected bucket in every selected batch, and
    each one is reported separately in ``breakdown`` (batch x group).
    """
    entries = await db[ANALYTICS_TEST_HISTORY].find({}).sort("at", -1).to_list(None)
    sheet = await _sheet_scopes()
    tests: dict[str, dict] = {}
    tests_by_title: dict[str, list[dict]] = {}
    async for doc in db[MENTOR_TESTS].find({}, {"_id": 0}):
        tid = _clean_sid(doc.get("testId"))
        if tid:
            tests[tid] = doc
            title_key = _normal_test_title(doc.get("title"))
            if title_key:
                tests_by_title.setdefault(title_key, []).append(doc)
    upload_meta: dict[tuple[str, str], dict] = {}
    incomplete_upload_keys: set[tuple[str, str]] = set()
    if tests:
        # Answer-sheet documents can contain legacy inline base64 data. Fetch only
        # metadata here; pulling every PDF into the roster response made the whole
        # submissions screen slow (or time out) as uploads accumulated. A row without
        # fileId cannot be retrieved by the answer-sheet endpoint and is not proof of
        # an uploaded sheet; remember it so a stale client URL is not resurrected below.
        async for file_doc in db[ANSWER_SHEET_FILES].find(
            {"testId": {"$in": list(tests)}},
            {"_id": 0, "fileId": 1, "studentId": 1, "testId": 1,
             "createdAt": 1, "filename": 1, "mimeType": 1},
        ):
            key = (_clean_sid(file_doc.get("testId")), _clean_sid(file_doc.get("studentId")))
            if not str(file_doc.get("fileId") or "").strip():
                incomplete_upload_keys.add(key)
                continue
            previous = upload_meta.get(key)
            if not previous or str(file_doc.get("createdAt") or "") > str(previous.get("createdAt") or ""):
                upload_meta[key] = file_doc
    open_unlocks: set[tuple[str, str]] = set()
    submitted_unlocks: set[tuple[str, str]] = set()
    if tests:
        async for unlock in db[LATE_TEST_UPLOAD_UNLOCKS].find(
            {"status": {"$in": ["open", "submitted"]}, "testId": {"$in": list(tests)}},
            {"_id": 0, "testId": 1, "studentId": 1, "status": 1},
        ):
            identity = (_clean_sid(unlock.get("testId")), _clean_sid(unlock.get("studentId")))
            if unlock.get("status") == "submitted":
                submitted_unlocks.add(identity)
            elif unlock.get("status") == "open":
                open_unlocks.add(identity)

    accounts: dict[str, dict] = {}
    async for acc in db[STUDENT_ACCOUNTS].find(
        {}, {"_id": 0, "studentId": 1, "studentName": 1, "batch": 1, "group": 1,
             "phone": 1, "whatsapp": 1, "removedAt": 1, "accessEnabled": 1}
    ):
        sid = _clean_sid(acc.get("studentId"))
        if not sid:
            continue
        from_sheet = sheet.get(sid) or {}
        # The sheet wins outright - including when it says nothing, because an empty app
        # field is not evidence of a group and used to be read as "matches every test".
        acc["bucket"] = from_sheet.get("bucket") or _bucket(acc.get("group"))
        acc["groupText"] = from_sheet.get("groupText") or _group_text(acc.get("group"))
        acc["batch"] = from_sheet.get("batch") or acc.get("batch") or ""
        acc["scopeFrom"] = "sheet" if (from_sheet.get("bucket") or from_sheet.get("batch") or from_sheet.get("groupText")) else (
            "accounts" if acc["bucket"] else "")
        accounts[sid] = acc

    # Contact numbers: the account's own phone/whatsapp first, then the contact
    # information form (Student ID -> latest valid WhatsApp number). Read once for the
    # whole roster so a name in the submissions list carries the same number the
    # Students page shows, instead of the mentor having to jump between two screens
    # (owner, 14-Dec-2026).
    missing_phone = [
        sid for sid, acc in accounts.items()
        if not str(acc.get("phone") or "").strip() and not str(acc.get("whatsapp") or "").strip()
    ]
    try:
        from routers.student_auth import lookup_contact_phones

        # Contact numbers are an optional display enhancement. Do not let a slow
        # Google Sheets lookup hold the entire per-test roster response open.
        contact_phones = await asyncio.wait_for(lookup_contact_phones(missing_phone), timeout=3.0)
    except Exception:  # noqa: BLE001 - a contact lookup must never blank the roster
        contact_phones = {}
    for sid, acc in accounts.items():
        acc["phone"] = (
            str(acc.get("phone") or "").strip()
            or str(acc.get("whatsapp") or "").strip()
            or contact_phones.get(sid, "")
        )

    groups: dict[str, dict] = {}
    for e in entries:
        tid = _clean_sid(e.get("testId"))
        meta = tests.get(tid) if tid else None
        if not meta:
            meta = _match_test_metadata(e, tests_by_title)
            if meta:
                # Canonicalize the key so attempts with a legacy ID fold into the
                # published test and can recover its batch/group audience.
                tid = _clean_sid(meta.get("testId")) or tid
        key = tid or f"title::{str(e.get('title') or '').strip().lower()}"
        group = groups.setdefault(key, {"testId": tid, "meta": meta, "entries": []})
        if meta and not group.get("meta"):
            group["meta"] = meta
        group["entries"].append(e)
    for tid, doc in tests.items():
        if not doc.get("published"):
            continue  # an unpublished test cannot expect submissions
        g = groups.setdefault(tid, {"testId": tid, "meta": doc, "entries": []})
        g["meta"] = doc

    out: list[dict] = []
    for key, g in groups.items():
        meta = g["meta"] or {}
        by_sid: dict[str, dict] = {}
        for e in g["entries"]:
            sid = _clean_sid(e.get("studentId"))
            first = sid not in by_sid
            row = by_sid.setdefault(sid, {"entries": []})
            row["entries"].append(e)
            if first:
                acc = accounts.get(sid) or {}
                row["studentId"] = sid
                row["studentName"] = e.get("studentName") or acc.get("studentName") or sid
                row["batch"] = acc.get("batch") or e.get("batch") or ""
                row["groupText"] = acc.get("groupText") or ""
                row["bucket"] = acc.get("bucket") or ""
                row["scopeFrom"] = acc.get("scopeFrom") or ""
                row["phone"] = acc.get("phone") or ""
        audience_sids: list[str] = []
        unknown_scope: list[dict] = []
        no_access: list[str] = []
        known_audience = bool(meta)
        # ONE reader for the audience: the multi-select arrays when the authoring form wrote
        # them, the legacy single value otherwise. Reading only meta["group"] is what made a
        # test published to "Group 1 + Both" across every batch look like a 77-student test.
        audience = resolve_test_audience(meta)
        want_batches = audience["batches"] or ["All Batches"]   # [] = every batch
        # A test that names groups only owes those buckets; "All Groups" owes every student
        # in the batch, including one the sheet has not placed in a bucket yet.
        want_buckets = [] if audience["allGroups"] else audience["buckets"]
        want_bucket = want_buckets[0] if len(want_buckets) == 1 else ""
        group_unreadable = bool(audience["unreadable"]) and not want_buckets

        if known_audience:
            for sid, acc in accounts.items():
                if acc.get("removedAt"):
                    continue
                if not _batch_matches(want_batches, acc.get("batch")):
                    continue
                if want_buckets and not acc.get("bucket"):
                    # The test is for named groups and the sheet does not place this
                    # student in any: shown for the mentor to fix, never accused.
                    unknown_scope.append({
                        "studentId": sid,
                        "studentName": acc.get("studentName") or sid,
                        "batch": acc.get("batch") or "",
                        "groupText": acc.get("groupText") or "",
                        "phone": acc.get("phone") or "",
                    })
                    continue
                if want_buckets and acc["bucket"] not in want_buckets:
                    continue  # a different bucket: they were never in this test
                if acc.get("accessEnabled") is False:
                    no_access.append(sid)  # app locked for them: they cannot submit, don't count them as absent
                    continue
                audience_sids.append(sid)
        missing = [
            {
                "studentId": sid,
                "studentName": accounts[sid].get("studentName") or sid,
                "batch": accounts[sid].get("batch") or "",
                "groupText": accounts[sid].get("groupText") or "",
                "bucket": accounts[sid].get("bucket") or "",
                "scopeFrom": accounts[sid].get("scopeFrom") or "",
                "phone": accounts[sid].get("phone") or "",
            }
            for sid in sorted(audience_sids)
            if sid not in by_sid
        ]
        uploaded_only: list[dict] = []
        still_missing: list[dict] = []
        for row in missing:
            upload_key = (_clean_sid(g.get("testId")), row["studentId"])
            upload_record = upload_meta.get(upload_key)
            row["answerUploadedAt"] = upload_record.get("createdAt") if upload_record else None
            row["answerSheetUrl"] = (f"/api/student-tests/answer-sheet/{upload_record['fileId']}"
                                      if upload_record and upload_record.get("fileId") else "")
            row["answerSheetName"] = upload_record.get("filename") if upload_record else ""
            row["lateUploadOpen"] = upload_key in open_unlocks
            if upload_record:
                # A saved answer PDF is a submission even before the student
                # enters self-marks. Keep the row visible as marks-due, not in
                # the audience's missing/notify/reopen list. Incomplete metadata
                # stays missing so the mentor can reopen the upload instead.
                uploaded_only.append({
                    **row,
                    "attempts": 0,
                    "lastAt": upload_record.get("createdAt") or "",
                    "score": None,
                    "total": None,
                    "scorePct": None,
                    "selfMarks": False,
                    "kind": "paper-test",
                    "uploadOnly": True,
                    "lateSubmission": (_clean_sid(g.get("testId")), row["studentId"]) in submitted_unlocks,
                })
            else:
                still_missing.append(row)
        missing = still_missing
        upload_pending = [row for row in missing if not row.get("answerUploadedAt")]
        upload_unlocked = [row for row in upload_pending if row.get("lateUploadOpen")]

        submitted = list(uploaded_only)
        for sid, row in by_sid.items():
            attempts = sorted(row["entries"], key=lambda d: str(d.get("at") or ""), reverse=True)
            best = next((a for a in attempts if a.get("scorePct") is not None), attempts[0])
            upload_key = (_clean_sid(g.get("testId")), sid)
            upload_record = upload_meta.get(upload_key) or {}
            if upload_record.get("fileId"):
                answer_sheet_url = f"/api/student-tests/answer-sheet/{upload_record['fileId']}"
            elif upload_key in incomplete_upload_keys:
                # Do not turn a client-supplied legacy URL into a substitute for
                # an incomplete server upload record.
                answer_sheet_url = ""
            else:
                # Preserve links from genuinely legacy history rows that predate
                # answer_sheet_files; this does not grant submission authorization.
                answer_sheet_url = str(best.get("answerUrl") or "").strip()
            submitted.append({
                "studentId": sid,
                "studentName": row["studentName"],
                "batch": row["batch"],
                "groupText": row.get("groupText") or "",
                "bucket": row.get("bucket") or "",
                "scopeFrom": row.get("scopeFrom") or "",
                "phone": row.get("phone") or "",
                "attempts": len(attempts),
                "lastAt": best.get("at"),
                "answerUploadedAt": upload_record.get("createdAt"),
                "answerSheetUrl": answer_sheet_url,
                "answerSheetName": upload_record.get("filename") or "",
                "score": best.get("score"),
                "total": best.get("total"),
                "scorePct": best.get("scorePct"),
                "selfMarks": bool(best.get("selfMarks")),
                "kind": best.get("kind") or meta.get("kind") or "",
                "lateSubmission": (_clean_sid(g.get("testId")), sid) in submitted_unlocks,
            })
        submitted.sort(key=lambda r: (-(r.get("scorePct") if r.get("scorePct") is not None else -1), str(r["studentId"])))

        # A submission from somebody the sheet puts in another bucket/batch is real data
        # (they clearly got the test) but it is not part of THIS roster, and mixing the two
        # is what made the screen look wrong. So they are split out, kept visible, and
        # never counted in the audience.
        def _outside_this_audience(r: dict) -> bool:
            if not known_audience:
                return False
            if not _batch_matches(want_batches, r.get("batch")):
                return True
            return bool(want_buckets) and bool(r.get("bucket")) and r["bucket"] not in want_buckets

        outside = [r for r in submitted if _outside_this_audience(r)]
        submitted = [r for r in submitted if not _outside_this_audience(r)]
        late_submitted = [r for r in submitted if r.get("lateSubmission")]

        # Batch x group breakdown — the mentor's second question after "who is missing":
        # "which batch, which group". Only the cohorts this test actually went to appear, so
        # a "Group 1 + Both" test shows Group 1 and Both rows and never a phantom Group 2.
        breakdown: list[dict] = []
        if known_audience:
            cohorts: dict[tuple[str, str], dict] = {}
            order_batches = list(dict.fromkeys(
                [r.get("batch") or "" for r in submitted] + [r.get("batch") or "" for r in missing]
            ))
            bucket_order = list(GROUP_BUCKETS)
            for batch in order_batches:
                for bucket in bucket_order:
                    if want_buckets and bucket not in want_buckets:
                        continue
                    key_ = (batch, bucket)
                    rows = [r for r in submitted if (r.get("batch") or "") == batch and r.get("bucket") == bucket]
                    owed = [r for r in missing if (r.get("batch") or "") == batch and r.get("bucket") == bucket]
                    total = len(rows) + len(owed)
                    if not total:
                        continue
                    cohorts[key_] = {
                        "batch": batch,
                        "bucket": bucket,
                        "submittedCount": len(rows),
                        "pendingCount": len(owed),
                        "audienceSize": total,
                        "submitted": rows,
                        "notSubmitted": owed,
                    }
            # Batches without any bucket (the sheet left every row blank) still deserve a row.
            for batch in order_batches:
                if any(item["batch"] == batch for item in cohorts.values()):
                    continue
                rows = [r for r in submitted if (r.get("batch") or "") == batch and not r.get("bucket")]
                owed = [r for r in missing if (r.get("batch") or "") == batch and not r.get("bucket")]
                if not rows and not owed:
                    continue
                cohorts[(batch, "")] = {
                    "batch": batch,
                    "bucket": "",
                    "submittedCount": len(rows),
                    "pendingCount": len(owed),
                    "audienceSize": len(rows) + len(owed),
                    "submitted": rows,
                    "notSubmitted": owed,
                }
            breakdown = sorted(cohorts.values(), key=lambda item: (
                item["batch"].casefold(),
                bucket_order.index(item["bucket"]) if item["bucket"] in bucket_order else len(bucket_order),
            ))

        # Which of the sheet's group values appear in this test, spelled as the sheet
        # spells them. No union, no expansion: a Both test says "Both", not
        # "Group 1 + Group 2", which is what made it look like other students were in it.
        group_labels = sorted({r.get("groupText") or r.get("bucket") for r in (submitted + missing)
                               if (r.get("groupText") or r.get("bucket"))})
        batch_labels = sorted({item["batch"] for item in breakdown if item["batch"]})
        out.append({
            "key": key,
            "testId": g["testId"] or "",
            "title": meta.get("title") or (g["entries"][0].get("title") if g["entries"] else "Untitled test"),
            "kind": meta.get("kind") or (g["entries"][0].get("kind") if g["entries"] else ""),
            "subject": meta.get("subject") or (g["entries"][0].get("subject") if g["entries"] else ""),
            "testDate": meta.get("test_date") or "",
            "batch": meta.get("batch") or "",
            "audienceGroup": meta.get("group") or "",
            "audienceBatches": audience["batches"],
            "audienceBuckets": want_buckets,
            "audienceLabel": audience["groupText"] or ("All Groups" if known_audience else ""),
            "audienceBatchLabel": "All Batches" if audience["allBatches"] else ", ".join(audience["batches"]),
            "audienceUnreadable": audience["unreadable"],
            "audienceBucket": want_bucket,
            "audienceGroupUnreadable": group_unreadable,
            "groupLabels": group_labels,
            "batchLabels": batch_labels,
            "breakdown": breakdown,
            "published": bool(meta.get("published")),
            # Window state drives the two-bucket view: a test whose window has closed is
            # done and belongs in a collapsed "Finished" section, so the open tests a
            # mentor acts on are not buried under months of history. An empty window_end
            # means "always open" (existing rule), never "finished".
            "windowStart": meta.get("window_start") or "",
            "windowEnd": meta.get("window_end") or "",
            "isFinished": _window_finished(meta),
            "knownAudience": known_audience,
            "totalStudents": len(submitted),
            "outsideAudience": outside,
            "outsideAudienceCount": len(outside),
            "audienceSize": len(audience_sids) if known_audience else 0,
            "submitted": submitted,
            "lateSubmitted": late_submitted,
            "notSubmitted": missing,
            "uploadPending": upload_pending if (meta.get("kind") or "") == "paper-test" else [],
            "lateUploadOpen": upload_unlocked if (meta.get("kind") or "") == "paper-test" else [],
            "unknownScope": unknown_scope,
            "noAccess": no_access,
            "entryCount": len(g["entries"]),
        })
    # Newest test first: that is the one a mentor opens the screen to look at.
    out.sort(key=lambda d: (d.get("testDate") or "", d["title"]), reverse=True)
    return out


def _scope_summary() -> dict:
    """Tell the UI where the batch/group data came from; a silent fallback to app
    records would look identical to a correct sheet-backed answer."""
    ok = bool(_scope_cache.get("ok") and _scope_cache.get("rows"))
    return {
        "groupOptions": list(GROUP_BUCKETS),
        "scopeSource": "sheet" if ok else "accounts",
        "scopeNote": ("batch + group read from the Students sheet" if ok else
                      "Students sheet unreadable - using the app's own records, so group targeting may be wider than reality"),
    }
