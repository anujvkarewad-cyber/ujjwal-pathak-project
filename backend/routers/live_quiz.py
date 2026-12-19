"""Daily Live Quiz — Mentor PDF authoring, 300-student live room, podium leaderboard & anti-leak review.

Designed around four owner rules:
1. Mentor uploads a single Daily MCQ PDF (Questions + Answer Key / Solutions),
   previews/edits extracted questions, and schedules Group-wise (`Group 1`,
   `Group 2`, or `Both Groups`).
2. ICAI MCQ marking: +marks per correct answer (default +1), 0 negative marking,
   fastest `timeSeconds` breaks ties, and full solutions stay locked on the
   server until the quiz window closes (`solutionUnlockAt`).
3. Rollout safety: defaults to `rolloutMode = "ump0000_only"` so live testing
   happens exclusively on `UMP0000` across Android APK + Student Webapp while
   all other students continue seeing "Coming Soon" until the mentor flips
   `rolloutMode` to `"all"` from the Mentor Dashboard.
4. High concurrency (up to 300 simultaneous students by default, covering
   250+ Group 1 students): bounded auth semaphore + short-lived signed token
   cache, in-memory sanitized paper cache, cached join counters, and atomic
   per-student attempt records.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Literal, Optional

import jwt
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel, ConfigDict, Field
from pymongo.errors import DuplicateKeyError

from auth import require_mentor
from config import settings
from db import (
    ANALYTICS_TEST_HISTORY,
    LIVE_QUIZ_ATTEMPTS,
    LIVE_QUIZ_SETTINGS,
    LIVE_QUIZZES,
    STUDENT_ACCOUNTS,
    STUDENT_MCQ_ATTEMPTS,
    get_db,
)
from live_quiz_pdf import (
    VALID_LETTERS,
    apply_answer_key_pdf_to_questions,
    extract_daily_mcqs,
)
import push as push_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/live-quiz", tags=["live-quiz"])

IST = timezone(timedelta(hours=5, minutes=30))
JOIN_LEAD_MS = 5 * 60 * 1000
SUBMIT_GRACE_MS = 90 * 1000
DEFAULT_MAX_PARTICIPANTS = 300
MAX_ALLOWED_PARTICIPANTS = 500
# Single-request (inline base64 / multipart) ceiling ≈ Cloud Run's 32 MB
# request cap minus base64 overhead. Larger PDFs stage through /api/uploads
# (chunked) and are accepted up to PARSE_MAX_BYTES — parsing loads the whole
# PDF into memory on a 1 Gi instance, so the processing ceiling is separate.
PDF_MAX_BYTES = 20 * 1024 * 1024
PARSE_MAX_BYTES = int(os.environ.get("UMP_PARSE_MAX_MB", "256")) * 1024 * 1024

ALLOWED_GROUPS = ("Group 1", "Group 2", "Both Groups")

# ── High-concurrency in-memory caches (cleared by reset_db in tests) ─────────
_AUTH_SEMAPHORE = asyncio.Semaphore(32)
_HMAC_SECRET = os.urandom(32)
_VERIFIED_CREDS: dict[bytes, float] = {}
_VERIFIED_TTL_SEC = 900.0  # 15 min

_PAPER_CACHE: dict[str, tuple[str, dict[str, Any]]] = {}
_JOIN_COUNT_CACHE: dict[str, tuple[float, int]] = {}
_LEADERBOARD_CACHE: dict[tuple[str, bool], tuple[float, list[dict[str, Any]]]] = {}
_SETTINGS_CACHE: dict[int, tuple[float, dict[str, Any]]] = {}
_QUIZ_DOC_CACHE: dict[tuple[int, str], tuple[float, dict[str, Any]]] = {}
_ACCOUNT_TOKEN_CACHE: dict[tuple[int, str, str], tuple[float, dict[str, Any]]] = {}


def invalidate_attempt_caches(quiz_id: str) -> None:
    """Clear only participant/leaderboard counters (keeps static paper & quiz doc hot)."""
    _JOIN_COUNT_CACHE.pop(quiz_id, None)
    _LEADERBOARD_CACHE.pop((quiz_id, False), None)
    _LEADERBOARD_CACHE.pop((quiz_id, True), None)


def invalidate_live_quiz_caches(quiz_id: Optional[str] = None) -> None:
    """Clear process-local caches (used on quiz edits and between pytest runs)."""
    if quiz_id is None:
        _VERIFIED_CREDS.clear()
        _PAPER_CACHE.clear()
        _JOIN_COUNT_CACHE.clear()
        _LEADERBOARD_CACHE.clear()
        _SETTINGS_CACHE.clear()
        _QUIZ_DOC_CACHE.clear()
        _ACCOUNT_TOKEN_CACHE.clear()
    else:
        _PAPER_CACHE.pop(quiz_id, None)
        _JOIN_COUNT_CACHE.pop(quiz_id, None)
        _LEADERBOARD_CACHE.pop((quiz_id, False), None)
        _LEADERBOARD_CACHE.pop((quiz_id, True), None)
        for k in [k for k in _QUIZ_DOC_CACHE if k[1] == quiz_id]:
            _QUIZ_DOC_CACHE.pop(k, None)


def _now_ms() -> int:
    return int(time.time() * 1000)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_iso_to_epoch_ms(raw: str) -> int:
    text = str(raw or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="Timestamp is required.")
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Invalid timestamp: {raw}") from None
    if dt.tzinfo is None:
        # Mentor enters local India times when timezone offset is omitted
        dt = dt.replace(tzinfo=IST)
    return int(dt.timestamp() * 1000)


def _epoch_ms_to_ist_iso(epoch_ms: int) -> str:
    return datetime.fromtimestamp(epoch_ms / 1000.0, tz=IST).isoformat(timespec="seconds")


def _normalize_group(raw: Optional[str]) -> str:
    val = str(raw or "Both Groups").strip()
    low = val.lower()
    if low in {"group 1", "group1", "group i", "g1"}:
        return "Group 1"
    if low in {"group 2", "group2", "group ii", "g2"}:
        return "Group 2"
    if low in {"both", "both groups", "all", "all groups", ""}:
        return "Both Groups"
    raise HTTPException(status_code=400, detail="Choose Group 1, Group 2, or Both Groups.")


def _student_group_bucket(raw: Any) -> str:
    low = str(raw or "").strip().lower()
    if "both" in low or ("1" in low and "2" in low):
        return "both"
    if low in {"group 1", "group1", "group i", "g1", "1"} or "group 1" in low or "group i" in low:
        return "group1"
    if low in {"group 2", "group2", "group ii", "g2", "2"} or "group 2" in low or "group ii" in low:
        return "group2"
    return "both"


def _quiz_applies_to_student_group(quiz: dict[str, Any], student_group: Any, is_test_student: bool) -> bool:
    if is_test_student:
        return True
    q_group = _normalize_group(quiz.get("group"))
    if q_group == "Both Groups":
        return True
    s_bucket = _student_group_bucket(student_group)
    if bool(quiz.get("exclusiveGroup")):
        return (q_group == "Group 1" and s_bucket == "group1") or (
            q_group == "Group 2" and s_bucket == "group2"
        )
    if s_bucket == "both":
        return True
    if q_group == "Group 1":
        return s_bucket == "group1"
    if q_group == "Group 2":
        return s_bucket == "group2"
    return True


async def _get_settings(db) -> dict[str, Any]:
    now_mono = time.monotonic()
    hit = _SETTINGS_CACHE.get(id(db))
    if hit and hit[0] > now_mono:
        return hit[1]
    doc = await db[LIVE_QUIZ_SETTINGS].find_one({"_id": "global"})
    if not doc:
        res = {
            "rolloutMode": "ump0000_only",
            "testStudentIds": ["UMP0000"],
            "defaultMaxParticipants": DEFAULT_MAX_PARTICIPANTS,
        }
        _SETTINGS_CACHE[id(db)] = (now_mono + 1.5, res)
        return res
    test_ids = [
        str(x).strip().upper()
        for x in (doc.get("testStudentIds") or ["UMP0000"])
        if str(x).strip()
    ]
    if "UMP0000" not in test_ids:
        test_ids.insert(0, "UMP0000")
    mode = str(doc.get("rolloutMode") or "ump0000_only").strip()
    if mode not in {"ump0000_only", "all"}:
        mode = "ump0000_only"
    max_p = int(doc.get("defaultMaxParticipants") or DEFAULT_MAX_PARTICIPANTS)
    max_p = max(1, min(MAX_ALLOWED_PARTICIPANTS, max_p))
    res = {
        "rolloutMode": mode,
        "testStudentIds": test_ids,
        "defaultMaxParticipants": max_p,
        "updatedAt": doc.get("updatedAt") or "",
    }
    _SETTINGS_CACHE[id(db)] = (now_mono + 1.5, res)
    return res


async def _get_quiz_cached(db, quiz_id: str) -> Optional[dict[str, Any]]:
    hdr = await db[LIVE_QUIZZES].find_one({"quizId": quiz_id}, {"_id": 0, "questions": 0})
    if not hdr:
        return None
    ver = str(hdr.get("updatedAt") or "")
    key = (id(db), quiz_id)
    hit = _QUIZ_DOC_CACHE.get(key)
    if hit and hit[0] == ver:
        merged = dict(hdr)
        merged["questions"] = hit[1]
        return merged
    full_doc = await db[LIVE_QUIZZES].find_one({"quizId": quiz_id}, {"_id": 0})
    if not full_doc:
        return None
    _QUIZ_DOC_CACHE[key] = (str(full_doc.get("updatedAt") or ""), full_doc.get("questions") or [])
    return full_doc


def _is_test_student(student_id: str, account: dict[str, Any], cfg: dict[str, Any]) -> bool:
    sid = str(student_id or "").strip().upper()
    test_ids = {str(x).strip().upper() for x in (cfg.get("testStudentIds") or ["UMP0000"])}
    return sid in test_ids or sid == "UMP0000" or bool(account.get("master"))


def _cred_stamp(sid: str, account: dict[str, Any]) -> str:
    raw = f"{sid}|{account.get('passwordHash') or ''}|{account.get('password') or ''}"
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


def _issue_live_quiz_token(sid: str, account: dict[str, Any]) -> str:
    now_s = int(time.time())
    payload = {
        "sub": sid,
        "scope": "live_quiz_student",
        "cst": _cred_stamp(sid, account),
        "iat": now_s,
        "exp": now_s + 4 * 3600,
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm="HS256")


async def _authenticate_live_quiz_student(
    request: Request,
    body_student_id: Optional[str] = None,
    body_password: Optional[str] = None,
    body_token: Optional[str] = None,
) -> tuple[str, dict[str, Any], str]:
    """Fast, 300-concurrency-safe student authenticator.

    Supports:
    - Short-lived `liveQuizToken` (Bearer header or JSON field) with fresh DB
      access check (0ms CPU, zero bcrypt cost), OR
    - `studentId` + `password` (JSON body or `X-Student-Id` / `X-Session-Password`
      headers) backed by a 15-min HMAC cache + `asyncio.Semaphore(32)` so 300
      simultaneous students queue smoothly instead of dropping with 503.
    """
    from routers.student_auth import _attempt_access_allowed, _password_ok, normalize_student_id

    db = get_db()

    # 1. Try signed liveQuizToken first if supplied
    raw_tok = (body_token or "").strip()
    if not raw_tok:
        auth_hdr = (request.headers.get("Authorization") or "").strip()
        if auth_hdr.lower().startswith("bearer "):
            raw_tok = auth_hdr[7:].strip()

    if raw_tok:
        try:
            claims = jwt.decode(raw_tok, settings.jwt_secret, algorithms=["HS256"])
            if claims.get("scope") == "live_quiz_student":
                sid = normalize_student_id(claims.get("sub") or "")
                cst = str(claims.get("cst") or "")
                if sid and cst:
                    acc_cache_key = (id(db), sid, cst)
                    now_mono = time.monotonic()
                    cached_acc = _ACCOUNT_TOKEN_CACHE.get(acc_cache_key)
                    if cached_acc and cached_acc[0] > now_mono:
                        account = cached_acc[1]
                    else:
                        account = await db[STUDENT_ACCOUNTS].find_one(
                            {"studentId": sid},
                            {
                                "_id": 0,
                                "studentId": 1,
                                "studentName": 1,
                                "passwordHash": 1,
                                "password": 1,
                                "group": 1,
                                "batch": 1,
                                "attempt": 1,
                                "status": 1,
                                "removedAt": 1,
                                "accessEnabled": 1,
                                "master": 1,
                            },
                        )
                        if account and _cred_stamp(sid, account) == cst:
                            if len(_ACCOUNT_TOKEN_CACHE) > 2048:
                                _ACCOUNT_TOKEN_CACHE.clear()
                            _ACCOUNT_TOKEN_CACHE[acc_cache_key] = (now_mono + 2.0, account)
                        else:
                            account = None
                    if account:
                        _enforce_account_active(account)
                        return sid, account, raw_tok
        except HTTPException:
            raise
        except Exception:
            # Fall through to password check if provided
            pass

    # 2. Password check (body or headers)
    sid = normalize_student_id(
        body_student_id or request.headers.get("X-Student-Id") or ""
    )
    pwd = str(
        body_password
        if body_password is not None
        else (request.headers.get("X-Session-Password") or "")
    ).strip()
    if not sid or not pwd:
        raise HTTPException(status_code=401, detail="Student authentication required.")

    account = await db[STUDENT_ACCOUNTS].find_one({"studentId": sid})
    if not account:
        raise HTTPException(status_code=401, detail="Student authentication required.")

    _enforce_account_active(account)

    # Check HMAC proof cache
    stamp_bytes = hmac.new(
        _HMAC_SECRET,
        f"{sid}|{_cred_stamp(sid, account)}|{pwd}".encode(),
        hashlib.sha256,
    ).digest()
    now_mono = time.monotonic()
    exp_at = _VERIFIED_CREDS.get(stamp_bytes)
    if not exp_at or exp_at <= now_mono:
        async with _AUTH_SEMAPHORE:
            ok = await asyncio.to_thread(_password_ok, pwd, account)
        if not ok:
            raise HTTPException(status_code=401, detail="Invalid student credentials.")
        if len(_VERIFIED_CREDS) > 4096:
            _VERIFIED_CREDS.clear()
        _VERIFIED_CREDS[stamp_bytes] = time.monotonic() + _VERIFIED_TTL_SEC

    if not account.get("master") and sid != "UMP0000":
        if not _attempt_access_allowed(
            str(account.get("attempt") or ""), str(account.get("batch") or "")
        ):
            raise HTTPException(status_code=403, detail="Your attempt window is closed.")

    return sid, account, _issue_live_quiz_token(sid, account)


def _enforce_account_active(account: dict[str, Any]) -> None:
    if account.get("removedAt") or str(account.get("status") or "").strip().lower() == "removed":
        raise HTTPException(status_code=403, detail="Account removed from program.")
    if account.get("accessEnabled") is False:
        raise HTTPException(status_code=403, detail="Your app access is turned off by your mentor.")


# ── Pydantic Models ──────────────────────────────────────────────────────────
class QuizOptionModel(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str = Field(min_length=1, max_length=4)
    text: str = Field(min_length=1, max_length=2000)


class QuizQuestionModel(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: Optional[str] = Field(default=None, max_length=32)
    caseTitle: str = Field(default="", max_length=300)
    caseStudy: str = Field(default="", max_length=15000)
    prompt: str = Field(min_length=1, max_length=6000)
    options: list[QuizOptionModel] = Field(min_length=2, max_length=6)
    correctOptionId: str = Field(default="", max_length=4)
    explanation: str = Field(default="", max_length=3000)
    marks: int = Field(default=1, ge=1, le=20)
    timeSeconds: Optional[int] = Field(default=None, ge=0, le=1800)


class ParsePdfJsonBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    fileName: str = Field(default="daily-mcq.pdf", max_length=240)
    pdfBase64: Optional[str] = None
    pdfStagedId: Optional[str] = Field(default=None, max_length=64)
    rawText: Optional[str] = Field(default=None, max_length=200_000)
    answerFileName: str = Field(default="", max_length=240)
    answerPdfBase64: Optional[str] = None
    answerPdfStagedId: Optional[str] = Field(default=None, max_length=64)
    answerRawText: Optional[str] = Field(default=None, max_length=200_000)
    defaultMarks: int = Field(default=1, ge=1, le=20)


class ParseAnswerPdfJsonBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    fileName: str = Field(default="answer-key.pdf", max_length=240)
    pdfBase64: Optional[str] = None
    pdfStagedId: Optional[str] = Field(default=None, max_length=64)
    rawText: Optional[str] = Field(default=None, max_length=200_000)
    questions: list[dict[str, Any]] = Field(default_factory=list, max_length=200)


class CreateLiveQuizBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    title: str = Field(min_length=1, max_length=180)
    group: str = Field(default="Group 1", max_length=40)
    exclusiveGroup: bool = False
    subject: str = Field(default="Mixed / Daily MCQ", max_length=80)
    windowStart: str = Field(min_length=8, max_length=48)
    windowEnd: Optional[str] = Field(default=None, max_length=48)
    durationMinutes: Optional[int] = Field(default=None, ge=1, le=240)
    questionTimeSeconds: int = Field(default=0, ge=0, le=1800)
    lobbyMinutes: int = Field(default=5, ge=0, le=120)
    answerReleaseMode: Literal["on_quiz_end", "instant_on_submit", "on_window_close"] = "on_quiz_end"
    maxParticipants: int = Field(default=DEFAULT_MAX_PARTICIPANTS, ge=1, le=MAX_ALLOWED_PARTICIPANTS)
    visibility: Literal["follow_global", "ump0000_only", "all"] = "follow_global"
    status: Literal["draft", "published"] = "draft"
    sourceFileName: str = Field(default="", max_length=240)
    questions: list[QuizQuestionModel] = Field(min_length=1, max_length=150)


class PatchLiveQuizBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    title: Optional[str] = Field(default=None, min_length=1, max_length=180)
    group: Optional[str] = Field(default=None, max_length=40)
    exclusiveGroup: Optional[bool] = None
    subject: Optional[str] = Field(default=None, max_length=80)
    windowStart: Optional[str] = Field(default=None, max_length=48)
    windowEnd: Optional[str] = Field(default=None, max_length=48)
    durationMinutes: Optional[int] = Field(default=None, ge=1, le=240)
    questionTimeSeconds: Optional[int] = Field(default=None, ge=0, le=1800)
    lobbyMinutes: Optional[int] = Field(default=None, ge=0, le=120)
    answerReleaseMode: Optional[Literal["on_quiz_end", "instant_on_submit", "on_window_close"]] = None
    maxParticipants: Optional[int] = Field(default=None, ge=1, le=MAX_ALLOWED_PARTICIPANTS)
    visibility: Optional[Literal["follow_global", "ump0000_only", "all"]] = None
    questions: Optional[list[QuizQuestionModel]] = Field(default=None, min_length=1, max_length=150)


class PublishQuizBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    publish: bool = True
    sendNotification: bool = False


class PatchSettingsBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    rolloutMode: Optional[Literal["ump0000_only", "all"]] = None
    testStudentIds: Optional[list[str]] = Field(default=None, max_length=20)
    defaultMaxParticipants: Optional[int] = Field(default=None, ge=1, le=MAX_ALLOWED_PARTICIPANTS)


class StudentAuthPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")
    studentId: Optional[str] = Field(default=None, max_length=64)
    password: Optional[str] = Field(default=None, max_length=256, repr=False)
    liveQuizToken: Optional[str] = Field(default=None, max_length=1024, repr=False)


class StudentQuizRequest(StudentAuthPayload):
    testId: str = Field(min_length=2, max_length=96)


class StudentSubmitRequest(StudentQuizRequest):
    answers: dict[str, str] = Field(default_factory=dict)
    autoSubmitted: bool = False


# ── Pure Question & Phase Helpers ────────────────────────────────────────────
def _sanitize_questions_for_save(
    questions: list[QuizQuestionModel], require_keys: bool
) -> tuple[list[dict[str, Any]], int]:
    cleaned: list[dict[str, Any]] = []
    total_marks = 0
    for idx, q in enumerate(questions, start=1):
        prompt = q.prompt.strip()
        if not prompt:
            raise HTTPException(status_code=400, detail=f"Question {idx} prompt cannot be empty.")
        opts: list[dict[str, str]] = []
        seen_ids: set[str] = set()
        for o_idx, opt in enumerate(q.options):
            oid = str(opt.id or VALID_LETTERS[min(o_idx, 3)]).strip().upper()
            if oid not in VALID_LETTERS or oid in seen_ids:
                oid = VALID_LETTERS[min(o_idx, 3)]
            seen_ids.add(oid)
            otext = opt.text.strip()
            if not otext:
                raise HTTPException(
                    status_code=400,
                    detail=f"Question {idx} option {oid} text cannot be empty.",
                )
            opts.append({"id": oid, "text": otext})

        ans = str(q.correctOptionId or "").strip().upper()
        valid_opt_ids = {o["id"] for o in opts}
        if require_keys and ans not in valid_opt_ids:
            raise HTTPException(
                status_code=400,
                detail=f"Question {idx} is missing a valid correct answer ({'/'.join(sorted(valid_opt_ids))}).",
            )
        marks = max(1, min(20, int(q.marks or 1)))
        total_marks += marks
        case_study = (q.caseStudy or "").strip()
        case_title = (q.caseTitle or "").strip()
        if case_study and not case_title:
            case_title = "Case Scenario"
        q_doc: dict[str, Any] = {
            "id": f"Q{idx}",
            "caseTitle": case_title if case_study else "",
            "caseStudy": case_study,
            "prompt": prompt,
            "options": opts,
            "correctOptionId": ans if ans in valid_opt_ids else "",
            "explanation": (q.explanation or "").strip(),
            "marks": marks,
        }
        if q.timeSeconds is not None and int(q.timeSeconds) > 0:
            q_doc["timeSeconds"] = min(1800, int(q.timeSeconds))
        cleaned.append(q_doc)
    return cleaned, total_marks


def _lobby_minutes(quiz: dict[str, Any]) -> int:
    raw = quiz.get("lobbyMinutes")
    if raw is None:
        return 5
    try:
        return max(0, min(120, int(raw)))
    except (TypeError, ValueError):
        return 5


def _lobby_lead_ms(quiz: dict[str, Any]) -> int:
    return _lobby_minutes(quiz) * 60 * 1000


def _answer_release_mode(quiz: dict[str, Any]) -> str:
    raw = str(quiz.get("answerReleaseMode") or "on_quiz_end").strip()
    if raw in {"on_quiz_end", "instant_on_submit", "on_window_close"}:
        return raw
    return "on_quiz_end"


def _compute_total_question_seconds(questions: list[dict[str, Any]], q_timer_sec: int) -> int:
    if q_timer_sec > 0 or any(int(q.get("timeSeconds") or 0) > 0 for q in questions):
        return sum(int(q.get("timeSeconds") or q_timer_sec or 60) for q in questions)
    return 0


def _quiz_total_question_seconds(quiz: dict[str, Any]) -> int:
    stored = quiz.get("totalQuestionSeconds")
    if stored is not None:
        try:
            val = int(stored)
            if val >= 0:
                return val
        except (TypeError, ValueError):
            pass
    q_timer_sec = max(0, int(quiz.get("questionTimeSeconds") or 0))
    qs = quiz.get("questions")
    if isinstance(qs, list) and qs:
        return _compute_total_question_seconds(qs, q_timer_sec)
    q_count = max(0, int(quiz.get("questionCount") or 0))
    if q_timer_sec > 0 and q_count > 0:
        return q_timer_sec * q_count
    return 0


def _quiz_phase(quiz: dict[str, Any], now_ms: int) -> str:
    if quiz.get("status") != "published":
        return "draft"
    start_ms = int(quiz["windowStartEpoch"])
    end_ms = int(quiz["windowEndEpoch"])
    if now_ms > end_ms:
        return "ended"
    if now_ms >= start_ms:
        return "live"
    lobby_ms = _lobby_lead_ms(quiz)
    if lobby_ms > 0 and now_ms >= start_ms - lobby_ms:
        return "lobby"
    return "upcoming"


def _solution_unlock_epoch(
    quiz: dict[str, Any],
    attempt: Optional[dict[str, Any]] = None,
) -> int:
    start_ms = int(quiz["windowStartEpoch"])
    end_ms = int(quiz["windowEndEpoch"])
    mode = _answer_release_mode(quiz)
    if mode == "instant_on_submit":
        if attempt and attempt.get("status") == "submitted":
            return int(attempt.get("submittedAtEpoch") or start_ms)
        return start_ms
    if mode == "on_quiz_end":
        total_q_sec = _quiz_total_question_seconds(quiz)
        if total_q_sec > 0:
            paced_end_ms = start_ms + total_q_sec * 1000
            return min(end_ms, paced_end_ms)
    dur_ms = int(quiz.get("durationMinutes") or 30) * 60_000
    return max(end_ms, start_ms + dur_ms)


def _sanitized_student_paper(quiz: dict[str, Any]) -> dict[str, Any]:
    qid = quiz["quizId"]
    ver = str(quiz.get("updatedAt") or "")
    cached = _PAPER_CACHE.get(qid)
    if cached and cached[0] == ver:
        return cached[1]
    quiz_q_sec = max(0, int(quiz.get("questionTimeSeconds") or 0))
    lobby_min = _lobby_minutes(quiz)
    start_epoch = int(quiz["windowStartEpoch"])
    paper = {
        "testId": qid,
        "quizId": qid,
        "title": quiz.get("title") or "Daily Live Quiz",
        "group": quiz.get("group") or "Both Groups",
        "subject": quiz.get("subject") or "Mixed / Daily MCQ",
        "windowStart": quiz["windowStart"],
        "windowEnd": quiz["windowEnd"],
        "windowStartEpoch": start_epoch,
        "windowEndEpoch": int(quiz["windowEndEpoch"]),
        "lobbyMinutes": lobby_min,
        "lobbyOpenEpoch": start_epoch - lobby_min * 60_000,
        "answerReleaseMode": _answer_release_mode(quiz),
        "durationMinutes": int(quiz.get("durationMinutes") or 30),
        "questionTimeSeconds": quiz_q_sec,
        "totalQuestionSeconds": _quiz_total_question_seconds(quiz),
        "solutionUnlockAt": _solution_unlock_epoch(quiz),
        "totalMarks": int(quiz.get("totalMarks") or len(quiz.get("questions") or [])),
        "questions": [
            {
                "id": q["id"],
                "caseTitle": q.get("caseTitle") or "",
                "caseStudy": q.get("caseStudy") or "",
                "prompt": q["prompt"],
                "marks": int(q.get("marks") or 1),
                "timeSeconds": int(q.get("timeSeconds") or quiz_q_sec or 0),
                "options": [{"id": o["id"], "text": o["text"]} for o in (q.get("options") or [])],
            }
            for q in (quiz.get("questions") or [])
        ],
    }
    _PAPER_CACHE[qid] = (ver, paper)
    return paper


async def _cached_join_count(db, quiz_id: str, force: bool = False) -> int:
    now_mono = time.monotonic()
    hit = _JOIN_COUNT_CACHE.get(quiz_id)
    if not force and hit and hit[0] > now_mono:
        return hit[1]
    cnt = await db[LIVE_QUIZ_ATTEMPTS].count_documents(
        {"quizId": quiz_id, "isTestStudent": {"$ne": True}}
    )
    _JOIN_COUNT_CACHE[quiz_id] = (now_mono + 2.0, int(cnt))
    return int(cnt)


async def _sorted_submitted_rows(
    db, quiz_id: str, include_test_students: bool, force: bool = False
) -> list[dict[str, Any]]:
    cache_key = (quiz_id, include_test_students)
    now_mono = time.monotonic()
    hit = _LEADERBOARD_CACHE.get(cache_key)
    if not force and hit and hit[0] > now_mono:
        return hit[1]

    query: dict[str, Any] = {"quizId": quiz_id, "status": "submitted"}
    if not include_test_students:
        query["isTestStudent"] = {"$ne": True}

    docs = await db[LIVE_QUIZ_ATTEMPTS].find(query, {"_id": 0}).to_list(length=1000)
    docs.sort(
        key=lambda r: (
            -int(r.get("score") or 0),
            int(r.get("timeSeconds") or 0),
            int(r.get("submittedAtEpoch") or 0),
            str(r.get("studentId") or ""),
        )
    )
    _LEADERBOARD_CACHE[cache_key] = (now_mono + 2.0, docs)
    return docs


# ══════════════════════════════════════════════════════════════════════════════
# CONTAINER PDF PARSER SELF-TEST (verified by scripts/verify-deploy.sh)
# ══════════════════════════════════════════════════════════════════════════════
@router.get("/pdf-health")
async def live_quiz_pdf_health():
    """Verify PyMuPDF + pypdf are installed and extract both 1-PDF and 2-PDF (Questions + separate Answer PDF) in-memory."""
    from live_quiz_pdf import (
        convert_solved_questions_from_text,
        extract_pdf_pages_text,
        parse_answer_key_from_text,
        parse_mcqs_from_text,
    )

    has_pymupdf = False
    has_pypdf = False
    extracted_count = 0
    separate_pdf_ok = False
    coaching_series_ok = False
    multi_chapter_ok = False
    try:
        import pymupdf
        import pypdf  # noqa: F401

        has_pymupdf = True
        has_pypdf = True
        with pymupdf.open() as doc:
            page = doc.new_page()
            page.insert_text(
                (50, 72),
                "1. Audit documentation standard is:\n(A) SA 200\n(B) SA 230\n(C) SA 240\n(D) SA 315\nANSWER KEY\n1. (B)",
            )
            sample_bytes = doc.tobytes()
        pages, _ = extract_pdf_pages_text(sample_bytes)
        parsed = parse_mcqs_from_text("\n".join(pages))
        extracted_count = len(parsed) if parsed and parsed[0].get("correctOptionId") == "B" else 0

        # Separate Questions PDF + Separate Answer Key PDF self-test
        with pymupdf.open() as q_doc:
            qp = q_doc.new_page()
            qp.insert_text(
                (50, 72),
                "1. Fraud standard is:\n(A) SA 200\n(B) SA 230\n(C) SA 240\n(D) SA 315",
            )
            q_bytes = q_doc.tobytes()
        with pymupdf.open() as a_doc:
            ap = a_doc.new_page()
            ap.insert_text((50, 72), "1. (C) - SA 240 deals with fraud.")
            a_bytes = a_doc.tobytes()
        q_pages, _ = extract_pdf_pages_text(q_bytes)
        a_pages, _ = extract_pdf_pages_text(a_bytes)
        qs_only = parse_mcqs_from_text("\n".join(q_pages))
        ans_map = parse_answer_key_from_text("\n".join(a_pages), existing_questions=qs_only)
        separate_pdf_ok = bool(
            len(qs_only) == 1
            and ans_map.get(1, {}).get("answer") == "C"
            and "sa 240" in (ans_map.get(1, {}).get("explanation") or "").lower()
        )

        # Coaching Series (M-1 + 2x2 options + '•' bullet + NUL minus) & Topic-Wise Solved Q self-test
        m_qs = parse_mcqs_from_text(
            "M-1 Under AS 2, NRV equals:\n(a) Cost (b) SP less completion & selling cost\n(c) Replacement cost (d) Invoice price"
        )
        m_ans = parse_answer_key_from_text("ANSWER KEY\nM-1\n(b)\nSUGGESTED EXPLANATIONS\nM-1 • (b)\nNRV = 750 \x00 310 = 440.")
        solved_qs = convert_solved_questions_from_text(
            "Question 6 — Cost of finished goods\nClosing stock is 2,000 kg at ₹140 per kg. Calculate closing stock.\nSolution\nClosing stock = ₹2,80,000"
        )
        coaching_series_ok = bool(
            len(m_qs) == 1
            and len(m_qs[0].get("options") or []) == 4
            and m_ans.get(1, {}).get("answer") == "B"
            and "750 − 310" in (m_ans.get(1, {}).get("explanation") or "")
            and len(solved_qs) == 1
            and solved_qs[0].get("correctOptionId") in {"A", "B", "C", "D"}
        )

        # Multi-Chapter PDF self-test (restarted 1..2 numbering across Chapter 1 & Chapter 2)
        mc_qs = parse_mcqs_from_text(
            "Chapter 1: AS 2\n"
            "1. AS 2 values inventories at:\n(A) Cost (B) Lower of cost and NRV (C) NRV (D) Market\n"
            "2. Abnormal waste is:\n(A) Capitalised (B) Expensed in P&L (C) Deferred (D) Ignored\n"
            "Chapter 2: AS 10\n"
            "1. AS 10 deals with:\n(A) Intangibles (B) Leases (C) Property Plant and Equipment (D) Revenue\n"
            "2. Land generally has:\n(A) 5 yr life (B) 10 yr life (C) 20 yr life (D) Unlimited useful life\n"
            "ANSWER KEY\n"
            "Chapter 1\n1. (B)\n2. (B)\n"
            "Chapter 2\n1. (C)\n2. (D)"
        )
        multi_chapter_ok = bool(
            len(mc_qs) == 4
            and [q.get("correctOptionId") for q in mc_qs] == ["B", "B", "C", "D"]
        )
    except Exception as exc:
        return {
            "ok": False,
            "pymupdf": has_pymupdf,
            "pypdf": has_pypdf,
            "extractedQuestions": extracted_count,
            "separatePdfSelfTestOk": separate_pdf_ok,
            "coachingSeriesSelfTestOk": coaching_series_ok,
            "multiChapterSelfTestOk": multi_chapter_ok,
            "error": type(exc).__name__,
        }

    return {
        "ok": bool(
            has_pymupdf
            and has_pypdf
            and extracted_count == 1
            and separate_pdf_ok
            and coaching_series_ok
            and multi_chapter_ok
        ),
        "pymupdf": has_pymupdf,
        "pypdf": has_pypdf,
        "extractedQuestions": extracted_count,
        "separatePdfSelfTestOk": separate_pdf_ok,
        "coachingSeriesSelfTestOk": coaching_series_ok,
        "multiChapterSelfTestOk": multi_chapter_ok,
    }


# ══════════════════════════════════════════════════════════════════════════════
# MENTOR ENDPOINTS
# ══════════════════════════════════════════════════════════════════════════════
@router.get("/mentor/settings")
async def mentor_get_settings(_mentor=Depends(require_mentor)):
    db = get_db()
    return {"ok": True, "settings": await _get_settings(db)}


@router.patch("/mentor/settings")
async def mentor_update_settings(body: PatchSettingsBody, _mentor=Depends(require_mentor)):
    db = get_db()
    current = await _get_settings(db)
    updates: dict[str, Any] = {"updatedAt": _now_iso()}
    if body.rolloutMode is not None:
        updates["rolloutMode"] = body.rolloutMode
    if body.testStudentIds is not None:
        cleaned_ids = [
            str(s).strip().upper() for s in body.testStudentIds if str(s).strip()
        ]
        if "UMP0000" not in cleaned_ids:
            cleaned_ids.insert(0, "UMP0000")
        updates["testStudentIds"] = list(dict.fromkeys(cleaned_ids))
    if body.defaultMaxParticipants is not None:
        updates["defaultMaxParticipants"] = int(body.defaultMaxParticipants)

    merged = {**current, **updates}
    await db[LIVE_QUIZ_SETTINGS].update_one(
        {"_id": "global"},
        {"$set": merged},
        upsert=True,
    )
    _SETTINGS_CACHE.clear()
    return {"ok": True, "settings": await _get_settings(db)}


def _decode_b64_pdf(raw_b64: str) -> bytes:
    b64 = raw_b64.strip()
    if "," in b64 and b64.lower().startswith("data:"):
        b64 = b64.split(",", 1)[1]
    try:
        data = base64.b64decode(b64, validate=False)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid base64 PDF payload.") from None
    if len(data) > PDF_MAX_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"Single-request PDFs must be under {PDF_MAX_BYTES // (1024 * 1024)} MB — larger PDFs upload chunked via /api/uploads.",
        )
    return data


async def _read_staged_pdf(staged_id: Optional[str]) -> Optional[bytes]:
    """Resolve a shared chunked-upload stagedId to PDF bytes (None when absent)."""
    if not staged_id:
        return None
    from routers.chunked_uploads import release_staged, resolve_staged

    data, _meta = await resolve_staged(staged_id)
    await release_staged(staged_id)
    if len(data) > PARSE_MAX_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"PDF parsing accepts up to {PARSE_MAX_BYTES // (1024 * 1024)} MB (processing limit). Try a lighter PDF export.",
        )
    return data


@router.post("/mentor/parse-pdf")
async def mentor_parse_pdf_json(
    request: Request,
    _mentor=Depends(require_mentor),
):
    """Parse a Questions MCQ PDF + optional separate Answer Key / Solutions PDF."""
    content_type = (request.headers.get("content-type") or "").lower()
    pdf_bytes: Optional[bytes] = None
    raw_text: Optional[str] = None
    answer_pdf_bytes: Optional[bytes] = None
    answer_raw_text: Optional[str] = None
    file_name = "daily-mcq.pdf"
    answer_file_name = ""
    default_marks = 1

    if "multipart/form-data" in content_type:
        form = await request.form()
        upload = form.get("file")
        if upload is not None and hasattr(upload, "read"):
            file_name = str(getattr(upload, "filename", "") or file_name)
            pdf_bytes = await upload.read()
            if len(pdf_bytes) > PDF_MAX_BYTES:
                raise HTTPException(status_code=413, detail=f"Questions PDF must be under {PDF_MAX_BYTES // (1024 * 1024)} MB.")
        ans_upload = form.get("answerFile")
        if ans_upload is not None and hasattr(ans_upload, "read"):
            answer_file_name = str(getattr(ans_upload, "filename", "") or "answer-key.pdf")
            answer_pdf_bytes = await ans_upload.read()
            if len(answer_pdf_bytes) > PDF_MAX_BYTES:
                raise HTTPException(status_code=413, detail=f"Answer Key PDF must be under {PDF_MAX_BYTES // (1024 * 1024)} MB.")
        raw_text_val = form.get("rawText")
        if raw_text_val:
            raw_text = str(raw_text_val)
        ans_raw_val = form.get("answerRawText")
        if ans_raw_val:
            answer_raw_text = str(ans_raw_val)
        dm_val = form.get("defaultMarks")
        if dm_val:
            try:
                default_marks = max(1, min(20, int(str(dm_val))))
            except ValueError:
                default_marks = 1
    else:
        payload = ParsePdfJsonBody(**(await request.json()))
        file_name = payload.fileName or file_name
        answer_file_name = payload.answerFileName or ""
        default_marks = payload.defaultMarks
        raw_text = payload.rawText
        answer_raw_text = payload.answerRawText
        pdf_bytes = await _read_staged_pdf(payload.pdfStagedId)
        if payload.pdfBase64:
            pdf_bytes = _decode_b64_pdf(payload.pdfBase64)
        answer_pdf_bytes = await _read_staged_pdf(payload.answerPdfStagedId)
        if payload.answerPdfBase64:
            answer_pdf_bytes = _decode_b64_pdf(payload.answerPdfBase64)

    if not pdf_bytes and not (raw_text and raw_text.strip()):
        raise HTTPException(status_code=400, detail="Upload a Questions PDF file or paste MCQ text.")

    try:
        result = await extract_daily_mcqs(
            pdf_bytes=pdf_bytes,
            raw_text=raw_text,
            answer_pdf_bytes=answer_pdf_bytes,
            answer_raw_text=answer_raw_text,
            default_marks=default_marks,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None

    return {"fileName": file_name, "answerFileName": answer_file_name, **result}


@router.post("/mentor/parse-answer-pdf")
async def mentor_parse_answer_pdf(
    request: Request,
    _mentor=Depends(require_mentor),
):
    """Parse a separate Answer Key / Solutions PDF (or text) and match it to already-extracted MCQs."""
    content_type = (request.headers.get("content-type") or "").lower()
    answer_pdf_bytes: Optional[bytes] = None
    answer_raw_text: Optional[str] = None
    answer_file_name = "answer-key.pdf"
    existing_questions: list[dict[str, Any]] = []

    if "multipart/form-data" in content_type:
        form = await request.form()
        upload = form.get("file") or form.get("answerFile")
        if upload is not None and hasattr(upload, "read"):
            answer_file_name = str(getattr(upload, "filename", "") or answer_file_name)
            answer_pdf_bytes = await upload.read()
            if len(answer_pdf_bytes) > PDF_MAX_BYTES:
                raise HTTPException(status_code=413, detail=f"Answer Key PDF must be under {PDF_MAX_BYTES // (1024 * 1024)} MB.")
        raw_text_val = form.get("rawText") or form.get("answerRawText")
        if raw_text_val:
            answer_raw_text = str(raw_text_val)
        q_json_val = form.get("questions")
        if q_json_val:
            try:
                parsed_q = json.loads(str(q_json_val))
                if isinstance(parsed_q, list):
                    existing_questions = [q for q in parsed_q if isinstance(q, dict)]
            except Exception:
                raise HTTPException(status_code=400, detail="Invalid questions JSON payload.") from None
    else:
        payload = ParseAnswerPdfJsonBody(**(await request.json()))
        answer_file_name = payload.fileName or answer_file_name
        answer_raw_text = payload.rawText
        existing_questions = [q for q in payload.questions if isinstance(q, dict)]
        answer_pdf_bytes = await _read_staged_pdf(payload.pdfStagedId)
        if payload.pdfBase64:
            answer_pdf_bytes = _decode_b64_pdf(payload.pdfBase64)

    if not existing_questions:
        raise HTTPException(
            status_code=400,
            detail="Please upload the Questions PDF first so Answer Keys can be matched to each MCQ.",
        )
    if not answer_pdf_bytes and not (answer_raw_text and answer_raw_text.strip()):
        raise HTTPException(status_code=400, detail="Upload an Answer Key / Solutions PDF or paste answer text.")

    try:
        result = await apply_answer_key_pdf_to_questions(
            existing_questions=existing_questions,
            answer_pdf_bytes=answer_pdf_bytes,
            answer_raw_text=answer_raw_text,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None

    return {"answerFileName": answer_file_name, **result}


@router.get("/mentor/quizzes")
async def mentor_list_quizzes(_mentor=Depends(require_mentor)):
    db = get_db()
    now_ms = _now_ms()
    cfg = await _get_settings(db)
    quizzes = (
        await db[LIVE_QUIZZES]
        .find({}, {"_id": 0})
        .sort("windowStartEpoch", -1)
        .limit(100)
        .to_list(length=100)
    )
    items: list[dict[str, Any]] = []
    for q in quizzes:
        qid = q["quizId"]
        attempts = await db[LIVE_QUIZ_ATTEMPTS].find(
            {"quizId": qid},
            {"_id": 0, "status": 1, "score": 1, "isTestStudent": 1, "studentId": 1},
        ).to_list(length=1000)
        real_attempts = [a for a in attempts if not a.get("isTestStudent")]
        test_attempts = [a for a in attempts if a.get("isTestStudent")]
        submitted_real = [a for a in real_attempts if a.get("status") == "submitted"]
        scores = [int(a.get("score") or 0) for a in submitted_real]
        summary = dict(q)
        summary["questionCount"] = len(q.get("questions") or [])
        summary.pop("questions", None)
        summary["phase"] = _quiz_phase(q, now_ms)
        summary["joinedCount"] = len(real_attempts)
        summary["submittedCount"] = len(submitted_real)
        summary["testAttemptCount"] = len(test_attempts)
        summary["ump0000Attempted"] = any(
            str(a.get("studentId") or "").upper() == "UMP0000" for a in attempts
        )
        summary["avgScore"] = round(sum(scores) / len(scores), 1) if scores else 0
        summary["topScore"] = max(scores) if scores else 0
        items.append(summary)

    return {"ok": True, "serverNow": now_ms, "settings": cfg, "quizzes": items}


@router.get("/mentor/quizzes/{quizId}")
async def mentor_get_quiz(quizId: str, _mentor=Depends(require_mentor)):
    db = get_db()
    quiz = await db[LIVE_QUIZZES].find_one({"quizId": quizId}, {"_id": 0})
    if not quiz:
        raise HTTPException(status_code=404, detail="Live Quiz not found.")
    quiz["phase"] = _quiz_phase(quiz, _now_ms())
    quiz["questionCount"] = len(quiz.get("questions") or [])
    return {"ok": True, "quiz": quiz}


@router.post("/mentor/quizzes")
async def mentor_create_quiz(body: CreateLiveQuizBody, mentor=Depends(require_mentor)):
    db = get_db()
    group = _normalize_group(body.group)
    start_ms = _parse_iso_to_epoch_ms(body.windowStart)
    require_keys = body.status == "published"
    questions, total_marks = _sanitize_questions_for_save(body.questions, require_keys=require_keys)

    q_timer_sec = max(0, int(body.questionTimeSeconds or 0))
    total_q_sec = _compute_total_question_seconds(questions, q_timer_sec)
    lobby_min = max(0, min(120, int(body.lobbyMinutes if body.lobbyMinutes is not None else 5)))
    ans_release_mode = _answer_release_mode({"answerReleaseMode": body.answerReleaseMode})

    if total_q_sec > 0:
        min_needed_dur = max(1, (total_q_sec + 59) // 60)
        if body.durationMinutes is None:
            dur_min = min(240, min_needed_dur)
        else:
            dur_min = int(body.durationMinutes)
            if dur_min < min_needed_dur:
                dur_min = min(240, min_needed_dur)
            elif dur_min == 30 and min_needed_dur < 30 and not (body.windowEnd and body.windowEnd.strip()):
                dur_min = min(240, min_needed_dur)
    else:
        dur_min = int(body.durationMinutes) if body.durationMinutes is not None else 30

    default_span_ms = (
        max(dur_min * 60_000, total_q_sec * 1000 + 60_000)
        if total_q_sec > 0
        else dur_min * 60_000
    )
    end_ms = (
        _parse_iso_to_epoch_ms(body.windowEnd)
        if body.windowEnd and body.windowEnd.strip()
        else start_ms + default_span_ms
    )
    if end_ms <= start_ms:
        end_ms = start_ms + default_span_ms

    now_iso = _now_iso()
    quiz_id = f"LQ-{datetime.fromtimestamp(start_ms / 1000, tz=IST).strftime('%Y%m%d')}-{secrets.token_hex(3).upper()}"
    doc = {
        "quizId": quiz_id,
        "title": body.title.strip(),
        "group": group,
        "exclusiveGroup": bool(body.exclusiveGroup),
        "subject": (body.subject or "Mixed / Daily MCQ").strip(),
        "windowStart": _epoch_ms_to_ist_iso(start_ms),
        "windowEnd": _epoch_ms_to_ist_iso(end_ms),
        "windowStartEpoch": start_ms,
        "windowEndEpoch": end_ms,
        "durationMinutes": dur_min,
        "questionTimeSeconds": q_timer_sec,
        "totalQuestionSeconds": total_q_sec,
        "lobbyMinutes": lobby_min,
        "answerReleaseMode": ans_release_mode,
        "maxParticipants": int(body.maxParticipants or DEFAULT_MAX_PARTICIPANTS),
        "visibility": body.visibility,
        "status": body.status,
        "sourceFileName": (body.sourceFileName or "").strip(),
        "questions": questions,
        "questionCount": len(questions),
        "totalMarks": total_marks,
        "createdAt": now_iso,
        "updatedAt": now_iso,
        "createdBy": str((mentor or {}).get("sub") or "mentor"),
    }
    await db[LIVE_QUIZZES].insert_one(dict(doc))
    invalidate_live_quiz_caches(quiz_id)
    doc["phase"] = _quiz_phase(doc, _now_ms())
    doc["solutionUnlockAt"] = _solution_unlock_epoch(doc)
    return {"ok": True, "quiz": doc}


@router.patch("/mentor/quizzes/{quizId}")
async def mentor_patch_quiz(
    quizId: str, body: PatchLiveQuizBody, _mentor=Depends(require_mentor)
):
    db = get_db()
    existing = await db[LIVE_QUIZZES].find_one({"quizId": quizId}, {"_id": 0})
    if not existing:
        raise HTTPException(status_code=404, detail="Live Quiz not found.")

    updates: dict[str, Any] = {"updatedAt": _now_iso()}
    if body.title is not None:
        updates["title"] = body.title.strip()
    if body.group is not None:
        updates["group"] = _normalize_group(body.group)
    if body.exclusiveGroup is not None:
        updates["exclusiveGroup"] = bool(body.exclusiveGroup)
    if body.subject is not None:
        updates["subject"] = body.subject.strip() or "Mixed / Daily MCQ"
    if body.maxParticipants is not None:
        updates["maxParticipants"] = int(body.maxParticipants)
    if body.visibility is not None:
        updates["visibility"] = body.visibility
    if body.lobbyMinutes is not None:
        updates["lobbyMinutes"] = max(0, min(120, int(body.lobbyMinutes)))
    if body.answerReleaseMode is not None:
        updates["answerReleaseMode"] = _answer_release_mode(
            {"answerReleaseMode": body.answerReleaseMode}
        )

    eff_questions = existing.get("questions") or []
    if body.questions is not None:
        require_keys = existing.get("status") == "published"
        questions, total_marks = _sanitize_questions_for_save(
            body.questions, require_keys=require_keys
        )
        updates["questions"] = questions
        updates["questionCount"] = len(questions)
        updates["totalMarks"] = total_marks
        eff_questions = questions

    q_timer_sec = (
        max(0, int(body.questionTimeSeconds))
        if body.questionTimeSeconds is not None
        else max(0, int(existing.get("questionTimeSeconds") or 0))
    )
    if body.questionTimeSeconds is not None:
        updates["questionTimeSeconds"] = q_timer_sec

    total_q_sec = _compute_total_question_seconds(eff_questions, q_timer_sec)
    updates["totalQuestionSeconds"] = total_q_sec

    start_ms = (
        _parse_iso_to_epoch_ms(body.windowStart)
        if body.windowStart is not None
        else int(existing["windowStartEpoch"])
    )
    dur_min = (
        int(body.durationMinutes)
        if body.durationMinutes is not None
        else int(existing.get("durationMinutes") or 30)
    )
    if total_q_sec > 0:
        min_needed_dur = max(1, (total_q_sec + 59) // 60)
        if dur_min < min_needed_dur:
            dur_min = min(240, min_needed_dur)
        elif (
            body.questionTimeSeconds is not None
            and body.durationMinutes is None
            and min_needed_dur < dur_min
        ):
            dur_min = min(240, min_needed_dur)

    default_span_ms = (
        max(dur_min * 60_000, total_q_sec * 1000 + 60_000)
        if total_q_sec > 0
        else dur_min * 60_000
    )
    if body.windowEnd is not None and body.windowEnd.strip():
        end_ms = _parse_iso_to_epoch_ms(body.windowEnd)
    elif (
        body.windowStart is not None
        or body.durationMinutes is not None
        or body.questionTimeSeconds is not None
        or body.questions is not None
    ):
        end_ms = start_ms + default_span_ms
    else:
        end_ms = int(existing["windowEndEpoch"])
    if end_ms <= start_ms:
        end_ms = start_ms + default_span_ms

    updates["windowStart"] = _epoch_ms_to_ist_iso(start_ms)
    updates["windowEnd"] = _epoch_ms_to_ist_iso(end_ms)
    updates["windowStartEpoch"] = start_ms
    updates["windowEndEpoch"] = end_ms
    updates["durationMinutes"] = dur_min

    await db[LIVE_QUIZZES].update_one({"quizId": quizId}, {"$set": updates})
    invalidate_live_quiz_caches(quizId)
    updated = await db[LIVE_QUIZZES].find_one({"quizId": quizId}, {"_id": 0})
    updated["phase"] = _quiz_phase(updated, _now_ms())
    updated["solutionUnlockAt"] = _solution_unlock_epoch(updated)
    return {"ok": True, "quiz": updated}


@router.post("/mentor/quizzes/{quizId}/publish")
async def mentor_publish_quiz(
    quizId: str, body: PublishQuizBody, _mentor=Depends(require_mentor)
):
    db = get_db()
    quiz = await db[LIVE_QUIZZES].find_one({"quizId": quizId}, {"_id": 0})
    if not quiz:
        raise HTTPException(status_code=404, detail="Live Quiz not found.")

    if body.publish:
        # Validate every question has a valid correctOptionId before going live
        q_models = [QuizQuestionModel(**q) for q in (quiz.get("questions") or [])]
        if not q_models:
            raise HTTPException(status_code=400, detail="Add at least one question before publishing.")
        questions, total_marks = _sanitize_questions_for_save(q_models, require_keys=True)
        q_timer_sec = max(0, int(quiz.get("questionTimeSeconds") or 0))
        total_q_sec = _compute_total_question_seconds(questions, q_timer_sec)
        new_status = "published"
        await db[LIVE_QUIZZES].update_one(
            {"quizId": quizId},
            {
                "$set": {
                    "status": new_status,
                    "questions": questions,
                    "questionCount": len(questions),
                    "totalQuestionSeconds": total_q_sec,
                    "totalMarks": total_marks,
                    "updatedAt": _now_iso(),
                }
            },
        )
        cfg = await _get_settings(db)
        eff_live_all = cfg.get("rolloutMode") == "all" and quiz.get("visibility") != "ump0000_only"
        if body.sendNotification and eff_live_all:
            try:
                start_label = datetime.fromtimestamp(
                    int(quiz["windowStartEpoch"]) / 1000.0, tz=IST
                ).strftime("%I:%M %p")
                lobby_min = _lobby_minutes(quiz)
                lobby_note = (
                    f"Lobby opens {lobby_min} min{'s' if lobby_min != 1 else ''} before start."
                    if lobby_min > 0
                    else "Starts right at scheduled time."
                )
                push_service.spawn(
                    push_service.push_to_all(
                        f"⚡ Daily Live Quiz: {quiz['title']}",
                        f"Starts at {start_label} IST ({quiz['group']}). {lobby_note}",
                        link="livequiz",
                        tag=f"livequiz-{quizId}",
                        batch="All Batches",
                        group=quiz.get("group") or "Both Groups",
                    )
                )
            except Exception:
                pass
    else:
        await db[LIVE_QUIZZES].update_one(
            {"quizId": quizId},
            {"$set": {"status": "draft", "updatedAt": _now_iso()}},
        )

    invalidate_live_quiz_caches(quizId)
    updated = await db[LIVE_QUIZZES].find_one({"quizId": quizId}, {"_id": 0})
    updated["phase"] = _quiz_phase(updated, _now_ms())
    return {"ok": True, "quiz": updated}


@router.post("/mentor/quizzes/{quizId}/reset-test-student")
async def mentor_reset_test_student(
    quizId: str,
    studentId: str = Query(default="UMP0000"),
    _mentor=Depends(require_mentor),
):
    """Reset UMP0000's attempt on a quiz so the mentor can re-test on APK & Webapp."""
    sid = str(studentId or "UMP0000").strip().upper()
    db = get_db()
    cfg = await _get_settings(db)
    allowed = {str(x).strip().upper() for x in (cfg.get("testStudentIds") or ["UMP0000"])} | {"UMP0000"}
    if sid not in allowed:
        raise HTTPException(status_code=400, detail="Only test student accounts (e.g. UMP0000) can be reset.")
    res = await db[LIVE_QUIZ_ATTEMPTS].delete_many({"quizId": quizId, "studentId": sid})
    invalidate_live_quiz_caches(quizId)
    return {"ok": True, "quizId": quizId, "studentId": sid, "deletedCount": int(res.deleted_count)}


@router.get("/mentor/quizzes/{quizId}/results")
async def mentor_quiz_results(quizId: str, _mentor=Depends(require_mentor)):
    db = get_db()
    quiz = await db[LIVE_QUIZZES].find_one({"quizId": quizId}, {"_id": 0})
    if not quiz:
        raise HTTPException(status_code=404, detail="Live Quiz not found.")

    attempts = await db[LIVE_QUIZ_ATTEMPTS].find({"quizId": quizId}, {"_id": 0}).to_list(length=1000)
    submitted = [a for a in attempts if a.get("status") == "submitted"]
    joined_only = [a for a in attempts if a.get("status") != "submitted"]

    submitted.sort(
        key=lambda r: (
            -int(r.get("score") or 0),
            int(r.get("timeSeconds") or 0),
            int(r.get("submittedAtEpoch") or 0),
            str(r.get("studentId") or ""),
        )
    )

    leaderboard: list[dict[str, Any]] = []
    for rank_idx, row in enumerate(submitted, start=1):
        total = int(row.get("totalMarks") or quiz.get("totalMarks") or 1)
        score = int(row.get("score") or 0)
        leaderboard.append(
            {
                "rank": rank_idx,
                "studentId": row["studentId"],
                "name": row.get("studentName") or row["studentId"],
                "batch": row.get("batch") or "",
                "group": row.get("group") or "",
                "isTestStudent": bool(row.get("isTestStudent")),
                "status": "submitted",
                "score": score,
                "total": total,
                "accuracy": round((score / total) * 100) if total else 0,
                "correctCount": int(row.get("correctCount") or 0),
                "wrongCount": int(row.get("wrongCount") or 0),
                "skippedCount": int(row.get("skippedCount") or 0),
                "timeSeconds": int(row.get("timeSeconds") or 0),
                "autoSubmitted": bool(row.get("autoSubmitted")),
                "submittedAt": row.get("submittedAt") or "",
            }
        )

    for row in joined_only:
        leaderboard.append(
            {
                "rank": None,
                "studentId": row["studentId"],
                "name": row.get("studentName") or row["studentId"],
                "batch": row.get("batch") or "",
                "group": row.get("group") or "",
                "isTestStudent": bool(row.get("isTestStudent")),
                "status": "in_progress",
                "score": None,
                "total": int(quiz.get("totalMarks") or 0),
                "accuracy": None,
                "correctCount": 0,
                "wrongCount": 0,
                "skippedCount": 0,
                "timeSeconds": 0,
                "autoSubmitted": False,
                "submittedAt": "",
            }
        )

    # Per-question accuracy breakdown for mentor review
    question_stats: list[dict[str, Any]] = []
    sub_count = len(submitted)
    for idx, q in enumerate(quiz.get("questions") or [], start=1):
        qid = q["id"]
        correct_opt = q.get("correctOptionId") or ""
        counts_by_opt = {o["id"]: 0 for o in (q.get("options") or [])}
        correct_hits = 0
        skipped_hits = 0
        for sub in submitted:
            picked = str((sub.get("answers") or {}).get(qid) or "").strip().upper()
            if not picked:
                skipped_hits += 1
            else:
                counts_by_opt[picked] = counts_by_opt.get(picked, 0) + 1
                if picked == correct_opt:
                    correct_hits += 1
        question_stats.append(
            {
                "id": qid,
                "number": idx,
                "prompt": q["prompt"],
                "correctOptionId": correct_opt,
                "marks": int(q.get("marks") or 1),
                "correctCount": correct_hits,
                "skippedCount": skipped_hits,
                "accuracyPct": round((correct_hits / sub_count) * 100) if sub_count else 0,
                "optionCounts": counts_by_opt,
            }
        )

    quiz_meta = {k: v for k, v in quiz.items() if k != "questions"}
    quiz_meta["phase"] = _quiz_phase(quiz, _now_ms())
    quiz_meta["questionCount"] = len(quiz.get("questions") or [])

    return {
        "ok": True,
        "quiz": quiz_meta,
        "summary": {
            "joinedCount": len([a for a in attempts if not a.get("isTestStudent")]),
            "submittedCount": len([a for a in submitted if not a.get("isTestStudent")]),
            "testStudentCount": len([a for a in attempts if a.get("isTestStudent")]),
            "maxParticipants": int(quiz.get("maxParticipants") or DEFAULT_MAX_PARTICIPANTS),
        },
        "rows": leaderboard,
        "questionStats": question_stats,
    }


@router.delete("/mentor/quizzes/{quizId}")
async def mentor_delete_quiz(quizId: str, _mentor=Depends(require_mentor)):
    db = get_db()
    res = await db[LIVE_QUIZZES].delete_one({"quizId": quizId})
    if not res.deleted_count:
        raise HTTPException(status_code=404, detail="Live Quiz not found.")
    await db[LIVE_QUIZ_ATTEMPTS].delete_many({"quizId": quizId})
    invalidate_live_quiz_caches(quizId)
    return {"ok": True, "deleted": quizId}


# ══════════════════════════════════════════════════════════════════════════════
# STUDENT ENDPOINTS (300-concurrent-student ready + UMP0000 rollout gate)
# ══════════════════════════════════════════════════════════════════════════════
def _quiz_visible_to_student(
    quiz: dict[str, Any],
    student_id: str,
    account: dict[str, Any],
    cfg: dict[str, Any],
) -> tuple[bool, bool]:
    """Return `(feature_enabled_for_student, quiz_visible_to_student)`."""
    is_tester = _is_test_student(student_id, account, cfg)
    global_mode = cfg.get("rolloutMode") or "ump0000_only"
    feature_enabled = is_tester or (global_mode == "all")
    if not feature_enabled:
        return False, False
    if quiz.get("status") != "published":
        return True, False
    q_vis = quiz.get("visibility") or "follow_global"
    if q_vis == "ump0000_only" and not is_tester:
        return True, False
    if not _quiz_applies_to_student_group(quiz, account.get("group"), is_tester):
        return True, False
    return True, True


@router.post("/student/list")
async def student_list_quizzes(
    request: Request,
    body: Optional[StudentAuthPayload] = None,
):
    payload = body or StudentAuthPayload()
    sid, account, lq_token = await _authenticate_live_quiz_student(
        request, payload.studentId, payload.password, payload.liveQuizToken
    )
    db = get_db()
    now_ms = _now_ms()
    cfg = await _get_settings(db)
    is_tester = _is_test_student(sid, account, cfg)
    feature_enabled = is_tester or (cfg.get("rolloutMode") == "all")

    if not feature_enabled:
        return {
            "ok": True,
            "enabled": False,
            "rolloutMode": cfg.get("rolloutMode"),
            "serverNow": now_ms,
            "liveQuizToken": lq_token,
            "activeQuiz": None,
            "quizzes": [],
        }

    published = (
        await db[LIVE_QUIZZES]
        .find({"status": "published"}, {"_id": 0, "questions": 0})
        .sort("windowStartEpoch", -1)
        .limit(30)
        .to_list(length=30)
    )

    visible_quizzes = [
        q for q in published if _quiz_visible_to_student(q, sid, account, cfg)[1]
    ]
    quiz_ids = [q["quizId"] for q in visible_quizzes]
    my_attempts_docs = (
        await db[LIVE_QUIZ_ATTEMPTS]
        .find({"studentId": sid, "quizId": {"$in": quiz_ids}}, {"_id": 0})
        .to_list(length=50)
        if quiz_ids
        else []
    )
    attempts_by_qid = {a["quizId"]: a for a in my_attempts_docs}

    serialized: list[dict[str, Any]] = []
    for q in visible_quizzes:
        qid = q["quizId"]
        phase = _quiz_phase(q, now_ms)
        my_att = attempts_by_qid.get(qid)
        join_cnt = await _cached_join_count(db, qid)
        lobby_min = _lobby_minutes(q)
        start_epoch = int(q["windowStartEpoch"])
        item = {
            "testId": qid,
            "quizId": qid,
            "title": q.get("title") or "Daily Live Quiz",
            "group": q.get("group") or "Both Groups",
            "subject": q.get("subject") or "Mixed / Daily MCQ",
            "windowStart": q["windowStart"],
            "windowEnd": q["windowEnd"],
            "windowStartEpoch": start_epoch,
            "windowEndEpoch": int(q["windowEndEpoch"]),
            "lobbyMinutes": lobby_min,
            "lobbyOpenEpoch": start_epoch - lobby_min * 60_000,
            "answerReleaseMode": _answer_release_mode(q),
            "durationMinutes": int(q.get("durationMinutes") or 30),
            "questionTimeSeconds": max(0, int(q.get("questionTimeSeconds") or 0)),
            "totalQuestionSeconds": _quiz_total_question_seconds(q),
            "questionCount": int(q.get("questionCount") or 0),
            "totalMarks": int(q.get("totalMarks") or q.get("questionCount") or 0),
            "maxParticipants": int(q.get("maxParticipants") or DEFAULT_MAX_PARTICIPANTS),
            "joiningCount": join_cnt,
            "phase": phase,
            "serverNow": now_ms,
            "attempted": bool(my_att and my_att.get("status") == "submitted"),
            "joined": bool(my_att is not None),
            "myScore": int(my_att["score"]) if my_att and my_att.get("status") == "submitted" else None,
            "solutionUnlockAt": _solution_unlock_epoch(q, my_att),
        }
        serialized.append(item)

    # Pick primary hero quiz for Home banner: live > lobby > upcoming > most recent ended
    priority = {"live": 0, "lobby": 1, "upcoming": 2, "ended": 3}
    hero_candidates = sorted(
        serialized,
        key=lambda x: (
            priority.get(x["phase"], 9),
            abs(int(x["windowStartEpoch"]) - now_ms),
        ),
    )
    active_quiz = hero_candidates[0] if hero_candidates else None

    return {
        "ok": True,
        "enabled": True,
        "isTestStudent": is_tester,
        "rolloutMode": cfg.get("rolloutMode"),
        "serverNow": now_ms,
        "liveQuizToken": lq_token,
        "activeQuiz": active_quiz,
        "quizzes": serialized,
    }


async def _ensure_attempt_seat(
    db,
    quiz: dict[str, Any],
    sid: str,
    account: dict[str, Any],
    is_tester: bool,
    now_ms: int,
    mark_started: bool = False,
) -> dict[str, Any]:
    """Idempotently reserve one of the `maxParticipants` (300) seats for this student."""
    qid = quiz["quizId"]
    existing = await db[LIVE_QUIZ_ATTEMPTS].find_one({"quizId": qid, "studentId": sid}, {"_id": 0})
    if existing:
        if mark_started and not existing.get("startedAtEpoch"):
            await db[LIVE_QUIZ_ATTEMPTS].update_one(
                {"quizId": qid, "studentId": sid},
                {"$set": {"startedAtEpoch": now_ms, "startedAt": _now_iso()}},
            )
            existing["startedAtEpoch"] = now_ms
        return existing

    max_p = int(quiz.get("maxParticipants") or DEFAULT_MAX_PARTICIPANTS)
    if not is_tester:
        current_real = await db[LIVE_QUIZ_ATTEMPTS].count_documents(
            {"quizId": qid, "isTestStudent": {"$ne": True}}
        )
        if current_real >= max_p:
            raise HTTPException(
                status_code=409,
                detail=f"Quiz room is full ({max_p}/{max_p} participants).",
            )

    doc = {
        "quizId": qid,
        "studentId": sid,
        "studentName": str(account.get("studentName") or sid).strip(),
        "batch": str(account.get("batch") or "").strip(),
        "group": str(account.get("group") or "").strip(),
        "isTestStudent": bool(is_tester),
        "status": "joined",
        "joinedAt": _now_iso(),
        "joinedAtEpoch": now_ms,
        "startedAt": _now_iso() if mark_started else "",
        "startedAtEpoch": now_ms if mark_started else 0,
        "answers": {},
        "score": 0,
        "totalMarks": int(quiz.get("totalMarks") or len(quiz.get("questions") or [])),
    }
    try:
        await db[LIVE_QUIZ_ATTEMPTS].insert_one(dict(doc))
    except DuplicateKeyError:
        existing = await db[LIVE_QUIZ_ATTEMPTS].find_one({"quizId": qid, "studentId": sid}, {"_id": 0})
        if existing:
            return existing
    if not is_tester:
        _JOIN_COUNT_CACHE[qid] = (time.monotonic() + 2.0, int(current_real) + 1)
    return doc


@router.post("/student/join")
async def student_join_lobby(request: Request, body: StudentQuizRequest):
    sid, account, lq_token = await _authenticate_live_quiz_student(
        request, body.studentId, body.password, body.liveQuizToken
    )
    db = get_db()
    now_ms = _now_ms()
    cfg = await _get_settings(db)
    quiz = await _get_quiz_cached(db, body.testId)
    if not quiz:
        raise HTTPException(status_code=404, detail="Live Quiz not found.")

    _, visible = _quiz_visible_to_student(quiz, sid, account, cfg)
    if not visible:
        raise HTTPException(status_code=403, detail="This Live Quiz is not available for your account.")

    start_ms = int(quiz["windowStartEpoch"])
    end_ms = int(quiz["windowEndEpoch"])
    lobby_min = _lobby_minutes(quiz)
    lobby_ms = lobby_min * 60_000
    if now_ms < start_ms - lobby_ms:
        if lobby_min <= 0:
            raise HTTPException(
                status_code=409,
                detail="This quiz starts directly at the scheduled start time (no pre-quiz lobby).",
            )
        unit = "minute" if lobby_min == 1 else "minutes"
        raise HTTPException(
            status_code=409,
            detail=f"Lobby opens {lobby_min} {unit} before the quiz starts.",
        )
    if now_ms > end_ms:
        raise HTTPException(status_code=409, detail="This Live Quiz window has closed.")

    is_tester = _is_test_student(sid, account, cfg)
    att = await _ensure_attempt_seat(db, quiz, sid, account, is_tester, now_ms, mark_started=False)
    join_cnt = await _cached_join_count(db, quiz["quizId"], force=False)

    return {
        "ok": True,
        "quizId": quiz["quizId"],
        "testId": quiz["quizId"],
        "serverNow": now_ms,
        "liveQuizToken": lq_token,
        "joiningCount": join_cnt,
        "maxParticipants": int(quiz.get("maxParticipants") or DEFAULT_MAX_PARTICIPANTS),
        "alreadySubmitted": att.get("status") == "submitted",
        "windowStart": quiz["windowStart"],
        "windowEnd": quiz["windowEnd"],
        "windowStartEpoch": start_ms,
        "windowEndEpoch": end_ms,
        "lobbyMinutes": lobby_min,
        "lobbyOpenEpoch": start_ms - lobby_ms,
        "answerReleaseMode": _answer_release_mode(quiz),
        "durationMinutes": int(quiz.get("durationMinutes") or 30),
        "questionTimeSeconds": max(0, int(quiz.get("questionTimeSeconds") or 0)),
        "totalQuestionSeconds": _quiz_total_question_seconds(quiz),
        "solutionUnlockAt": _solution_unlock_epoch(quiz, att),
    }


@router.post("/student/paper")
async def student_fetch_paper(request: Request, body: StudentQuizRequest):
    sid, account, lq_token = await _authenticate_live_quiz_student(
        request, body.studentId, body.password, body.liveQuizToken
    )
    db = get_db()
    now_ms = _now_ms()
    cfg = await _get_settings(db)
    quiz = await _get_quiz_cached(db, body.testId)
    if not quiz:
        raise HTTPException(status_code=404, detail="Live Quiz not found.")

    _, visible = _quiz_visible_to_student(quiz, sid, account, cfg)
    if not visible:
        raise HTTPException(status_code=403, detail="This Live Quiz is not available for your account.")

    start_ms = int(quiz["windowStartEpoch"])
    end_ms = int(quiz["windowEndEpoch"])
    if now_ms < start_ms:
        raise HTTPException(status_code=409, detail="Quiz has not started yet. Please wait for the countdown.")
    if now_ms > end_ms:
        raise HTTPException(status_code=409, detail="Quiz window has ended.")

    is_tester = _is_test_student(sid, account, cfg)
    att = await _ensure_attempt_seat(db, quiz, sid, account, is_tester, now_ms, mark_started=True)
    if att.get("status") == "submitted":
        raise HTTPException(status_code=409, detail="You have already submitted this quiz.")

    paper = dict(_sanitized_student_paper(quiz))
    paper["serverNow"] = now_ms
    paper["liveQuizToken"] = lq_token
    return paper


@router.post("/student/submit")
async def student_submit_quiz(request: Request, body: StudentSubmitRequest):
    sid, account, lq_token = await _authenticate_live_quiz_student(
        request, body.studentId, body.password, body.liveQuizToken
    )
    db = get_db()
    now_ms = _now_ms()
    cfg = await _get_settings(db)
    quiz = await _get_quiz_cached(db, body.testId)
    if not quiz:
        raise HTTPException(status_code=404, detail="Live Quiz not found.")

    _, visible = _quiz_visible_to_student(quiz, sid, account, cfg)
    if not visible:
        raise HTTPException(status_code=403, detail="This Live Quiz is not available for your account.")

    start_ms = int(quiz["windowStartEpoch"])
    end_ms = int(quiz["windowEndEpoch"])
    if now_ms < start_ms:
        raise HTTPException(status_code=409, detail="Quiz has not started yet.")
    if now_ms > end_ms + SUBMIT_GRACE_MS:
        raise HTTPException(status_code=409, detail="Submission window has closed.")

    is_tester = _is_test_student(sid, account, cfg)
    att = await _ensure_attempt_seat(db, quiz, sid, account, is_tester, now_ms, mark_started=True)
    if att.get("status") == "submitted":
        return {
            "ok": True,
            "alreadySubmitted": True,
            "score": int(att.get("score") or 0),
            "total": int(att.get("totalMarks") or 0),
            "timeSeconds": int(att.get("timeSeconds") or 0),
            "liveQuizToken": lq_token,
        }

    # ICAI MCQ Grading: +marks for correct, 0 negative marking
    clean_answers: dict[str, str] = {}
    score = 0
    total_marks = 0
    correct_cnt = 0
    wrong_cnt = 0
    skipped_cnt = 0

    for q in quiz.get("questions") or []:
        qid = q["id"]
        marks = int(q.get("marks") or 1)
        total_marks += marks
        valid_ids = {o["id"] for o in (q.get("options") or [])}
        raw_pick = str((body.answers or {}).get(qid) or "").strip().upper()
        picked = raw_pick if raw_pick in valid_ids else ""
        if picked:
            clean_answers[qid] = picked
            if picked == q.get("correctOptionId"):
                score += marks
                correct_cnt += 1
            else:
                wrong_cnt += 1
        else:
            skipped_cnt += 1

    # Server-measured completion time from windowStart (fair across staggered/late joins)
    dur_max_s = int(quiz.get("durationMinutes") or 30) * 60
    elapsed_s = max(1, int(round((min(now_ms, end_ms) - start_ms) / 1000.0)))
    time_seconds = min(dur_max_s, elapsed_s)

    now_iso = _now_iso()
    await db[LIVE_QUIZ_ATTEMPTS].update_one(
        {"quizId": quiz["quizId"], "studentId": sid},
        {
            "$set": {
                "status": "submitted",
                "answers": clean_answers,
                "score": score,
                "totalMarks": total_marks,
                "correctCount": correct_cnt,
                "wrongCount": wrong_cnt,
                "skippedCount": skipped_cnt,
                "timeSeconds": time_seconds,
                "autoSubmitted": bool(body.autoSubmitted),
                "submittedAt": now_iso,
                "submittedAtEpoch": now_ms,
            }
        },
    )
    invalidate_attempt_caches(quiz["quizId"])

    # Mirror into analytics / MCQ scores for real students concurrently (never pollute with UMP0000 dry runs)
    if not is_tester:
        await asyncio.gather(
            db[ANALYTICS_TEST_HISTORY].update_one(
                {"studentId": sid, "testId": quiz["quizId"]},
                {
                    "$set": {
                        "studentId": sid,
                        "studentName": str(account.get("studentName") or sid),
                        "batch": str(account.get("batch") or ""),
                        "group": str(account.get("group") or ""),
                        "testId": quiz["quizId"],
                        "title": quiz.get("title") or "Daily Live Quiz",
                        "subject": quiz.get("subject") or "Mixed / Daily MCQ",
                        "kind": "live-quiz",
                        "score": score,
                        "total": total_marks,
                        "durationSeconds": time_seconds,
                        "completedAt": now_iso,
                    }
                },
                upsert=True,
            ),
            db[STUDENT_MCQ_ATTEMPTS].update_one(
                {"studentId": sid, "kind": "live-quiz", "attemptId": quiz["quizId"]},
                {
                    "$set": {
                        "studentId": sid,
                        "kind": "live-quiz",
                        "attemptId": quiz["quizId"],
                        "title": quiz.get("title") or "Daily Live Quiz",
                        "subject": quiz.get("subject") or "Mixed / Daily MCQ",
                        "score": score,
                        "total": total_marks,
                        "durationSeconds": time_seconds,
                        "completedAt": now_iso,
                    }
                },
                upsert=True,
            ),
            return_exceptions=True,
        )

    submitted_att_view = {
        **att,
        "status": "submitted",
        "submittedAtEpoch": now_ms,
    }
    return {
        "ok": True,
        "alreadySubmitted": False,
        "score": score,
        "total": total_marks,
        "correctCount": correct_cnt,
        "wrongCount": wrong_cnt,
        "skippedCount": skipped_cnt,
        "timeSeconds": time_seconds,
        "answerReleaseMode": _answer_release_mode(quiz),
        "solutionUnlockAt": _solution_unlock_epoch(quiz, submitted_att_view),
        "liveQuizToken": lq_token,
    }


@router.post("/student/result")
async def student_quiz_result(request: Request, body: StudentQuizRequest):
    sid, account, lq_token = await _authenticate_live_quiz_student(
        request, body.studentId, body.password, body.liveQuizToken
    )
    db = get_db()
    cfg = await _get_settings(db)
    quiz = await _get_quiz_cached(db, body.testId)
    if not quiz:
        raise HTTPException(status_code=404, detail="Live Quiz not found.")

    my_att = await db[LIVE_QUIZ_ATTEMPTS].find_one(
        {"quizId": body.testId, "studentId": sid, "status": "submitted"},
        {"_id": 0},
    )
    if not my_att:
        raise HTTPException(status_code=404, detail="Submit the quiz first to view the leaderboard.")

    is_tester = _is_test_student(sid, account, cfg)
    # Real students only see real student rows; UMP0000 sees test rows too so mentor can verify podium UI
    rows_docs = await _sorted_submitted_rows(db, body.testId, include_test_students=is_tester)

    total_marks = int(quiz.get("totalMarks") or my_att.get("totalMarks") or 1)
    my_rank = 1
    out_rows: list[dict[str, Any]] = []
    for idx, r in enumerate(rows_docs, start=1):
        is_me = r["studentId"] == sid
        if is_me:
            my_rank = idx
        out_rows.append(
            {
                "studentId": r["studentId"],
                "name": r.get("studentName") or r["studentId"],
                "score": int(r.get("score") or 0),
                "total": int(r.get("totalMarks") or total_marks),
                "timeSeconds": int(r.get("timeSeconds") or 0),
                "isMe": is_me,
            }
        )

    return {
        "testId": quiz["quizId"],
        "title": quiz.get("title") or "Daily Live Quiz",
        "group": quiz.get("group") or "Both Groups",
        "score": int(my_att.get("score") or 0),
        "total": total_marks,
        "rank": my_rank,
        "participants": len(out_rows),
        "timeSeconds": int(my_att.get("timeSeconds") or 0),
        "answerReleaseMode": _answer_release_mode(quiz),
        "solutionUnlockAt": _solution_unlock_epoch(quiz, my_att),
        "serverNow": _now_ms(),
        "liveQuizToken": lq_token,
        "rows": out_rows,
    }


@router.post("/student/review")
async def student_quiz_review(request: Request, body: StudentQuizRequest):
    """2-stage anti-leak solutions:
    - Before `solutionUnlockAt`: returns right/wrong status (`isCorrect`) + chosenOptionId,
      while `correctOptionId` and `explanation` are strictly withheld (`None`).
    - After `solutionUnlockAt`: unlocks full `correctOptionId` and `explanation`."""
    sid, account, lq_token = await _authenticate_live_quiz_student(
        request, body.studentId, body.password, body.liveQuizToken
    )
    db = get_db()
    now_ms = _now_ms()
    quiz = await _get_quiz_cached(db, body.testId)
    if not quiz:
        raise HTTPException(status_code=404, detail="Live Quiz not found.")

    my_att = await db[LIVE_QUIZ_ATTEMPTS].find_one(
        {"quizId": body.testId, "studentId": sid, "status": "submitted"},
        {"_id": 0},
    )
    if not my_att:
        raise HTTPException(status_code=404, detail="Submit the quiz first to review answers.")

    unlock_at = _solution_unlock_epoch(quiz, my_att)
    unlocked = now_ms >= unlock_at
    answers = my_att.get("answers") or {}
    questions_out: list[dict[str, Any]] = []

    for q in quiz.get("questions") or []:
        qid = q["id"]
        chosen = answers.get(qid) or None
        real_correct = q.get("correctOptionId") or None
        is_correct = (chosen == real_correct) if (chosen and real_correct) else None
        questions_out.append(
            {
                "id": qid,
                "caseTitle": q.get("caseTitle") or "",
                "caseStudy": q.get("caseStudy") or "",
                "prompt": q["prompt"],
                "marks": int(q.get("marks") or 1),
                "options": [{"id": o["id"], "text": o["text"]} for o in (q.get("options") or [])],
                "chosenOptionId": chosen,
                "isCorrect": is_correct,
                "correctOptionId": real_correct if unlocked else None,
                "explanation": (q.get("explanation") or "") if unlocked else None,
            }
        )

    return {
        "testId": quiz["quizId"],
        "title": quiz.get("title") or "Daily Live Quiz",
        "group": quiz.get("group") or "Both Groups",
        "score": int(my_att.get("score") or 0),
        "total": int(quiz.get("totalMarks") or my_att.get("totalMarks") or 0),
        "answerReleaseMode": _answer_release_mode(quiz),
        "solutionUnlockAt": unlock_at,
        "serverNow": now_ms,
        "unlocked": unlocked,
        "liveQuizToken": lq_token,
        "questions": questions_out,
    }
