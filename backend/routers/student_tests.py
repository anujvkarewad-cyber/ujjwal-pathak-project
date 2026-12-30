"""Student-facing side of mentor tests — the missing delivery channel.

The dashboard can now create and publish a test (``mentor_tests``), but nothing
carries it to a student and nothing carries the attempt back:

* student app  →  had ``web-tests.js`` as an empty engine (``UMP_WEB_TESTS = []``)
  because there was no endpoint to ask for papers or to submit them.
* mentor dashboard → Tests page reads ``analytics_test_history``, which the
  student app never wrote to (no ``/api/test-history/sync`` call anywhere).

This router closes both halves with three student-authenticated calls
(studentId + password, same pattern as ``/api/student-attempts/*`` — so the
frozen APK, which loads this web app, needs no rebuild):

* ``POST /api/student-tests/list``     → published tests for this student
* ``POST /api/student-tests/paper``    → the question paper (deterministic per
  test + student, sampled from the published content bank)
* ``POST /api/student-tests/submit``   → server-side grading; the attempt is
  written to BOTH ``analytics_test_history`` (what the mentor Tests page reads)
  and ``student_mcq_attempts`` with kind ``mentor-test`` (what MCQ Scores reads)

Everything is additive: if the student app never calls these, nothing changes.
"""
from __future__ import annotations


import base64
import hashlib
import random
import re
import time
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import parse_qs, urlparse, quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, model_validator

from auth import require_mentor
from file_chunks import get_file as get_stored_file, put_file as put_stored_file
from db import (
    ANALYTICS_TEST_HISTORY,
    ANSWER_SHEET_FILES,
    LATE_TEST_UPLOAD_UNLOCKS,
    CONTENT_QUESTIONS,
    MENTOR_TESTS,
    STUDENT_ACCOUNTS,
    STUDENT_MCQ_ATTEMPTS,
    get_db,
)
from routers import access_events as access_lib
from routers.student_attempts import _validate_existing_student_login

router = APIRouter(prefix="/api/student-tests", tags=["student-tests"])

APPROVED_SET = ("approved", "release_candidate", "published")
MAX_QUESTIONS = 100
LETTERS = "ABCDEFGH"


class StudentLogin(BaseModel):
    model_config = ConfigDict(extra="forbid")
    studentId: str = Field(min_length=3, max_length=32)
    password: str = Field(min_length=1, max_length=128)


class PaperRequest(StudentLogin):
    testId: str = Field(min_length=2, max_length=96)


class TestSessionRequest(PaperRequest):
    """Start/end a per-student timer for a published test."""


class SubmitRequest(PaperRequest):
    answers: dict[str, str] = Field(default_factory=dict)
    durationSeconds: int = Field(default=0, ge=0, le=24 * 3600)
    # paper-test ke liye: student apne marks khud bharta hai (answer sheet +
    # marking scheme dekh kar) — wahi TestHistoryItem.selfMarks ban jaata hai.
    selfMarks: Optional[float] = Field(default=None, ge=0, le=1000)
    remarks: Optional[str] = Field(default=None, max_length=500)
    answerUrl: Optional[str] = Field(default=None, max_length=1000)


# --------------------------------------------------------------------------- #
# pure helpers
# --------------------------------------------------------------------------- #
def option_index(value) -> Optional[int]:
    """'B' | 2 | '2' → 2 ; unknown → None."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    text = str(value).strip().upper()
    if len(text) == 1 and text in LETTERS:
        return LETTERS.index(text)
    if text.isdigit():
        return int(text)
    return None


def option_id(index: int) -> str:
    return LETTERS[index] if 0 <= index < len(LETTERS) else str(index)


def pick_questions(rows: list[dict], want: int, seed: str) -> list[dict]:
    """Deterministic sample: same test + same student → same paper on reload.

    ``rows`` must already be candidate questions; sorting by id first keeps the
    result stable regardless of Mongo's natural order.
    """
    ordered = sorted(rows, key=lambda r: str(r.get("id") or ""))
    if want <= 0 or want >= len(ordered):
        return ordered
    return random.Random(seed).sample(ordered, want)


def public_question(row: dict, marks: float) -> dict:
    options = []
    for i, opt in enumerate(row.get("options") or []):
        if isinstance(opt, dict):
            options.append({"id": str(opt.get("id") or option_id(i)), "text": str(opt.get("text") or "")})
        else:
            options.append({"id": option_id(i), "text": str(opt)})
    return {
        "id": str(row.get("id") or ""),
        "prompt": row.get("prompt") or "",
        "options": options,
        "marks": marks,
        "subject": row.get("subject") or "",
        "chapter": row.get("chapter") or row.get("chapterTitle") or "",
        "difficulty": row.get("difficulty") or "",
    }


def correct_index(row: dict) -> Optional[int]:
    """Works for both bank shapes: ``correctOptionId`` ('B') and ``answer`` (1)."""
    if row.get("correctOptionId") not in (None, ""):
        return option_index(row.get("correctOptionId"))
    return option_index(row.get("answer"))


def grade(rows: list[dict], answers: dict, total_marks: Optional[int]) -> dict:
    """Server-side marking. Returns score/total/pct + per-question review."""
    n = len(rows)
    review = []
    correct_count = 0
    for row in rows:
        qid = str(row.get("id") or "")
        answer = correct_index(row)
        selected = option_index(answers.get(qid))
        is_correct = answer is not None and selected == answer
        if is_correct:
            correct_count += 1
        options = []
        for i, opt in enumerate(row.get("options") or []):
            options.append(str(opt.get("text")) if isinstance(opt, dict) else str(opt))
        review.append({
            "id": qid,
            "prompt": row.get("prompt") or "",
            "options": options,
            "answer": answer,
            "selected": selected,
            "correct": is_correct,
            "explanation": row.get("explanation") or "",
            "subject": row.get("subject") or "",
            "chapter": row.get("chapter") or row.get("chapterTitle") or "",
            "difficulty": row.get("difficulty") or "",
        })
    if total_marks and n:
        score = round(correct_count * float(total_marks) / n, 2)
        total = float(total_marks)
    else:
        score, total = correct_count, n
    pct = int(round((score / total) * 100)) if total else None
    return {"score": score, "total": total, "scorePct": pct, "correctCount": correct_count, "review": review}


def paper_submission(test: dict, self_marks: Optional[float], remarks: Optional[str], answerUrl: Optional[str]) -> dict:
    total = float(test.get("total_marks") or 0)
    if self_marks is None:
        return {"error": "Marks obtained bharo (answer sheet check karne ke baad)"}
    if total > 0 and float(self_marks) > total:
        return {"error": f"Marks {total:g} se zyada nahi ho sakte"}
    score = float(self_marks)
    pct = int(round((score / total) * 100)) if total > 0 else None
    return {
        "score": score,
        "total": total,
        "scorePct": pct,
        "selfMarks": True,
        "remarks": (remarks or "").strip()[:500],
        "answerUrl": answerUrl or "",
    }


def window_state(test: dict, now_ms: int) -> str:
    """Return open/upcoming/closed using the test window's actual timezone.

    Mentor forms submit local ``datetime-local`` values without an offset. Those
    legacy values represent India Standard Time; explicit ISO offsets are honored.
    """
    now = datetime.fromtimestamp(now_ms / 1000, tz=timezone.utc)
    start = access_lib.as_utc(test.get("window_start"))
    end = access_lib.as_utc(test.get("window_end"), end_of_day=True)
    if start and now < start:
        return "upcoming"
    if end and now > end:
        return "closed"
    return "open"


_DRIVE_FILE_PATTERNS = (
    re.compile(r"https?://drive\.google\.com/file/d/([^/?#]+)"),
    re.compile(r"https?://drive\.google\.com/open\?id=([^&#]+)"),
    re.compile(r"https?://drive\.google\.com/uc\?(?:[^#]*&)?id=([^&#]+)"),
)


def direct_download_url(url) -> str:
    """Drive *share* links hand raw fetchers an HTML viewer page, which the
    in-app PDF viewer rejects with 'Invalid PDF structure' (web browsers never
    noticed because they render Drive's own viewer). Rewrite share links to
    the direct-download endpoint that serves the actual bytes."""
    if not url:
        return url or ""
    text = str(url)
    for pat in _DRIVE_FILE_PATTERNS:
        m = pat.search(text)
        if m:
            resource_key = parse_qs(urlparse(text).query).get("resourcekey", [""])[0]
            suffix = "&resourcekey=" + quote(resource_key, safe="") if resource_key else ""
            return f"https://drive.google.com/uc?export=download&id={m.group(1)}{suffix}"
    return text


def matches_target(test: dict, account: dict) -> bool:
    """A blank/all target means everyone; explicit groups match exactly."""
    from routers.mentor_workspace import group_key

    batches = test.get("batches")
    groups = test.get("groups")
    if test.get("exclusiveGroup") and not isinstance(groups, list):
        legacy_batch = str(test.get("batch") or "").strip().lower()
        legacy_group = group_key(test.get("group"))
        return (
            legacy_batch == str(account.get("batch") or "").strip().lower()
            and legacy_group != "unknown"
            and legacy_group == group_key(account.get("group"))
        )
    if not isinstance(batches, list):
        batches = [test.get("batch")] if test.get("batch") else []
    if not isinstance(groups, list):
        groups = [test.get("group")] if test.get("group") else []

    want_batches = {str(value).strip().lower() for value in batches if value}
    all_group_tokens = {"all", "all groups"}
    raw_groups = {str(value).strip().lower() for value in groups if value}
    want_groups = {
        group_key(value)
        for value in groups
        if value and str(value).strip().lower() not in all_group_tokens
    }
    all_batches = not want_batches or bool(want_batches & {"all", "all batches", "both"})
    all_groups = not raw_groups or bool(raw_groups & all_group_tokens)

    have_batch = str(account.get("batch") or "").strip().lower()
    have_group = group_key(account.get("group"))
    return (all_batches or have_batch in want_batches) and (all_groups or have_group in want_groups)


# --------------------------------------------------------------------------- #
# db helpers
# --------------------------------------------------------------------------- #
def _now_ms() -> int:
    return int(time.time() * 1000)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


async def _account(db, student_id: str) -> dict:
    doc = await db[STUDENT_ACCOUNTS].find_one({"studentId": student_id}) or {}
    if not doc:
        doc = await db["dashboard_students"].find_one({"studentId": student_id}) or {}
    # The Students sheet is the authority for batch + group (Mongo's group cell is blank on
    # many imported accounts). The mentor roster already reads it; a student asking for their
    # own test list must be judged by the same values, or a Group 1 student with a blank Mongo
    # cell would be told a Group 1 test is "not for your batch/group".
    if doc and not str(doc.get("group") or "").strip():
        try:
            from routers.test_history import _sheet_scopes

            scope = (await _sheet_scopes()).get(str(doc.get("studentId") or "").strip().upper()) or {}
            if scope.get("groupText"):
                doc = {**doc, "group": scope["groupText"]}
            if scope.get("batch") and not str(doc.get("batch") or "").strip():
                doc = {**doc, "batch": scope["batch"]}
        except Exception:  # noqa: BLE001 - the sheet is an enhancement, never a hard dep
            pass
    return doc


async def _late_upload_unlock(
    db, student_id: str, test_id: str, *, include_submitted: bool = False
) -> dict | None:
    statuses = ["open", "submitted"] if include_submitted else ["open"]
    return await db[LATE_TEST_UPLOAD_UNLOCKS].find_one({
        "studentId": student_id, "testId": test_id, "status": {"$in": statuses},
    })


async def _latest_answer_upload(db, student_id: str, test_id: str) -> dict | None:
    """Return the newest sheet with a server-retrievable file identifier.

    Some interrupted/legacy writes can leave metadata without ``fileId``.  That
    row is not an uploaded answer sheet: it has no URL the retrieval endpoint can
    serve, and must not make an otherwise closed-window submission look valid.
    Keep looking so an older valid sheet is not hidden by a broken newer row.
    """
    cursor = db[ANSWER_SHEET_FILES].find(
        {"studentId": student_id, "testId": test_id}
    ).sort([("createdAt", -1)])
    async for upload in cursor:
        if str(upload.get("fileId") or "").strip():
            return upload
    return None


def _answer_uploaded_during_open_window(upload: dict | None, view: dict) -> bool:
    """Whether the server recorded an answer-sheet upload while the window was open.

    New uploads persist ``uploadWindowState`` because the window may close before
    the student enters marks. Older rows predate that field, so their server-side
    ``createdAt`` timestamp is checked against the same effective window. A URL or
    timestamp supplied by a browser is never used as proof of an on-time upload.
    """
    if not upload or not str(upload.get("fileId") or "").strip():
        # A metadata row without a retrievable server file is not proof of an
        # answer-sheet submission. In particular, never let a browser-supplied
        # Drive URL fill that gap.
        return False
    recorded_state = upload.get("uploadWindowState")
    if recorded_state in {"open", "upcoming", "closed"}:
        return recorded_state == "open"

    created_at = upload.get("createdAt")
    try:
        if isinstance(created_at, datetime):
            stamp = created_at if created_at.tzinfo else created_at.replace(tzinfo=timezone.utc)
        elif isinstance(created_at, (int, float)) and not isinstance(created_at, bool):
            # Accept epoch milliseconds and the epoch seconds used by some old rows.
            epoch_ms = float(created_at)
            if epoch_ms < 10_000_000_000:
                epoch_ms *= 1000
            stamp = datetime.fromtimestamp(epoch_ms / 1000, tz=timezone.utc)
        else:
            text = str(created_at or "").strip()
            if not text:
                return False
            if text.lstrip("-").isdigit():
                epoch_ms = float(text)
                if epoch_ms < 10_000_000_000:
                    epoch_ms *= 1000
                stamp = datetime.fromtimestamp(epoch_ms / 1000, tz=timezone.utc)
            else:
                stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
                if stamp.tzinfo is None:
                    # Upload records written by this backend are UTC. Do not apply
                    # the mentor window's IST default to a naive upload timestamp.
                    stamp = stamp.replace(tzinfo=timezone.utc)
        return window_state(view, int(stamp.timestamp() * 1000)) == "open"
    except (TypeError, ValueError, OverflowError, OSError):
        # Bad legacy metadata must never become proof of an on-time submission.
        return False


async def _candidates(db, test: dict) -> list[dict]:
    """Published questions for the test's subject/chapters."""
    query: dict = {"status": {"$in": list(APPROVED_SET)}}
    subject = (test.get("subject") or "").strip()
    if subject and subject.lower() != "full syllabus":
        query["subject"] = subject
    query["id"] = {"$exists": True}
    rows: list[dict] = []
    async for q in db[CONTENT_QUESTIONS].find(query).limit(5000):
        rows.append(q)
    chapters = [c.strip().lower() for c in (test.get("chapters") or []) if str(c).strip()]
    if chapters:
        narrowed = [
            q for q in rows
            if str(q.get("chapter") or "").strip().lower() in chapters
            or str(q.get("chapterTitle") or "").strip().lower() in chapters
            or any(c in str(q.get("chapter") or "").strip().lower() for c in chapters)
        ]
        if narrowed:
            rows = narrowed
    return rows


# --------------------------------------------------------------------------- #
# endpoints
# --------------------------------------------------------------------------- #
@router.post("/list")
async def list_tests(body: StudentLogin):
    """Published tests for this student, newest first, with attempt status."""
    sid = body.studentId.strip().upper()
    
    await _validate_existing_student_login(sid, body.password)
    db = get_db()
    account = await _account(db, sid)
    now = _now_ms()

    done: dict[str, dict] = {}
    async for row in db[ANALYTICS_TEST_HISTORY].find({"studentId": sid}):
        tid = str(row.get("testId") or "")
        if tid and int(row.get("at_ms") or 0) >= int(done.get(tid, {}).get("at_ms") or 0):
            done[tid] = row

    # One read of this student's lockout timeline, then a per-test credit: a window
    # that closed while their access was OFF must not stay closed after the mentor
    # unlocks them (owner decision 15-Oct-2026: "access on karte hi unhe dikhna chahiye").
    lockouts = await access_lib.off_intervals(db, sid, account)
    items = []
    async for test in db[MENTOR_TESTS].find({"published": True}).sort("createdAt", -1).limit(200):
        if not matches_target(test, account):
            continue
        tid = test.get("testId")
        previous = done.get(tid)
        session = await db["student_test_sessions"].find_one({"studentId": sid, "testId": tid})
        upload = await _latest_answer_upload(db, sid, str(tid or ""))
        unlock = await _late_upload_unlock(db, sid, str(tid or ""), include_submitted=True)
        extra = access_lib.credit_for(lockouts, test)
        view = access_lib.shifted_view(test, extra)
        state = window_state(view, now)
        is_paper_test = (test.get("kind") or "mcq-test") == "paper-test"
        late_upload_allowed = bool(is_paper_test and unlock and unlock.get("status") == "open" and not upload)
        late_submission_allowed = bool(
            is_paper_test
            and state == "closed"
            and unlock
            and unlock.get("status") in {"open", "submitted"}
            and upload
            and upload.get("fileId")
        )
        on_time_submission_allowed = bool(
            is_paper_test
            and state == "closed"
            and _answer_uploaded_during_open_window(upload, view)
        )
        answer_upload_allowed = bool(
            is_paper_test and not upload and (state == "open" or late_upload_allowed)
        )
        marks_submission_allowed = bool(
            is_paper_test
            and upload
            and (state == "open" or on_time_submission_allowed or late_submission_allowed)
        )
        upload_url = (
            f"/api/student-tests/answer-sheet/{upload['fileId']}"
            if upload and upload.get("fileId") else ""
        )
        items.append({
            "testId": tid,
            "title": test.get("title"),
            "kind": test.get("kind") or "mcq-test",
            "subject": test.get("subject") or "",
            "group": test.get("group") or "",
            "groups": test.get("groups") or [test.get("group") or "All Groups"],
            "batch": test.get("batch") or "",
            "batches": test.get("batches") or [test.get("batch") or "All Batches"],
            "test_date": test.get("test_date") or "",
            "window_start": view.get("window_start") or "",
            "window_end": view.get("window_end") or "",
            "makeup": bool(extra),
            "makeupMinutes": int(extra),
            "durationMinutes": test.get("duration_minutes") or 0,
            "maxMarks": test.get("total_marks") or 0,
            "questionCount": test.get("question_count") or 0,
            "instructions": test.get("instructions") or "",
            "hasAnswerSheet": bool(test.get("answer_sheet_url") or test.get("answer_sheet_text")),
            "hasMarkingScheme": bool(test.get("marking_scheme")),
            "hasPaper": bool(test.get("paper_url")),
            "status": "open" if (late_upload_allowed or late_submission_allowed or on_time_submission_allowed) else state,
            "lateUploadAllowed": late_upload_allowed,
            "lateSubmissionAllowed": late_submission_allowed,
            "answerUploadAllowed": answer_upload_allowed,
            "marksSubmissionAllowed": marks_submission_allowed,
            "answerUploadedAt": upload.get("createdAt") if upload else None,
            "uploadedAnswerFilename": upload.get("filename") if upload else "",
            "answerSheetUploaded": bool(upload),
            "uploadedAnswerUrl": upload_url,
            "attempted": bool(previous or upload),
            "submissionStatus": (
                "marked" if previous and previous.get("score") is not None
                else "answer-uploaded" if upload else "not-started"
            ),
            "startedAt": session.get("startedAt") if session else None,
            "endedAt": session.get("endedAt") if session else None,
            "elapsedSeconds": (
                max(0, (int(session.get("endedAt") or now) - int(session.get("startedAt") or now)) // 1000)
                if session
                else 0
            ),
            "lastScore": previous.get("score") if previous else None,
            "lastTotal": previous.get("total") if previous else None,
            "lastAt": previous.get("at") if previous else None,
            # A closed test stays in the list so the student can still open its paper.
            # Give the client the direct link up front, so a closed card can offer
            # "Question paper" without a second round trip that used to 409.
            "paperUrl": direct_download_url(test.get("paper_url") or ""),
            "answerSheetUrl": direct_download_url(test.get("answer_sheet_url") or ""),
        })
    return {"ok": True, "studentId": sid, "tests": items, "batch": account.get("batch") or ""}


@router.post("/start")
async def start_test(body: TestSessionRequest):
    """Start (or resume) this student's timer; repeated requests never reset it."""
    sid = body.studentId.strip().upper()
    await _validate_existing_student_login(sid, body.password)
    db = get_db()
    test = await db[MENTOR_TESTS].find_one({"testId": body.testId, "published": True})
    if not test:
        raise HTTPException(status_code=404, detail="Test not found or not published")
    account = await _account(db, sid)
    if not matches_target(test, account):
        raise HTTPException(status_code=403, detail="This test is not assigned to your batch/group")
    window = access_lib.shifted_view(test, await access_lib.makeup_minutes(db, sid, test, account))
    if window_state(window, _now_ms()) != "open":
        raise HTTPException(status_code=409, detail="Test is not currently open")
    now = _now_ms()
    sessions = db["student_test_sessions"]
    key = {"studentId": sid, "testId": body.testId}
    session = await sessions.find_one(key)
    if not session:
        await sessions.update_one(key, {"$setOnInsert": {
            **key, "startedAt": now, "endedAt": None, "durationMinutes": int(test.get("duration_minutes") or 0)
        }}, upsert=True)
        session = await sessions.find_one(key)
    if session.get("endedAt"):
        raise HTTPException(status_code=409, detail="This test has already been ended")
    return {
        "ok": True, "testId": body.testId, "startedAt": session.get("startedAt"),
        "durationMinutes": session.get("durationMinutes", 0),
        "elapsedSeconds": max(0, (now - int(session.get("startedAt") or now)) // 1000),
    }


@router.post("/end")
async def end_test(body: TestSessionRequest):
    """Stop and persist the timer. Calling End Test repeatedly is safe."""
    sid = body.studentId.strip().upper()
    await _validate_existing_student_login(sid, body.password)
    db = get_db()
    key = {"studentId": sid, "testId": body.testId}
    session = await db["student_test_sessions"].find_one(key)
    if not session:
        raise HTTPException(status_code=409, detail="Start the test before ending it")
    now = _now_ms()
    ended = int(session.get("endedAt") or now)
    if not session.get("endedAt"):
        await db["student_test_sessions"].update_one(key, {"$set": {"endedAt": now}})
    started = int(session.get("startedAt") or ended)
    return {"ok": True, "testId": body.testId, "startedAt": started, "endedAt": ended,
            "elapsedSeconds": max(0, (ended - started) // 1000)}


@router.post("/paper")
async def paper(body: PaperRequest):
    """The question paper for one test — answers stay on the server."""
    sid = body.studentId.strip().upper()
    
    await _validate_existing_student_login(sid, body.password)
    db = get_db()
    test = await db[MENTOR_TESTS].find_one({"testId": body.testId, "published": True})
    if not test:
        raise HTTPException(status_code=404, detail="Test nahi mila ya abhi publish nahi hua")

    account = await _account(db, sid)
    if not matches_target(test, account):
        raise HTTPException(status_code=403, detail="Ye test aapke batch/group ke liye nahi hai")

    is_paper_test = (test.get("kind") or "mcq-test") == "paper-test"
    view = access_lib.shifted_view(test, await access_lib.makeup_minutes(db, sid, test, account))
    state = window_state(view, _now_ms())
    answer_upload = await _latest_answer_upload(db, sid, body.testId)
    prior_paper_submission = await db[ANALYTICS_TEST_HISTORY].find_one({
        "studentId": sid, "testId": body.testId, "kind": "paper-test",
    })
    late_unlock = await _late_upload_unlock(db, sid, body.testId, include_submitted=True)
    late_upload_allowed = bool(
        is_paper_test and state == "closed" and late_unlock and late_unlock.get("status") == "open" and not answer_upload
    )
    late_submission_allowed = bool(
        is_paper_test
        and state == "closed"
        and late_unlock
        and late_unlock.get("status") in {"open", "submitted"}
        and answer_upload
        and answer_upload.get("fileId")
    )
    on_time_submission_allowed = bool(
        is_paper_test
        and state == "closed"
        and _answer_uploaded_during_open_window(answer_upload, view)
    )
    late_access_allowed = late_upload_allowed or late_submission_allowed
    marks_access_allowed = late_access_allowed or on_time_submission_allowed
    marks_submission_allowed = bool(
        answer_upload and (state == "open" or on_time_submission_allowed or late_submission_allowed)
    )
    # A closed window stops SUBMISSIONS, not the paper itself. The student is still owed
    # the question paper to read/practise after the deadline (owner, 14-Dec-2026) - the
    # closed test stays in the list on purpose, and hiding its paper left that entry
    # opening a 409 wall. `readOnly` tells the client this is a closed-window read so it
    # can render the paper without an attempt form; /submit still refuses unless an
    # on-time upload or an explicit mentor reopen permits the paper marks step.

    if is_paper_test:
        if not str(test.get("paper_url") or "").strip():
            raise HTTPException(
                status_code=409,
                detail="No question paper is attached to this test yet. Ask your mentor to upload the paper.",
            )
        # Paper test: app me solve karne ke liye questions nahi hote — student
        # khud paper karta hai, phir answer sheet + marking scheme se check karke
        # apne marks bharta hai.
        # NOTE: payload is mirrored under BOTH `test` and `meta` keys. `test` is
        # what the web app and v45+ native read; `meta` exists so the shipped
        # v1.15.0/44 APK (which parsed `data.meta`) also receives paperUrl
        # without needing an app update. Additive only - safe for all clients.
        paper_meta = {
            "testId": test.get("testId"),
            "title": test.get("title"),
            "kind": "paper-test",
            "subject": test.get("subject") or "",
            "durationMinutes": test.get("duration_minutes") or 0,
            "maxMarks": test.get("total_marks") or 0,
            "questionCount": test.get("question_count") or 0,
            "instructions": test.get("instructions") or "",
            "paperUrl": direct_download_url(test.get("paper_url") or ""),
            "answerSheetUrl": direct_download_url(test.get("answer_sheet_url") or ""),
            "answerSheetText": test.get("answer_sheet_text") or "",
            "markingScheme": test.get("marking_scheme") or "",
            "markingSchemeUrl": direct_download_url(test.get("marking_scheme_url") or ""),
            "status": "open" if marks_access_allowed else state,
            "lateUploadAllowed": late_upload_allowed,
            "lateSubmissionAllowed": late_submission_allowed,
            "answerUploadAllowed": not answer_upload and (state == "open" or late_upload_allowed),
            "marksSubmissionAllowed": marks_submission_allowed,
            "answerUploadedAt": answer_upload.get("createdAt") if answer_upload else None,
            "uploadedAnswerFilename": answer_upload.get("filename") if answer_upload else "",
            "answerSheetUploaded": bool(answer_upload),
            "selfMarksSubmitted": bool(prior_paper_submission and prior_paper_submission.get("selfMarks")),
            "selfMarks": prior_paper_submission.get("score") if prior_paper_submission else None,
            "selfRemarks": prior_paper_submission.get("remarks") if prior_paper_submission else "",
            "uploadedAnswerUrl": (
                f"/api/student-tests/answer-sheet/{answer_upload['fileId']}"
                if answer_upload and answer_upload.get("fileId") else ""
            ),
            # A one-time reopened upload keeps its paper/marks flow available
            # after upload so the student can still enter self-evaluation marks.
            "readOnly": state == "closed" and not marks_access_allowed,
        }
        return {
            "ok": True,
            "selfEvaluate": True,
            "test": paper_meta,
            "meta": paper_meta,
            "questions": [],
        }

    rows = await _candidates(db, test)
    if not rows:
        raise HTTPException(status_code=409, detail="Is test ke liye abhi published questions nahi hain")

    want = int(test.get("question_count") or 0) or min(10, len(rows))
    want = max(1, min(want, MAX_QUESTIONS, len(rows)))
    chosen = pick_questions(rows, want, f"{body.testId}:{sid}")
    marks_each = (float(test.get("total_marks")) / len(chosen)) if test.get("total_marks") else 1.0

    return {
        "ok": True,
        "test": {
            "testId": test.get("testId"),
            "title": test.get("title"),
            "kind": test.get("kind") or "mcq-test",
            "subject": test.get("subject") or "",
            "durationMinutes": test.get("duration_minutes") or 0,
            "maxMarks": test.get("total_marks") or len(chosen),
            "instructions": test.get("instructions") or "",
            "status": state,
            "readOnly": state == "closed",
        },
        "questions": [public_question(row, round(marks_each, 2)) for row in chosen],
    }


@router.post("/submit")
async def submit(body: SubmitRequest):
    """Grade on the server, then write the attempt for mentor + student views."""
    sid = body.studentId.strip().upper()
    
    await _validate_existing_student_login(sid, body.password)
    db = get_db()
    test = await db[MENTOR_TESTS].find_one({"testId": body.testId, "published": True})
    if not test:
        raise HTTPException(status_code=404, detail="Test nahi mila ya abhi publish nahi hua")

    kind = test.get("kind") or "mcq-test"
    now_ms = _now_ms()
    account = await _account(db, sid)
    attempt_id = f"mentor-test:{body.testId}:{sid}"
    # Enforce the student's effective deadline server-side; the browser's test
    # window display is not an authorization boundary. Makeup time is included in
    # student_view above, and only a submission within that shifted window passes.
    makeup_minutes = await access_lib.makeup_minutes(db, sid, test, account)
    student_view = access_lib.shifted_view(test, makeup_minutes)
    state = window_state(student_view, now_ms)
    late_paper_submission_allowed = False
    on_time_paper_submission_allowed = False
    if kind == "paper-test" and state == "closed":
        late_unlock = await _late_upload_unlock(db, sid, body.testId, include_submitted=True)
        uploaded_sheet = await _latest_answer_upload(db, sid, body.testId)
        on_time_paper_submission_allowed = bool(
            _answer_uploaded_during_open_window(uploaded_sheet, student_view)
        )
        late_paper_submission_allowed = bool(
            late_unlock
            and late_unlock.get("status") in {"open", "submitted"}
            and uploaded_sheet
            and uploaded_sheet.get("fileId")
        )
    if state != "open" and not (on_time_paper_submission_allowed or late_paper_submission_allowed):
        detail = "Is test ki window abhi shuru nahi hui" if state == "upcoming" else "Is test ki window band ho gayi; ab submission nahi ho sakta"
        raise HTTPException(status_code=409, detail=detail)
    makeup_attempt = (bool(makeup_minutes) and window_state(test, now_ms) == "closed") or late_paper_submission_allowed
    timer_session = await db["student_test_sessions"].find_one({"studentId": sid, "testId": body.testId})
    elapsed_seconds = 0
    if timer_session and timer_session.get("startedAt"):
        timer_end = int(timer_session.get("endedAt") or now_ms)
        elapsed_seconds = max(0, (timer_end - int(timer_session["startedAt"])) // 1000)

    if kind == "paper-test":
        # Self-evaluation: student ke bataye marks hi final maane jaate hain.
        uploaded_sheet = await _latest_answer_upload(db, sid, body.testId)
        uploaded_url = (
            f"/api/student-tests/answer-sheet/{uploaded_sheet['fileId']}"
            if uploaded_sheet and uploaded_sheet.get("fileId") else ""
        )
        # The server-recorded file is authoritative. The legacy open-window
        # fallback is only for a submission with no stored sheet; a client URL
        # can never replace the saved sheet or prove a closed-window submission.
        result = paper_submission(test, body.selfMarks, body.remarks, uploaded_url or body.answerUrl)
        if result.get("error"):
            raise HTTPException(status_code=422, detail=result["error"])
        history = {
            "id": attempt_id,
            "testId": body.testId,
            "studentId": sid,
            "studentName": account.get("studentName") or sid,
            "batch": account.get("batch") or "",
            "kind": "paper-test",
            "title": test.get("title"),
            "subject": test.get("subject") or "",
            "at": _now_iso(),
            "at_ms": now_ms,
            "durationSeconds": elapsed_seconds,
            "startedAt": timer_session.get("startedAt") if timer_session else None,
            "endedAt": timer_session.get("endedAt") if timer_session else None,
            "score": result["score"],
            "total": result["total"],
            "scorePct": result["scorePct"],
            "selfMarks": True,
            "remarks": result["remarks"],
            "answerUrl": result.get("answerUrl", ""),
            "makeup": makeup_attempt,
        }
        await db[ANALYTICS_TEST_HISTORY].update_one(
            {"studentId": sid, "id": attempt_id}, {"$set": history}, upsert=True
        )
        return {
            "ok": True,
            "kind": "paper-test",
            "testId": body.testId,
            "title": test.get("title"),
            "score": result["score"],
            "total": result["total"],
            "scorePct": result["scorePct"],
            "selfMarks": True,
            "remarks": result["remarks"],
            "answerUrl": result.get("answerUrl", ""),
            "message": "Marks mentor ko bhej diye gaye",
        }

    rows = await _candidates(db, test)
    if not rows:
        raise HTTPException(status_code=409, detail="Is test ke liye published questions nahi hain")
    want = int(test.get("question_count") or 0) or min(10, len(rows))
    want = max(1, min(want, MAX_QUESTIONS, len(rows)))
    chosen = pick_questions(rows, want, f"{body.testId}:{sid}")

    if not body.answers:
        raise HTTPException(status_code=422, detail="Kam se kam ek question ka jawab chuno")
    result = grade(chosen, body.answers, test.get("total_marks"))

    history = {
        "id": attempt_id,
        "testId": body.testId,
        "studentId": sid,
        "studentName": account.get("studentName") or sid,
        "batch": account.get("batch") or "",
        "kind": "mcq-test",
        "title": test.get("title"),
        "subject": test.get("subject") or "",
        "at": _now_iso(),
        "at_ms": now_ms,
        "durationSeconds": elapsed_seconds,
        "startedAt": timer_session.get("startedAt") if timer_session else None,
        "endedAt": timer_session.get("endedAt") if timer_session else None,
        "score": result["score"],
        "total": result["total"],
        "scorePct": result["scorePct"],
        "selfMarks": False,
        "makeup": makeup_attempt,
    }
    await db[ANALYTICS_TEST_HISTORY].update_one(
        {"studentId": sid, "id": attempt_id}, {"$set": history}, upsert=True
    )

    attempt_doc = {
        "studentId": sid,
        "attemptId": attempt_id,
        "kind": "mentor-test",
        "group": account.get("group") or "",
        "date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "completedAt": now_ms,
        "durationSeconds": body.durationSeconds,
        "questionIds": [str(r.get("id")) for r in chosen],
        "answers": body.answers,
        "review": result["review"],
        "score": result["score"],
        "total": result["total"],
        "config": {"testId": body.testId, "title": test.get("title"), "subject": test.get("subject") or ""},
    }
    await db[STUDENT_MCQ_ATTEMPTS].update_one(
        {"studentId": sid, "attemptId": attempt_id}, {"$set": attempt_doc}, upsert=True
    )

    return {
        "ok": True,
        "testId": body.testId,
        "title": test.get("title"),
        "score": result["score"],
        "total": result["total"],
        "scorePct": result["scorePct"],
        "correctCount": result["correctCount"],
        "questionCount": len(chosen),
        "review": result["review"],
    }


# --------------------------------------------------------------------------- #
# Answer-sheet upload (paper tests)
# --------------------------------------------------------------------------- #
# Inline base64 ceiling ≈ Cloud Run's 32 MB request cap minus base64
# overhead. Larger sheets stage through /api/uploads (chunked) — storage is
# chunked too (file_chunks), so Mongo's 16 MB document limit no longer binds.
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
ALLOWED_UPLOAD_MIME = {"application/pdf", "image/jpeg", "image/png", "image/webp"}


class AnswerSheetUpload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    studentId: str = Field(min_length=3, max_length=32)
    password: str = Field(min_length=1, max_length=128)
    testId: str = Field(min_length=2, max_length=96)
    base64: str = Field(default="", max_length=30_000_000)  # ~20 MB file inline
    stagedId: Optional[str] = Field(default=None, max_length=64)
    mimeType: str = Field(default="application/pdf", max_length=120)
    filename: str = Field(default="answer-sheet", max_length=200)

    @model_validator(mode="after")
    def _one_source(self):
        if bool(self.base64) == bool(self.stagedId):
            raise ValueError("Provide exactly one of base64 or stagedId")
        return self


@router.post("/upload")
async def upload_answer_sheet(body: AnswerSheetUpload):
    """Upload a paper-test answer sheet — replaces the dead Apps Script
    `student.test.uploadSubmission` action. Larger files arrive through the
    shared, Mongo-backed chunk staging endpoint.

    The file is stored in MongoDB (``answer_sheet_files``) and a retrieval URL
    is returned. The server also records whether this upload arrived in the
    open window, so marks can remain available after the deadline. The student
    later enters marks through ``/api/student-tests/submit``; the server uses
    this recorded file URL rather than trusting a caller-supplied link.
    """
    sid = body.studentId.strip().upper()
    await _validate_existing_student_login(sid, body.password)

    db = get_db()
    test = await db[MENTOR_TESTS].find_one({"testId": body.testId, "published": True})
    if not test:
        raise HTTPException(status_code=404, detail="Test nahi mila ya abhi publish nahi hua")

    if (test.get("kind") or "mcq-test") != "paper-test":
        raise HTTPException(status_code=400, detail="Answer-sheet uploads are only for paper tests")
    account = await _account(db, sid)
    if not matches_target(test, account):
        raise HTTPException(status_code=403, detail="This test is not assigned to your batch/group")
    makeup_minutes = await access_lib.makeup_minutes(db, sid, test, account)
    view = access_lib.shifted_view(test, makeup_minutes)
    state = window_state(view, _now_ms())
    existing_upload = await _latest_answer_upload(db, sid, body.testId)
    if existing_upload and body.stagedId:
        # Only treat a fresh, complete staged retry as an idempotent upload.
        # Reusing a consumed stagedId must still report its normal 404.
        from routers.chunked_uploads import UPLOAD_STAGING, release_staged

        staged = await db[UPLOAD_STAGING].find_one({
            "uploadId": body.stagedId, "expiresAt": {"$gt": int(time.time())},
        })
        if not staged or len(staged.get("received") or []) != int(staged.get("chunks") or 0):
            existing_upload = None
        else:
            await release_staged(body.stagedId)
    if existing_upload:
        # Re-entry/retry after leaving the app should return the saved submission
        # instead of making the client upload the same sheet again.
        unlock = await _late_upload_unlock(db, sid, body.testId, include_submitted=True)
        previous_submission = await db[ANALYTICS_TEST_HISTORY].find_one({
            "studentId": sid, "testId": body.testId, "kind": "paper-test",
        })
        existing_url = (
            f"/api/student-tests/answer-sheet/{existing_upload['fileId']}"
            if existing_upload.get("fileId") else ""
        )
        on_time_upload = state == "closed" and _answer_uploaded_during_open_window(existing_upload, view)
        marks_allowed = bool(
            state == "open"
            or (
                state == "closed"
                and (
                    on_time_upload
                    or (unlock and unlock.get("status") in {"open", "submitted"})
                )
            )
        )
        return {
            "ok": True,
            "fileId": existing_upload.get("fileId"),
            "url": existing_url,
            "uploadedAnswerUrl": existing_url,
            "filename": existing_upload.get("filename") or "",
            "answerUploadedAt": existing_upload.get("createdAt"),
            "answerSheetUploaded": True,
            "alreadyUploaded": True,
            "attempted": True,
            "submissionStatus": "marked" if previous_submission and previous_submission.get("selfMarks") else "answer-uploaded",
            "marksSubmissionAllowed": marks_allowed,
        }

    late_unlock = await _late_upload_unlock(db, sid, body.testId)
    if state == "upcoming" or (state == "closed" and not late_unlock):
        detail = "Is test ki window abhi shuru nahi hui" if state == "upcoming" else "Is test ki window band hai; mentor se late upload reopen karne ko kahen"
        raise HTTPException(status_code=409, detail=detail)

    if body.stagedId:
        from routers.chunked_uploads import release_staged, resolve_staged

        file_bytes, _meta = await resolve_staged(body.stagedId)
        await release_staged(body.stagedId)
    else:
        try:
            file_bytes = base64.b64decode(body.base64)
        except Exception:
            raise HTTPException(status_code=400, detail="File data invalid")
        if len(file_bytes) > MAX_UPLOAD_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"Single-request uploads accept up to {MAX_UPLOAD_BYTES // (1024 * 1024)} MB — larger sheets upload chunked.",
            )

    if not file_bytes:
        raise HTTPException(status_code=400, detail="File khali nahi honi chahiye")

    mime = body.mimeType.split(";")[0].strip().lower()
    if mime not in ALLOWED_UPLOAD_MIME:
        raise HTTPException(status_code=415, detail="Only PDF, JPEG, PNG ya WebP allowed")

    file_id = f"AS-{int(time.time() * 1000)}-{hashlib.md5(file_bytes).hexdigest()[:8]}"
    uploaded_at = _now_iso()
    await db[ANSWER_SHEET_FILES].update_one(
        {"fileId": file_id},
        {
            "$set": {
                "fileId": file_id,
                "studentId": sid,
                "testId": body.testId,
                "filename": body.filename[:200],
                "mimeType": mime,
                "size": len(file_bytes),
                "createdAt": uploaded_at,
                # Captured on the server at upload time. Marks remain allowed
                # after the deadline only for a sheet received in this open
                # window; a late sheet still needs the mentor's unlock below.
                "uploadWindowState": state,
            },
            "$unset": {"data": ""},
        },
        upsert=True,
    )
    await put_stored_file(db, ANSWER_SHEET_FILES, file_id, file_bytes)
    if state == "closed" and late_unlock:
        await db[LATE_TEST_UPLOAD_UNLOCKS].update_one(
            {"studentId": sid, "testId": body.testId, "status": "open"},
            {"$set": {"status": "submitted", "submittedAt": uploaded_at, "fileId": file_id}},
        )

    answer_url = f"/api/student-tests/answer-sheet/{file_id}"
    # An uploaded paper is already a real submission, even if self-marks have
    # not been entered yet. Record it immediately so the mentor roster and the
    # student's Tests list stop treating the student as absent. /submit upserts
    # this same stable attempt ID when marks arrive, replacing the placeholder.
    existing_attempt = await db[ANALYTICS_TEST_HISTORY].find_one({
        "studentId": sid, "testId": body.testId, "kind": "paper-test",
    })
    if not existing_attempt:
        attempt_id = f"mentor-test:{body.testId}:{sid}"
        await db[ANALYTICS_TEST_HISTORY].update_one(
            {"studentId": sid, "id": attempt_id},
            {"$setOnInsert": {
                "id": attempt_id,
                "entryId": attempt_id,
                "testId": body.testId,
                "studentId": sid,
                "studentName": account.get("studentName") or sid,
                "batch": account.get("batch") or "",
                "kind": "paper-test",
                "title": test.get("title"),
                "subject": test.get("subject") or "",
                "at": uploaded_at,
                "at_ms": _now_ms(),
                "score": None,
                "total": test.get("total_marks"),
                "scorePct": None,
                "selfMarks": False,
                "answerUrl": answer_url,
            }},
            upsert=True,
        )
    else:
        await db[ANALYTICS_TEST_HISTORY].update_one(
            {"_id": existing_attempt["_id"]}, {"$set": {"answerUrl": answer_url}}
        )

    return {
        "ok": True,
        "fileId": file_id,
        "url": answer_url,
        "uploadedAnswerUrl": answer_url,
        "filename": body.filename[:200],
        "answerUploadedAt": uploaded_at,
        "answerSheetUploaded": True,
        "alreadyUploaded": False,
        "attempted": True,
        "marksSubmissionAllowed": True,
        "submissionStatus": "answer-uploaded",
    }


@router.get("/answer-sheet/{file_id}")
async def get_answer_sheet(file_id: str, request: Request):
    """Retrieve a stored answer sheet.

    Auth (either):
    - Mentor: ``Authorization: Bearer <jwt>`` — full access.
    - Student: ``X-Student-Id`` + ``X-Session-Password`` headers — own files only.
    """
    db = get_db()
    doc = await db[ANSWER_SHEET_FILES].find_one({"fileId": file_id})
    if not doc:
        raise HTTPException(status_code=404, detail="Answer sheet nahi mila")

    auth = request.headers.get("Authorization", "")
    if auth.startswith("Bearer "):
        # Mentor JWT — allow all (require_mentor is imported but we check
        # the header manually so the endpoint also works for students).
        from auth import decode_token

        try:
            claims = decode_token(auth[len("Bearer "):].strip())
            if claims.get("role") != "mentor":
                raise HTTPException(status_code=403, detail="Mentor role required")
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(status_code=401, detail="Invalid or expired token")
    else:
        sid = request.headers.get("X-Student-Id", "").strip().upper()
        pwd = request.headers.get("X-Session-Password", "")
        if not sid or not pwd:
            raise HTTPException(status_code=401, detail="Authentication required")
        if sid != doc.get("studentId"):
            raise HTTPException(status_code=403, detail="Yeh answer sheet tumhare liye nahi hai")
        from routers.student_auth import authenticate_student

        result = await authenticate_student(sid, pwd)
        if result.get("success") is not True:
            raise HTTPException(status_code=401, detail="Session expired. Sign in again.")

    if doc.get("data") is not None:
        file_bytes = base64.b64decode(doc["data"])  # legacy single-doc store
    else:
        file_bytes = await get_stored_file(db, ANSWER_SHEET_FILES, file_id)
        if file_bytes is None:
            raise HTTPException(status_code=404, detail="Answer sheet data nahi mili")
    return Response(
        content=file_bytes,
        media_type=doc["mimeType"],
        headers={
            "Content-Disposition": f'inline; filename="{doc["filename"]}"',
            "Content-Length": str(len(file_bytes)),
        },
    )
