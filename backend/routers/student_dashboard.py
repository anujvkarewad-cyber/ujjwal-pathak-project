"""Student dashboard reads/writes on Mongo, with sheet import merge."""
import asyncio
import base64
import csv
import hashlib
import logging
import io
import json
import os
import re
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any, Literal, Optional

import httpx
import requests
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator

from routers.dashboard_access import dashboard_student, own_payload, READ_ACTIONS, WRITE_ACTIONS, deny
from auth import require_mentor
from config import settings
import push as push_service
from db import (
    ACCESS_SNAPSHOTS,
    ANALYTICS_TEST_HISTORY,
    DASHBOARD_SHARED,
    DASHBOARD_STUDENTS,
    MENTOR_TESTS,
    SOLVED_CHAPTER_FILES,
    SOLVED_QUESTION_CHAPTERS,
    STUDENT_ACCOUNTS,
    STUDENT_MCQ_ATTEMPTS,
    STUDENT_SOLVED_SHEETS,
    get_db,
)
from routers import attendance as attendance_lib
from routers import access_events as access_lib
from routers import access_history_report as access_report_lib
from routers import ranking as ranking_lib
# Sunday..Saturday calendar week; `week_start_of` (not `week_start`) because several
# functions here keep a local `week_start` for their rolling 7-day window.
from week_window import week_start as week_start_of
from routers.student_auth import _attempt_access_allowed, lookup_contact_phones
from routers.student_auth import normalize_student_id, _attempt_ym
import exemptions_store as exemptions_lib

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/student-dashboard", tags=["student-dashboard"])

# Durable tombstones are kept outside the sheet-imported shared document.
# An old sheet sync can never make a mentor-deleted announcement visible again.
ANNOUNCEMENT_DELETIONS = "announcement_deletions"


async def _deleted_announcement_ids(db) -> set:
    return {str(row["_id"]) async for row in db[ANNOUNCEMENT_DELETIONS].find({}, {"_id": 1})}


def _is_removed(account: dict) -> bool:
    """Soft-removed students are out of every roster view but keep their data.

    The mentor removes students who stop studying (owner flow, 2026-10-13):
    removal blocks app login, tracker rows, leaderboards and pushes; a Restore
    brings the student back with everything intact.
    """
    if not isinstance(account, dict):
        return False
    if account.get("removedAt"):
        return True
    return str(account.get("status") or "").strip().lower() == "removed"


def _access_blocked(account: dict) -> bool:
    """True when the mentor switched this student's app access OFF.

    A blocked student cannot log in or submit anything, so keeping them in the
    tracker showed them as "missed" every single day and buried the students who
    actually needed a follow-up. Owner decision (14 Oct 2026): tracker views
    skip blocked students entirely. Turning access back ON brings them straight
    back into the tracker.
    """
    if not isinstance(account, dict):
        return False
    return account.get("accessEnabled") is False


async def _visible_announcements(db, rows) -> list:
    deleted = await _deleted_announcement_ids(db)
    return [row for row in (rows if isinstance(rows, list) else [])
            if isinstance(row, dict) and str(row.get("id") or "").strip() not in deleted]


@router.get("/announcements/deleted")
async def deleted_announcements(_mentor=Depends(require_mentor)):
    ids = sorted(await _deleted_announcement_ids(get_db()))
    return JSONResponse({"deletedIds": ids}, headers={"Cache-Control": "no-store"})


@router.delete("/announcements/{announcement_id}")
async def delete_announcement(announcement_id: str, mentor=Depends(require_mentor)):
    aid = str(announcement_id or "").strip()
    if not aid or len(aid) > 120:
        raise HTTPException(status_code=400, detail="A valid announcement ID is required.")
    # Idempotent: record deletion only. Do not delete sheet rows or send messages.
    await get_db()[ANNOUNCEMENT_DELETIONS].update_one(
        {"_id": aid},
        {"$setOnInsert": {"deletedAt": _now(), "deletedBy": mentor.get("sub") or "mentor"}},
        upsert=True,
    )
    return {"ok": True, "id": aid}


class AnnouncementNotifyBody(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(default="", max_length=500)
    audience: str = Field(default="All Batches", max_length=120)
    # Testing hook: when set, the push goes ONLY to this student — the mentor
    # can verify the announcement push end-to-end before a real broadcast.
    testStudentId: str = Field(default="", max_length=64)


@router.post("/announcements/notify")
async def notify_announcement(payload: AnnouncementNotifyBody, _mentor=Depends(require_mentor)):
    """Push a just-published announcement to the targeted students' devices.

    Independent of the behavior-notification caps: mentor broadcasts are
    official comms, not behavior nudges. Audience matches the announcement row —
    "All Batches" reaches every student with a registered device, a batch name
    narrows it to that batch. Best-effort: the announcement is already published
    in-app either way, so a failed send never blocks the mentor.
    """
    title = payload.title.strip()
    text = payload.body.strip()
    if not title:
        raise HTTPException(status_code=400, detail="Announcement title is required.")
    audience = (payload.audience or "").strip()
    batch = "" if audience.lower() in ("", "all batches", "all") else audience
    tag = "ann-" + datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    title_text = "\U0001f4e3 New announcement: " + title
    body_text = (text or "Open the app to read the full announcement.")[:180]
    test_sid = normalize_student_id(payload.testStudentId or "")
    if test_sid:
        sent = await push_service.push_to_student(
            test_sid, title_text, body_text, link="home", tag=tag
        )
        return {"ok": True, "sent": sent, "audience": f"test:{test_sid}"}
    sent = await push_service.push_to_all(
        title_text,
        body_text,
        link="home",
        tag=tag,
        batch=batch,
    )
    return {"ok": True, "sent": sent, "audience": audience or "All Batches"}


class RemoveStudentBody(BaseModel):
    confirm: str = ""


@router.post("/students/{student_id}/remove")
async def remove_student(
    student_id: str,
    body: RemoveStudentBody,
    mentor=Depends(require_mentor),
):
    """Soft-remove a student from the program (owner flow: non-studious students
    are removed). Blocks app login and drops the student from tracker views,
    leaderboards and pushes. Data is kept so a Restore brings everything back."""
    sid = normalize_student_id(student_id)
    if not sid:
        raise HTTPException(status_code=400, detail="A valid student ID is required.")
    if body.confirm.strip() and body.confirm.strip().upper() != sid:
        raise HTTPException(status_code=400, detail="Confirmation does not match the student ID.")
    db = get_db()
    doc = await db[STUDENT_ACCOUNTS].find_one({"studentId": sid}, {"_id": 1})
    if not doc:
        raise HTTPException(status_code=404, detail="Student not found.")
    now = _now()
    await db[STUDENT_ACCOUNTS].update_one(
        {"studentId": sid},
        {"$set": {"status": "removed", "removedAt": now, "removedBy": mentor.get("sub") or "mentor", "updatedAt": now}},
    )
    return {"ok": True, "studentId": sid, "status": "removed"}


@router.post("/students/{student_id}/restore")
async def restore_student(student_id: str, mentor=Depends(require_mentor)):
    """Undo a soft-remove: the student returns with all data intact."""
    sid = normalize_student_id(student_id)
    if not sid:
        raise HTTPException(status_code=400, detail="A valid student ID is required.")
    db = get_db()
    doc = await db[STUDENT_ACCOUNTS].find_one({"studentId": sid}, {"_id": 1})
    if not doc:
        raise HTTPException(status_code=404, detail="Student not found.")
    await db[STUDENT_ACCOUNTS].update_one(
        {"studentId": sid},
        {
            "$set": {"status": "Active", "updatedAt": _now()},
            "$unset": {"removedAt": "", "removedBy": ""},
        },
    )
    return {"ok": True, "studentId": sid, "status": "Active"}


@router.get("/students/removed")
async def list_removed_students(_mentor=Depends(require_mentor)):
    """Removed students so the mentor can review or restore them."""
    db = get_db()
    rows = await db[STUDENT_ACCOUNTS].find(
        {"$or": [{"status": "removed"}, {"removedAt": {"$exists": True}}]},
        {"_id": 0, "studentId": 1, "studentName": 1, "batch": 1, "group": 1, "removedAt": 1},
    ).to_list(length=2000)
    return JSONResponse({"removed": rows}, headers={"Cache-Control": "no-store"})


def _col_letter(index: int) -> str:
    letters = ""
    while index > 0:
        index, rem = divmod(index - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


async def _mirror_access_to_sheet(sid: str, enabled: bool, reason: str) -> bool:
    """Best-effort mirror of the access toggle into the authoritative Students
    sheet (Access / AccessReason / AccessUpdatedAt columns — the same schema the
    mentor's original access tool used). First tries the protected student-admin
    script; then the Sheets API with the mounted Drive service account. Failure
    here never blocks the Mongo-side enforcement."""
    label = "ON" if enabled else "OFF"
    stamp = datetime.now(IST).strftime("%Y-%m-%d %H:%M")

    url = (getattr(settings, "student_admin_script_url", "") or "").strip()
    key = (getattr(settings, "student_import_key", "") or "").strip()
    if url and key:
        # The old access writer lived behind this protected script. Its action
        # name is gone with that UI, so try the likely names in order — the
        # payload shape matches the known mentorChangeBatch envelope.
        for action_name in ("mentorSetAccess", "setAccess", "mentorSetStudentAccess"):
            try:
                async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
                    response = await client.post(
                        url,
                        json={
                            "action": action_name,
                            "payload": {
                                "studentId": sid,
                                "access": label,
                                "reason": reason,
                                "adminKey": key,
                            },
                        },
                    )
                envelope = response.json()
                result = envelope.get("result") if isinstance(envelope, dict) else None
                if isinstance(result, dict) and result.get("success"):
                    return True
            except Exception:
                continue

    try:
        from routers.notes_inbox import _google_token

        token = _google_token()
    except Exception:
        return False
    try:
        read_url = (
            f"https://sheets.googleapis.com/v4/spreadsheets/{TRACKER_SHEET_ID}"
            f"/values/Students!A1:Q2000"
        )
        resp = await asyncio.to_thread(
            requests.get, read_url, headers={"Authorization": f"Bearer {token}"}, timeout=20
        )
        if resp.status_code >= 400:
            return False
        values = resp.json().get("values") or []
        if not values:
            return False
        header = [str(c or "").strip().lower() for c in values[0]]

        def _col(name: str):
            return header.index(name) + 1 if name in header else None

        c_access = _col("access")
        c_reason = _col("accessreason")
        c_at = _col("accessupdatedat")
        if not c_access:
            return False
        row_idx = None
        for i, row in enumerate(values[1:], start=2):
            if str((row[0] if row else "") or "").strip().upper() == sid:
                row_idx = i
                break
        if not row_idx:
            return False
        cells = [(c_access, label), (c_at, stamp)]
        if c_reason:
            cells.append((c_reason, reason if not enabled else ""))
        ok = True
        for col_idx, value in cells:
            put_url = (
                f"https://sheets.googleapis.com/v4/spreadsheets/{TRACKER_SHEET_ID}"
                f"/values/Students!{_col_letter(col_idx)}{row_idx}?valueInputOption=USER_ENTERED"
            )
            put = await asyncio.to_thread(
                requests.put,
                put_url,
                headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                data=json.dumps({"values": [[value]]}),
                timeout=20,
            )
            if put.status_code >= 400:
                ok = False
        return ok
    except Exception:
        return False


class StudentAccessBody(BaseModel):
    enabled: bool
    reason: str = Field(default="", max_length=300)


async def _capture_access_snapshot(db) -> dict:
    """Upsert today's (IST) note listing every student whose access is OFF now.

    One row per calendar day: each toggle refreshes that day's list so the
    mentor can look back and see exactly who was off at that point.
    """
    today = datetime.now(IST).date().isoformat()
    now = _now()
    off_docs = await db[STUDENT_ACCOUNTS].find(
        {"accessEnabled": False},
        {"_id": 0, "studentId": 1, "studentName": 1, "batch": 1, "group": 1,
         "accessReason": 1, "accessUpdatedAt": 1},
    ).to_list(length=5000)
    students = []
    for acc in off_docs:
        sid = str(acc.get("studentId") or "").strip().upper()
        if not sid:
            continue
        students.append({
            "studentId": sid,
            "name": str(acc.get("studentName") or sid).strip(),
            "batch": str(acc.get("batch") or "").strip(),
            "group": str(acc.get("group") or "").strip(),
            "reason": str(acc.get("accessReason") or "").strip(),
            "since": str(acc.get("accessUpdatedAt") or "").strip(),
        })
    students.sort(
        key=lambda s: (s["batch"].lower(), s["group"].lower(), s["name"].lower(), s["studentId"])
    )
    doc = {"date": today, "capturedAt": now, "count": len(students), "students": students}
    await db[ACCESS_SNAPSHOTS].update_one(
        {"date": today},
        {"$set": doc, "$setOnInsert": {"createdAt": now}},
        upsert=True,
    )
    return doc


@router.post("/students/access-on-all")
async def students_access_on_all(mentor=Depends(require_mentor)):
    """One-click restore: turn app access ON for every student currently OFF.

    Mongo flip + lockout-timeline events happen inline (fast); today's
    snapshot note is captured *before* the flip so the Snapshot Log keeps
    showing exactly who was off until this moment. Sheet mirror, tracker
    history sync and per-student restore pushes run best-effort in the
    background so the button returns immediately. Repeat calls are a no-op.
    """
    db = get_db()
    now = _now()
    by = mentor.get("sub") or "mentor"
    off_docs = await db[STUDENT_ACCOUNTS].find({"accessEnabled": False}).to_list(length=5000)
    pairs = []
    for doc in off_docs:
        sid = str(doc.get("studentId") or "").strip().upper()
        if sid:
            doc["studentId"] = sid
            pairs.append((doc, sid))
    if not pairs:
        return {
            "ok": True,
            "enabled": 0,
            "studentIds": [],
            "snapshotDate": None,
            "message": "Sabka access pehle se ON hai.",
        }
    sids = [sid for _, sid in pairs]

    # Preserve today's OFF list before flipping — the note then reads
    # "who was off until this moment" instead of an empty day.
    snapshot_date = None
    try:
        snapshot_date = (await _capture_access_snapshot(db)).get("date")
    except Exception as exc:  # noqa: BLE001 - never block the restore
        logger.warning("access snapshot capture failed before bulk ON: %s", exc)

    result = await db[STUDENT_ACCOUNTS].update_many(
        {"accessEnabled": False},
        {
            "$set": {
                "accessEnabled": True,
                "accessReason": "",
                "accessUpdatedAt": now,
                "accessUpdatedBy": by,
                "updatedAt": now,
            }
        },
    )

    # One ON event per student — the same lockout timeline a manual toggle writes.
    try:
        await asyncio.gather(
            *(
                access_lib.log_access_event(db, sid, True, reason="", by=by, at=now)
                for sid in sids
            ),
            return_exceptions=True,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("bulk ON access events failed: %s", exc)

    # Background: Students-sheet mirror (legacy login layer), tracker history
    # sheet sync, and the per-student "you are back in" pushes — all best-effort.
    async def _after_restore() -> None:
        sem = asyncio.Semaphore(8)

        async def mirror(sid: str) -> None:
            async with sem:
                try:
                    await _mirror_access_to_sheet(sid, True, "")
                except Exception:  # noqa: BLE001 - best effort by design
                    pass

        await asyncio.gather(*(mirror(s) for s in sids))
        try:
            await access_report_lib.sync_access_history_to_tracker_sheet(db)
        except Exception:  # noqa: BLE001
            pass

        async def notify(pair) -> None:
            account, sid = pair
            async with sem:
                try:
                    counts = await access_lib.pending_after_restore(
                        db, account, account.get("accessUpdatedAt")
                    )
                    title, text = access_lib.restore_message(counts)
                    await push_service.push_to_student(
                        sid, title, text, link="tests", tag="access-restored"
                    )
                except Exception:  # noqa: BLE001 - best effort by design
                    pass

        await asyncio.gather(*(notify(p) for p in pairs))

    try:
        asyncio.get_running_loop().create_task(_after_restore())
    except Exception:  # noqa: BLE001
        pass

    return {
        "ok": True,
        "enabled": result.modified_count,
        "studentIds": sids,
        "snapshotDate": snapshot_date,
    }


@router.post("/students/{student_id}/access")
async def set_student_access(
    student_id: str,
    body: StudentAccessBody,
    mentor=Depends(require_mentor),
):
    """Mentor-controlled access ON/OFF (owner flow: block students who stop
    studying, with a visible reason; turning access back on restores them).

    Writes Mongo (the app login layer enforces) and best-effort mirrors the
    Students sheet's Access columns so the legacy sheet-based login layer and
    the sheet itself stay in sync."""
    sid = normalize_student_id(student_id)
    if not sid:
        raise HTTPException(status_code=400, detail="A valid student ID is required.")
    reason = (body.reason or "").strip()
    if not body.enabled and not reason:
        raise HTTPException(status_code=400, detail="A reason is required when turning access off.")
    db = get_db()
    doc = await db[STUDENT_ACCOUNTS].find_one(
        {"studentId": sid},
        {"_id": 0, "accessEnabled": 1, "accessUpdatedAt": 1,
         "studentName": 1, "batch": 1, "group": 1, "attempt": 1},
    )
    if not doc:
        raise HTTPException(status_code=404, detail="Student not found.")
    now = _now()
    # `accessEnabled` is absent for every account created before this switch existed,
    # and absent means ON - so the first OFF is a real change, a repeat ON is not.
    prev_off = doc.get("accessEnabled") is False
    now_off = not bool(body.enabled)
    changed = prev_off != now_off
    await db[STUDENT_ACCOUNTS].update_one(
        {"studentId": sid},
        {
            "$set": {
                "accessEnabled": bool(body.enabled),
                "accessReason": "" if body.enabled else reason,
                "accessUpdatedAt": now,
                "accessUpdatedBy": mentor.get("sub") or "mentor",
                "updatedAt": now,
            }
        },
    )
    sheet_synced = await _mirror_access_to_sheet(sid, bool(body.enabled), reason)

    notice_sent = 0
    if changed:
        # The lockout timeline is what makes a student's makeup time computable at
        # all, so it is written even if the notice below fails. The toggle never
        # depends on either one.
        await access_lib.log_access_event(
            db, sid, bool(body.enabled), reason="" if body.enabled else reason,
            by=mentor.get("sub") or "mentor", at=now,
        )
        # Auto-note: refresh today's "who was OFF" snapshot on every toggle.
        try:
            await _capture_access_snapshot(db)
        except Exception as exc:  # noqa: BLE001 - the note must never break a toggle
            logger.warning("access snapshot capture failed: %s", exc)
        try:
            asyncio.get_running_loop().create_task(
                access_report_lib.sync_access_history_to_tracker_sheet(db)
            )
        except Exception:
            pass
        if not now_off:
            # "Access on karte hi unhe dikhna chahiye": tell them what they missed,
            # because they will not have seen any of the pushes sent while locked out.
            try:
                account = dict(doc)
                account["studentId"] = sid
                counts = await access_lib.pending_after_restore(db, account, doc.get("accessUpdatedAt"))
                title, text = access_lib.restore_message(counts)
                # awaited, not spawned: one student's device list is a couple of
                # requests, and the mentor's toggle response can then say honestly
                # whether the "you missed this" notice went out.
                notice_sent = await push_service.push_to_student(
                    sid, title, text, link="tests", tag="access-restored",
                )
            except Exception as exc:  # noqa: BLE001 - best effort by design
                logger.warning("access restore notice for %s failed: %s", sid, exc)
                notice_sent = 0

    return {
        "ok": True,
        "studentId": sid,
        "accessEnabled": bool(body.enabled),
        "reason": "" if body.enabled else reason,
        "sheetSynced": sheet_synced,
        "accessChanged": changed,
        "restoreNoticeSent": notice_sent,
    }


def _slug_avatar(name: str, sid: str) -> str:
    """Inline SVG avatar so the profile never renders a broken image."""
    initials = "".join(part[0] for part in str(name or sid or "S").split()[:2]).upper() or "S"
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="96" height="96">'
        '<rect width="96" height="96" rx="20" fill="#DBEAFE"/>'
        '<text x="50%" y="54%" font-family="Arial,Helvetica,sans-serif" font-size="38" '
        'font-weight="700" fill="#2563EB" text-anchor="middle" dominant-baseline="middle">'
        + initials +
        "</text></svg>"
    )
    return "data:image/svg+xml;utf8," + svg.replace("#", "%23").replace('"', "'")


def _log_days(study_log: list) -> dict:
    """date-string -> total hours, from the dashboard's study log entries."""
    days: dict[str, float] = {}
    for entry in study_log or []:
        day = str((entry or {}).get("date") or "")[:10]
        if not day:
            continue
        try:
            hours = float((entry or {}).get("hours") or 0)
        except (TypeError, ValueError):
            hours = 0.0
        days[day] = days.get(day, 0.0) + hours
    return days


@router.get("/students/directory")
async def mentor_student_directory(_mentor=Depends(require_mentor)):
    """Students page + tracker links — Mongo is the source of truth.

    Before this endpoint the list came through the legacy Apps Script bridge.
    The mentor build has no Apps Script URL configured, so that bridge served
    mock rows: a real student clicked in the Daily Tracker opened
    "Student not found" because their ID only exists in Mongo.
    """
    db = get_db()
    accounts = await db[STUDENT_ACCOUNTS].find(
        {},
        {"_id": 0, "studentId": 1, "studentName": 1, "email": 1, "phone": 1, "whatsapp": 1,
         "address": 1, "batch": 1, "group": 1, "attempt": 1, "caLevel": 1,
         "joinedOn": 1, "master": 1, "status": 1, "removedAt": 1,
         "accessEnabled": 1, "accessReason": 1},
    ).to_list(length=5000)
    stats_by_id: dict[str, dict] = {}
    async for doc in db[DASHBOARD_STUDENTS].find({}, {"_id": 0, "studentId": 1, "stats": 1}):
        stats_by_id[str(doc.get("studentId") or "").upper()] = doc.get("stats") or {}

    missing_phone_ids = [
        str(acc.get("studentId") or "").strip().upper()
        for acc in accounts
        if not str(acc.get("phone") or "").strip() and not str(acc.get("whatsapp") or "").strip()
    ]
    contact_phones = await lookup_contact_phones(missing_phone_ids)
    students = []
    batch_options, group_options, attempt_options = set(), set(), set()
    for acc in accounts:
        sid = str(acc.get("studentId") or "").strip().upper()
        if not sid:
            continue
        stats = stats_by_id.get(sid, {})
        if acc.get("batch"):
            batch_options.add(acc["batch"])
        if acc.get("group"):
            group_options.add(acc["group"])
        if acc.get("attempt"):
            attempt_options.add(acc["attempt"])
        removed = bool(acc.get("removedAt")) or str(acc.get("status") or "").lower() == "removed"
        students.append({
            "id": sid,
            "studentId": sid,
            "name": acc.get("studentName") or sid,
            "email": acc.get("email") or "",
            "phone": (
                str(acc.get("phone") or "").strip()
                or str(acc.get("whatsapp") or "").strip()
                or contact_phones.get(sid, "")
            ),
            "city": acc.get("address") or "",
            "batch": acc.get("batch") or "",
            "group": acc.get("group") or "",
            "attempt": acc.get("attempt") or "",
            "level": acc.get("caLevel") or "",
            "joinedOn": str(acc.get("joinedOn") or "")[:10],
            "master": bool(acc.get("master")),
            "status": "Removed" if removed else "Active",
            "risk": "Low" if (stats.get("weeklyHours") or 0) > 0 else "High",
            "accessEnabled": acc.get("accessEnabled") is not False,
            "accessReason": acc.get("accessReason") or "",
            "attendance": 0,
            "studyHours": float(stats.get("averageHours") or 0),
            "submissionRate": 0,
            "lastSubmission": stats.get("lastSubmission"),
        })
    students.sort(key=lambda row: row["id"])
    return {
        "students": students,
        "options": {
            "batchOptions": ["All Batches", *sorted(batch_options)],
            "groupOptions": ["All Groups", *sorted(group_options)],
            "attemptOptions": ["All Attempts", *sorted(attempt_options)],
            "statusOptions": ["All Status", "Active", "Removed"],
        },
        "source": "mongo",
        "generatedAt": _now(),
    }


@router.get("/students/{student_id}/profile")
async def mentor_student_profile(student_id: str, _mentor=Depends(require_mentor)):
    """One student's profile for the mentor dashboard, straight from Mongo.

    Shapes match what StudentProfile.jsx renders (weekly/monthly/tracker arrays,
    mentor notes) so the page no longer depends on the legacy sheet bridge.
    """
    sid = normalize_student_id(student_id)
    if not sid:
        raise HTTPException(status_code=400, detail="A valid student ID is required.")
    db = get_db()
    acc = await db[STUDENT_ACCOUNTS].find_one({"studentId": sid})
    if not acc:
        raise HTTPException(status_code=404, detail="Student not found.")
    dash = await db[DASHBOARD_STUDENTS].find_one({"studentId": sid}) or {}
    stats = dash.get("stats") or {}
    study_log = dash.get("studyLog") or []
    days = _log_days(study_log)
    today = datetime.now(IST).date()

    window = [today - timedelta(days=offset) for offset in range(29, -1, -1)]
    logged_30 = sum(1 for day in window if day.isoformat() in days)
    attendance = round(logged_30 / 30 * 100)
    last7 = [today - timedelta(days=offset) for offset in range(6, -1, -1)]
    logged_7 = sum(1 for day in last7 if day.isoformat() in days)
    submission_rate = round(logged_7 / 7 * 100)

    weekly = [
        {"day": day.strftime("%a"), "hours": round(days.get(day.isoformat(), 0.0), 2)}
        for day in last7
    ]
    monthly = []
    for report in (dash.get("reports") or [])[-6:]:
        week_label = str((report or {}).get("weekOf") or "")
        hours = float((report or {}).get("weeklyHours") or 0)
        monthly.append({
            "week": week_label,
            "hours": round(hours, 2),
            "attendance": min(100, round(hours / 7 / 8 * 100)) if hours else 0,
        })
    tracker = [
        {
            "date": day.isoformat(),
            "hours": round(days.get(day.isoformat(), 0.0), 2),
            "submitted": day.isoformat() in days,
        }
        for day in [today - timedelta(days=offset) for offset in range(4, -1, -1)]
    ]
    removed = bool(acc.get("removedAt")) or str(acc.get("status") or "").lower() == "removed"
    name = acc.get("studentName") or sid
    phone = str(acc.get("phone") or "").strip() or str(acc.get("whatsapp") or "").strip()
    if not phone:
        phone = (await lookup_contact_phones([sid])).get(sid, "")
    return {
        "id": sid,
        "studentId": sid,
        "name": name,
        "avatar": _slug_avatar(name, sid),
        "email": acc.get("email") or "",
        "phone": phone,
        "city": acc.get("address") or "",
        "joinedOn": str(acc.get("joinedOn") or "")[:10],
        "batch": acc.get("batch") or "",
        "group": acc.get("group") or "",
        "attempt": acc.get("attempt") or "",
        "level": acc.get("caLevel") or "",
        "status": "Removed" if removed else "Active",
        "risk": "Low" if (stats.get("weeklyHours") or 0) > 0 else "High",
        "attendance": attendance,
        "studyHours": float(stats.get("averageHours") or 0),
        "submissionRate": submission_rate,
        "totalHours": float(stats.get("totalHours") or 0),
        "streak": int(stats.get("streak") or 0),
        "lastSubmission": stats.get("lastSubmission"),
        "accessEnabled": acc.get("accessEnabled") is not False,
        "accessReason": acc.get("accessReason") or "",
        "weekly": weekly,
        "monthly": monthly,
        "tracker": tracker,
        "mentorNotes": [
            {"id": note.get("id") or "", "date": str(note.get("date") or "")[:10], "note": note.get("note") or ""}
            for note in (dash.get("mentorNotes") or [])
        ],
        "feedback": dash.get("feedback") or [],
        "source": "mongo",
    }


async def _student_tracker_history_page(
    db,
    student_id: str,
    account: dict,
    before: Optional[date],
    limit: int,
) -> dict:
    """One student's date-wise tracker evidence, newest first.

    Mongo app logs and legacy Form responses are merged through the same
    ``_tracker_day_entry`` helper as the live tracker, so hours, proof and
    same-day solved counts cannot drift between the two mentor screens.
    """
    today = datetime.now(IST).date()
    to_day = before - timedelta(days=1) if before else today
    cfg = await _tracker_start_config(db, create_if_missing=False)
    effective_start, _start_source = _effective_tracker_start(account, cfg)
    floor = TRACKER_HISTORY_FLOOR
    if effective_start and effective_start > floor:
        floor = effective_start
    if to_day < floor:
        return {
            "items": [],
            "nextBefore": None,
            "hasMore": False,
            "summary": {"submitted": 0, "missed": 0, "leave": 0, "absent": 0, "notExpected": 0},
            "sources": {"formReadOk": True, "formRows": 0, "mongoRows": 0, "solvedRows": 0},
            "generatedAt": _now(),
        }
    from_day = max(floor, to_day - timedelta(days=limit - 1))

    dash = await db[DASHBOARD_STUDENTS].find_one({"studentId": student_id}, {"studyLog": 1}) or {}
    mongo_rows: list[dict] = []
    for row in dash.get("studyLog") or []:
        if not isinstance(row, dict):
            continue
        day = _parse_tracker_day(row.get("date") or "")
        if not day or not (from_day <= day <= to_day):
            continue
        try:
            hours = max(0.0, float(row.get("hours") or 0))
        except (TypeError, ValueError):
            hours = 0.0
        solved_questions = _normalize_solved_questions(row.get("solvedQuestions"))
        mongo_rows.append({
            "studentId": student_id,
            "date": day,
            "hours": hours,
            "subjects": str(row.get("topic") or row.get("subjects") or "").strip(),
            "tomorrowTarget": str(row.get("tomorrowTarget") or "").strip(),
            "reason": str(row.get("reason") or "").strip(),
            "mentorSupport": str(row.get("mentorSupport") or "").strip(),
            "proofUrl": str(row.get("proof") or "").strip(),
            "submissionTime": str(row.get("submittedAt") or "").strip(),
            "submittedAt": str(row.get("submittedAt") or "").strip(),
            "solvedQuestions": solved_questions,
            "totalSolved": sum(int(value.get("count") or 0) for value in solved_questions.values()),
            "source": "mongo",
        })

    form_rows: list[dict] = []
    form_read_ok = True
    try:
        all_form_rows = await asyncio.to_thread(_fetch_tracker_submissions_sync)
        form_rows = [
            row for row in all_form_rows
            if normalize_student_id(row.get("studentId") or "") == student_id
            and isinstance(row.get("date"), date)
            and from_day <= row["date"] <= to_day
        ]
    except Exception:
        # App/Mongo evidence remains useful during a temporary public-Sheet
        # outage; the response reports the degraded source instead of lying.
        form_read_ok = False

    solved_rows: list[dict] = []
    async for doc in db[STUDENT_SOLVED_SHEETS].find(
        {"studentId": student_id, "date": {"$gte": from_day.isoformat(), "$lte": to_day.isoformat()}},
        {"_id": 0, "studentId": 1, "date": 1, "subjects": 1, "updatedAt": 1, "submittedAt": 1},
    ):
        day = _parse_tracker_day(doc.get("date") or "")
        if not day:
            continue
        solved_rows.append({
            "studentId": student_id,
            "date": day,
            "solvedQuestions": doc.get("subjects") or {},
            "submittedAt": str(doc.get("updatedAt") or doc.get("submittedAt") or "").strip(),
            "source": "solved_sheets",
        })

    attendance = await attendance_lib.attendance_index(db, from_day, to_day, [student_id])
    form_by_day: dict[date, list[dict]] = {}
    mongo_by_day: dict[date, list[dict]] = {}
    solved_by_day: dict[date, list[dict]] = {}
    for row in form_rows:
        form_by_day.setdefault(row["date"], []).append(row)
    for row in mongo_rows:
        mongo_by_day.setdefault(row["date"], []).append(row)
    for row in solved_rows:
        solved_by_day.setdefault(row["date"], []).append(row)

    items: list[dict] = []
    summary = {"submitted": 0, "missed": 0, "leave": 0, "absent": 0, "notExpected": 0}
    for offset in range((to_day - from_day).days + 1):
        day = to_day - timedelta(days=offset)
        entry = _tracker_day_entry(
            form_by_day.get(day, []),
            mongo_by_day.get(day, []),
            day,
            attendance.get((student_id, day)),
            solved_by_day.get(day, []),
        )
        not_expected = bool(effective_start and day < effective_start)
        if not_expected and not entry.get("submitted"):
            entry["status"] = "not_expected"
            entry["excused"] = False
        status = entry.get("status")
        summary_key = "submitted" if status == "present" else status
        if summary_key in summary:
            summary[summary_key] += 1
        items.append({
            "notExpected": not_expected,
            "effectiveStart": effective_start.isoformat() if effective_start else None,
            **entry,
        })

    has_more = from_day > floor
    return {
        "items": items,
        "nextBefore": (from_day - timedelta(days=1)).isoformat() if has_more else None,
        "hasMore": has_more,
        "summary": summary,
        "sources": {
            "formReadOk": form_read_ok,
            "formRows": len(form_rows),
            "mongoRows": len(mongo_rows),
            "solvedRows": len(solved_rows),
        },
        "generatedAt": _now(),
    }


@router.get("/students/{student_id}/activity")
async def mentor_student_activity(student_id: str, _mentor=Depends(require_mentor)):
    """Mentor-only tests and solved-chapter summary for one student profile."""
    sid = normalize_student_id(student_id)
    if not sid:
        raise HTTPException(status_code=400, detail="A valid student ID is required.")
    db = get_db()
    account = await db[STUDENT_ACCOUNTS].find_one({"studentId": sid})
    if not account:
        raise HTTPException(status_code=404, detail="Student not found.")

    solved = await _student_solved_sheets_summary(db, sid)
    from routers import test_history as test_history_lib

    tests = await test_history_lib.student_test_summary(db, sid)
    assigned_chapters = [
        {
            "chapterId": chapter.get("chapterId") or "",
            "subject": chapter.get("subject") or "",
            "chapterName": chapter.get("chapterName") or "",
            "batch": chapter.get("batch") or "All Batches",
            "group": chapter.get("group") or "All Groups",
            "targetQuestions": int(chapter.get("targetQuestions") or 0),
            "dueDate": chapter.get("dueDate") or "",
            "submitted": bool(chapter.get("submitted")),
            "questionsSolved": int(chapter.get("questionsSolved") or 0),
            "submittedDate": chapter.get("submittedDate") or "",
            "proofUrl": chapter.get("proofUrl") or "",
            "mentorProofUrl": _resolve_mentor_proof_url(chapter.get("proofUrl") or ""),
            "notes": chapter.get("notes") or "",
            "requireProofForAnswer": bool(chapter.get("requireProofForAnswer")),
        }
        for chapter in solved.get("assignedChapters") or []
    ]
    return {
        "ok": True,
        "studentId": sid,
        "tests": tests,
        "solved": {
            "assignedChapters": assigned_chapters,
            "chaptersCompleted": int(solved.get("chaptersCompleted") or 0),
            "chaptersPending": int(solved.get("chaptersPending") or 0),
            "bySubject": solved.get("bySubject") or {},
            "sheetsBySubject": solved.get("sheetsBySubject") or {},
            "totalQuestions": int(solved.get("totalQuestions") or 0),
            "totalSheets": int(solved.get("totalSheets") or 0),
            "daysSubmitted": int(solved.get("daysSubmitted") or 0),
            "streak": int(solved.get("streak") or 0),
            "todaySubmitted": bool(solved.get("todaySubmitted")),
            "todaySubjects": solved.get("todaySubjects") or [],
        },
        "generatedAt": _now(),
    }


@router.get("/students/{student_id}/history/{kind}")
async def mentor_student_history(
    student_id: str,
    kind: Literal["tracker", "solved"],
    before: Optional[str] = Query(default=None),
    limit: int = Query(default=30, ge=1, le=90),
    _mentor=Depends(require_mentor),
):
    """Paginated tracker or solved history for one student (mentor only)."""
    sid = normalize_student_id(student_id)
    if not sid:
        raise HTTPException(status_code=400, detail="A valid student ID is required.")
    before_day = _parse_tracker_day(before) if str(before or "").strip() else None
    if str(before or "").strip() and not before_day:
        raise HTTPException(status_code=400, detail="before must be a valid date (YYYY-MM-DD).")
    db = get_db()
    account = await db[STUDENT_ACCOUNTS].find_one({"studentId": sid})
    if not account:
        raise HTTPException(status_code=404, detail="Student not found.")
    if kind == "tracker":
        page = await _student_tracker_history_page(db, sid, account, before_day, limit)
    else:
        page = await _student_solved_history_page(db, sid, before_day, limit)
    return {"ok": True, "studentId": sid, "kind": kind, "limit": limit, **page}


class MentorNoteBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    note: str = ""


@router.post("/students/{student_id}/note")
async def add_mentor_note_mentor(student_id: str, body: MentorNoteBody, mentor=Depends(require_mentor)):
    """Append a mentor note to the student's Mongo dashboard document."""
    sid = normalize_student_id(student_id)
    note = (body.note or "").strip()
    if not sid or not note:
        raise HTTPException(status_code=400, detail="A student ID and a note are required.")
    db = get_db()
    if not await db[STUDENT_ACCOUNTS].find_one({"studentId": sid}, {"_id": 1}):
        raise HTTPException(status_code=404, detail="Student not found.")
    entry = {
        "id": f"NOTE-{uuid.uuid4().hex[:8]}",
        "date": datetime.now(IST).date().isoformat(),
        "note": note,
        "by": mentor.get("sub") or "mentor",
        "at": _now(),
    }
    await db[DASHBOARD_STUDENTS].update_one(
        {"studentId": sid},
        {"$push": {"mentorNotes": {"$each": [entry], "$position": 0}}, "$set": {"updatedAt": _now()}},
        upsert=True,
    )
    return {"ok": True, "studentId": sid, "note": entry}


@router.get("/students/{student_id}/admin-state")
async def student_admin_state(student_id: str, _mentor=Depends(require_mentor)):
    """Admin card data for the student profile: access + removal state."""
    sid = normalize_student_id(student_id)
    if not sid:
        raise HTTPException(status_code=400, detail="A valid student ID is required.")
    db = get_db()
    doc = await db[STUDENT_ACCOUNTS].find_one(
        {"studentId": sid},
        {
            "_id": 0,
            "studentId": 1,
            "studentName": 1,
            "batch": 1,
            "group": 1,
            "joinedOn": 1,
            "status": 1,
            "removedAt": 1,
            "removedBy": 1,
            "accessEnabled": 1,
            "accessReason": 1,
            "accessUpdatedAt": 1,
            "accessUpdatedBy": 1,
        },
    )
    if not doc:
        raise HTTPException(status_code=404, detail="Student not found.")
    removed = bool(doc.get("removedAt")) or str(doc.get("status") or "").strip().lower() == "removed"
    return JSONResponse(
        {
            "studentId": doc.get("studentId"),
            "studentName": doc.get("studentName") or "",
            "batch": doc.get("batch") or "",
            "group": doc.get("group") or "",
            "joinedOn": doc.get("joinedOn") or "",
            "removed": removed,
            "removedAt": doc.get("removedAt") or "",
            "accessEnabled": doc.get("accessEnabled") is not False,
            "accessReason": doc.get("accessReason") or "",
            "accessUpdatedAt": doc.get("accessUpdatedAt") or "",
            "accessUpdatedBy": doc.get("accessUpdatedBy") or "",
        },
        headers={"Cache-Control": "no-store"},
    )


MATERIAL_DELETIONS = "material_deletions"
CONTENT_RESET_ARCHIVE = "content_reset_archive"


def _material_keys(row) -> set:
    if not isinstance(row, dict):
        return set()
    keys = set()
    for field, prefix in (("id", "id:"), ("fileId", "file:"), ("fileUrl", "url:")):
        value = str(row.get(field) or "").strip()
        if value:
            keys.add(prefix + value)
    return keys


def _note_merge_key(row) -> str:
    """Identity of a legacy Sheet row during the Sheet->Mongo merge.

    Older publications can have one row per audience, so audience and group
    remain in the key to avoid collapsing those rows. Mentor-edited multi-batch
    notes are canonical in Mongo and are protected from stale per-audience rows
    before this key is applied. Rows without a fileId fall back to their id.
    """
    if not isinstance(row, dict):
        return ""
    file_id = str(row.get("fileId") or "").strip()
    if not file_id:
        return "id:" + str(row.get("id") or "").strip()
    return "|".join(
        [
            file_id,
            str(row.get("audience") or "").strip().lower(),
            str(row.get("group") or "").strip().lower(),
        ]
    )


async def _hidden_material_keys(db) -> set:
    return {str(row["_id"]) async for row in db[MATERIAL_DELETIONS].find({}, {"_id": 1})}


async def _visible_materials(db, rows) -> list:
    hidden = await _hidden_material_keys(db)
    return [row for row in (rows if isinstance(rows, list) else [])
            if isinstance(row, dict) and not (_material_keys(row) & hidden)]


@router.get("/materials/hidden")
async def hidden_materials(_mentor=Depends(require_mentor)):
    keys = sorted(await _hidden_material_keys(get_db()))
    return JSONResponse({"hiddenKeys": keys}, headers={"Cache-Control": "no-store"})


class ClearOldContentBody(BaseModel):
    confirm: str = ""
    dryRun: bool = True
    # Snapshot of the sheet-backed mentor view, if any rows have not synced yet.
    sheetAnnouncements: list[dict] = Field(default_factory=list, max_length=5000)
    sheetMaterials: list[dict] = Field(default_factory=list, max_length=5000)


@router.post("/content/clear-old")
async def clear_old_app_content(body: ClearOldContentBody, mentor=Depends(require_mentor)):
    if body.confirm != "CLEAR_OLD_APP_CONTENT_ONLY":
        raise HTTPException(status_code=400, detail="Explicit content-only confirmation is required.")
    db = get_db()
    shared = await db[DASHBOARD_SHARED].find_one({"_id": "shared"}) or {}
    announcements = list(shared.get("announcements") or []) + body.sheetAnnouncements
    materials = list(shared.get("notes") or []) + body.sheetMaterials
    personal = []
    async for doc in db[DASHBOARD_STUDENTS].find({}, {"studentId": 1, "notes": 1}):
        notes = doc.get("notes") if isinstance(doc.get("notes"), list) else []
        if notes:
            personal.append({"studentId": doc.get("studentId"), "notes": notes})
            materials.extend(notes)
    ann_ids = {str(x.get("id") or "").strip() for x in announcements if isinstance(x, dict)} - {""}
    keys = set().union(*(_material_keys(x) for x in materials)) if materials else set()
    # A row without stable identity could reappear after sync: stop, do not guess.
    if any(not _material_keys(x) for x in materials) or any(not isinstance(x, dict) or not str(x.get("id") or "").strip() for x in announcements):
        raise HTTPException(status_code=409, detail="Some content has no stable ID. Reset stopped; no content was changed.")
    counts = {"announcementIds": len(ann_ids), "sharedMaterialRows": len(shared.get("notes") or []),
              "sheetMaterialRows": len(body.sheetMaterials), "personalMaterialRows": sum(len(x["notes"]) for x in personal),
              "materialIdentityKeys": len(keys)}
    if body.dryRun:
        return {"ok": True, "dryRun": True, "counts": counts}
    reset_id = "content-reset-" + uuid.uuid4().hex
    now = _now()
    # Archive content only. No logs, scores, accounts, targets or Drive files touched.
    await db[CONTENT_RESET_ARCHIVE].insert_one({"_id": reset_id, "createdAt": now,
        "createdBy": mentor.get("sub") or "mentor", "announcements": announcements,
        "sharedMaterials": shared.get("notes") or [], "sheetMaterials": body.sheetMaterials, "counts": counts})
    for index, doc in enumerate(personal):
        await db[CONTENT_RESET_ARCHIVE].insert_one({"_id": reset_id + ":" + str(index), "resetId": reset_id, **doc})
    for aid in sorted(ann_ids):
        await db[ANNOUNCEMENT_DELETIONS].update_one({"_id": aid},
            {"$setOnInsert": {"deletedAt": now, "deletedBy": mentor.get("sub") or "mentor", "resetId": reset_id}}, upsert=True)
    for key in sorted(keys):
        await db[MATERIAL_DELETIONS].update_one({"_id": key},
            {"$setOnInsert": {"hiddenAt": now, "resetId": reset_id}}, upsert=True)
    return {"ok": True, "dryRun": False, "resetId": reset_id, "counts": counts,
            "localNotificationsCleared": False, "driveFilesDeleted": False,
            "protectedDataUnchanged": True}


PERSONAL_ACTIONS = {
    "getStats": "stats",
    "getStudyLog": "studyLog",
    "getWeeklyReports": "reports",
    "getStudentMentorNotes": "mentorNotes",
    "getStudentFeedback": "feedback",
}
SHARED_ACTIONS = {
    "getAnnouncements": "announcements",
    "getLeaderboard": "leaderboard",
}

IST = timezone(timedelta(hours=5, minutes=30))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _today() -> str:
    return datetime.now(IST).date().isoformat()


TRACKER_SHEET_ID = os.environ.get(
    "TRACKER_SHEET_ID",
    "1oYYodP_XcbJOjrP5c4PirQDCnl54NFyPUbf7lwM1Ycc",
).strip()
TRACKER_FORM_SHEET = os.environ.get("TRACKER_FORM_SHEET", "Form responses 1").strip()
# Leaderboard freshness. Students read a stored snapshot through the frozen app,
# which cannot ask for a refresh, so freshness must not depend on a submission
# happening or on anyone pressing a button: any read that finds the snapshot older
# than this rebuilds it, at most one rebuild at a time.
LEADERBOARD_MAX_AGE_SECONDS = int(os.environ.get("LEADERBOARD_MAX_AGE_SECONDS", "90"))
LEADERBOARD_REBUILD_LOCK_SECONDS = int(os.environ.get("LEADERBOARD_REBUILD_LOCK_SECONDS", "30"))
LEADERBOARD_REBUILD_CLAIM = "leaderboard_rebuild_claim"

TRACKER_HISTORY_FLOOR = date.fromisoformat(
    os.environ.get("TRACKER_HISTORY_FLOOR", "2026-09-28").strip()
)


def _parse_tracker_day(value: Any) -> Optional[date]:
    """Read an ISO or Google-Sheets India date without timezone drift."""
    text = str(value or "").strip()
    if not text:
        return None
    for fmt, length in (
        ("%Y-%m-%d", 10),
        ("%d/%m/%Y", 10),
        ("%d/%m/%Y %H:%M:%S", 19),
        ("%Y-%m-%d %H:%M:%S", 19),
        ("%a %b %d %Y", 15),
    ):
        try:
            return datetime.strptime(text[:length], fmt).date()
        except ValueError:
            continue
    match = re.match(r"^(\d{4})-(\d{2})-(\d{2})", text)
    if match:
        try:
            return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        except ValueError:
            return None
    return None


def _parse_day_range(from_value: Any, to_value: Any) -> tuple[date, date]:
    """Validate an optional from/to day range; default = last 20 days (today inclusive)."""
    today = datetime.now(IST).date()
    end = _parse_tracker_day(to_value) if str(to_value or "").strip() else None
    start = _parse_tracker_day(from_value) if str(from_value or "").strip() else None
    if str(to_value or "").strip() and not end:
        raise HTTPException(status_code=400, detail="to must be a valid date (YYYY-MM-DD).")
    if str(from_value or "").strip() and not start:
        raise HTTPException(status_code=400, detail="from must be a valid date (YYYY-MM-DD).")
    end = end or today
    start = start or (end - timedelta(days=19))
    if start > end:
        raise HTTPException(status_code=400, detail="from must be on or before to.")
    if (end - start).days > 93:
        raise HTTPException(status_code=400, detail="Date range cannot exceed 93 days.")
    return start, end


def _header_key(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").strip().lower()).strip()


def _tracker_submission_day(study_value: Any, timestamp_value: Any) -> Optional[date]:
    study_day = _parse_tracker_day(study_value)
    timestamp_day = _parse_tracker_day(timestamp_value)
    # A broken browser/date control can serialize an epoch date such as 1970.
    # Prefer the form timestamp when the supplied study date is implausibly far
    # away, rather than losing a genuine submission or assigning it to 1970.
    if study_day and timestamp_day and abs((timestamp_day - study_day).days) > 366:
        return timestamp_day
    return study_day or timestamp_day


def _fetch_tracker_submissions_sync() -> list[dict]:
    """Read the complete tracker form history; this endpoint never writes to Sheets."""
    if not TRACKER_SHEET_ID:
        raise RuntimeError("Tracker sheet is not configured.")
    url = f"https://docs.google.com/spreadsheets/d/{TRACKER_SHEET_ID}/gviz/tq"
    response = requests.get(
        url,
        params={"tqx": "out:csv", "sheet": TRACKER_FORM_SHEET, "_": str(int(datetime.now().timestamp()))},
        headers={"User-Agent": "UPM-mentor-tracker-report/1.0"},
        timeout=20,
    )
    response.raise_for_status()
    reader = csv.DictReader(io.StringIO(response.content.decode("utf-8-sig")))
    fields = reader.fieldnames or []
    by_key = {_header_key(name): name for name in fields}

    def column(*aliases: str) -> Optional[str]:
        for alias in aliases:
            match = by_key.get(_header_key(alias))
            if match:
                return match
        return None

    id_col = column("Student ID", "StudentId")
    timestamp_col = column("Timestamp")
    study_date_col = column("Study Date")
    hours_col = column("Total Study Hours", "Study Hours", "Hours")
    reason_col = column("What was the main reason you couldn't study today?", "Reason")
    subjects_col = column("Which subjects did you study today?", "Subjects")
    tomorrow_col = column("What is your target for tomorrow?", "Tomorrow Target")
    support_col = column("Do you need mentor support?", "Mentor Support")
    proof_col = column("Upload today's study proof", "Study Proof", "Proof")
    if not id_col or not timestamp_col:
        raise RuntimeError("Tracker sheet columns could not be identified.")

    submissions = []
    for row in reader:
        sid = normalize_student_id(row.get(id_col) or "")
        timestamp = str(row.get(timestamp_col) or "").strip()
        day = _tracker_submission_day(
            row.get(study_date_col) if study_date_col else "",
            timestamp,
        )
        if not sid or not day:
            continue
        try:
            hours = float(re.sub(r"[^0-9.]+", "", str(row.get(hours_col) or ""))) if hours_col else 0.0
        except ValueError:
            hours = 0.0
        submissions.append({
            "studentId": sid,
            "date": day,
            "hours": max(0.0, hours),
            "subjects": str(row.get(subjects_col) or "").strip() if subjects_col else "",
            "tomorrowTarget": str(row.get(tomorrow_col) or "").strip() if tomorrow_col else "",
            "reason": str(row.get(reason_col) or "").strip() if reason_col else "",
            "mentorSupport": str(row.get(support_col) or "").strip() if support_col else "",
            "proofUrl": str(row.get(proof_col) or "").strip() if proof_col else "",
            "submissionTime": timestamp,
            "source": "form",
        })
    return submissions


SOLVED_QUESTION_SUBJECTS: tuple[str, ...] = (
    "Accounts",
    "Law",
    "DT",
    "GST",
    "Costing",
    "Audit",
    "FM",
    "SM",
)

SUBJECT_GROUP_KEY: dict[str, str] = {
    "Accounts": "group1",
    "Law": "group1",
    "DT": "group1",
    "GST": "group1",
    "Costing": "group2",
    "Audit": "group2",
    "FM": "group2",
    "SM": "group2",
}

_SOLVED_SUBJECT_ALIASES: dict[str, str] = {
    "accounts": "Accounts",
    "account": "Accounts",
    "advaccounts": "Accounts",
    "advancedaccounting": "Accounts",
    "law": "Law",
    "corporatelaw": "Law",
    "dt": "DT",
    "directtax": "DT",
    "directtaxation": "DT",
    "incometax": "DT",
    "gst": "GST",
    "indirecttax": "GST",
    "indirecttaxation": "GST",
    "idt": "GST",
    "costing": "Costing",
    "cost": "Costing",
    "cma": "Costing",
    "audit": "Audit",
    "auditing": "Audit",
    "fm": "FM",
    "financialmanagement": "FM",
    "sm": "SM",
    "strategicmanagement": "SM",
}


def _canonical_solved_subject(value: Any) -> str:
    key = re.sub(r"[^a-z0-9]+", "", str(value or "").strip().lower())
    return _SOLVED_SUBJECT_ALIASES.get(key, "")


def _resolve_mentor_proof_url(proof_url: Any) -> str:
    raw = str(proof_url or "").strip()
    if not raw:
        return ""
    if raw.startswith(("https://", "http://")):
        return raw
    if raw.startswith("/api/proof-file"):
        match = re.search(r"[?&]fileId=([A-Za-z0-9_-]{5,200})", raw)
        if match:
            return f"https://drive.google.com/file/d/{match.group(1)}/view"
    return raw


def _normalize_solved_questions(raw: Any) -> dict[str, dict]:
    """Normalize student subject-wise solved question counts and sheet metadata."""
    collected: dict[str, dict] = {}
    items: list[tuple[Any, Any]] = []
    if isinstance(raw, dict):
        items = list(raw.items())
    elif isinstance(raw, list):
        for entry in raw:
            if isinstance(entry, dict):
                items.append((entry.get("subject"), entry))

    for subj_raw, val in items:
        subj = _canonical_solved_subject(subj_raw)
        if not subj:
            continue
        count_val: Any = val
        sheet_name = ""
        proof_url = ""
        chapter_id = ""
        notes_text = ""
        if isinstance(val, dict):
            count_val = val.get("count") if val.get("count") is not None else val.get("questions")
            sheet_name = str(
                val.get("sheetName") or val.get("chapterName") or val.get("topic") or ""
            ).strip()[:160]
            proof_url = str(val.get("proofUrl") or val.get("sheetUrl") or "").strip()[:500]
            chapter_id = str(val.get("chapterId") or "").strip()[:64]
            notes_text = str(val.get("notes") or "").strip()[:300]
        try:
            parsed = int(round(float(count_val)))
        except (TypeError, ValueError):
            continue
        count = max(0, min(500, parsed))
        entry_out: dict[str, Any] = {"count": count}
        if sheet_name:
            entry_out["sheetName"] = sheet_name
        if proof_url:
            entry_out["proofUrl"] = proof_url
        if chapter_id:
            entry_out["chapterId"] = chapter_id
        if notes_text:
            entry_out["notes"] = notes_text
        collected[subj] = entry_out

    return {subj: collected[subj] for subj in SOLVED_QUESTION_SUBJECTS if subj in collected}


def _merge_day_solved_questions(rows: list[dict]) -> dict[str, dict]:
    """Combine same-day submissions for a student without double-counting updates.

    Mongo ``studyLog`` stores newest entries first; when ``submittedAt`` is present
    on multiple same-day entries we keep the latest timestamp per subject.
    """
    merged: dict[str, tuple[str, dict]] = {}
    for idx, row in enumerate(rows):
        sq = _normalize_solved_questions(row.get("solvedQuestions"))
        stamp = str(row.get("submittedAt") or row.get("submissionTime") or "")
        # Earlier index in mongo_rows = newer entry when timestamps tie/empty.
        rank_key = f"{stamp}|{999999 - idx:06d}"
        for subj, detail in sq.items():
            prev = merged.get(subj)
            if prev is None or rank_key > prev[0]:
                enriched = dict(detail)
                if enriched.get("proofUrl"):
                    enriched["mentorProofUrl"] = _resolve_mentor_proof_url(enriched.get("proofUrl"))
                merged[subj] = (rank_key, enriched)
    return {subj: merged[subj][1] for subj in SOLVED_QUESTION_SUBJECTS if subj in merged}


def _student_group_bucket(group_value: Any) -> str:
    text = str(group_value or "").strip().lower()
    if "both" in text or ("1" in text and "2" in text) or ("i" in text and "ii" in text and "group" in text):
        return "both"
    if re.search(r"\b(group\s*1|group\s*i|g1)\b", text):
        return "group1"
    if re.search(r"\b(group\s*2|group\s*ii|g2)\b", text):
        return "group2"
    return "unassigned"


def _matches_group_filter(student_group: Any, requested_group: str) -> bool:
    req = str(requested_group or "All Groups").strip().lower()
    if req in {"", "all", "all groups"}:
        return True
    bucket = _student_group_bucket(student_group)
    if req in {"both", "both groups"}:
        return bucket == "both"
    if req in {"group1", "group 1", "group i"}:
        return bucket == "group1"
    if req in {"group2", "group 2", "group ii"}:
        return bucket == "group2"
    return str(student_group or "").strip().lower() == req


def _subject_applicable_to_group(subject: str, student_group: Any) -> bool:
    target_group = SUBJECT_GROUP_KEY.get(subject)
    if not target_group:
        return True
    bucket = _student_group_bucket(student_group)
    if bucket in {"both", "unassigned"}:
        return True
    return bucket == target_group


async def _fetch_mongo_tracker_submissions(db) -> list[dict]:
    """Read app tracker/study-log rows already persisted in Mongo."""
    submissions = []
    async for doc in db[DASHBOARD_STUDENTS].find({}, {"studentId": 1, "studyLog": 1}):
        sid = normalize_student_id(doc.get("studentId") or "")
        if not sid:
            continue
        for row in doc.get("studyLog") or []:
            if not isinstance(row, dict):
                continue
            day = _parse_tracker_day(row.get("date") or "")
            if not day:
                continue
            try:
                hours = max(0.0, float(row.get("hours") or 0))
            except (TypeError, ValueError):
                hours = 0.0
            solved_questions = _normalize_solved_questions(row.get("solvedQuestions"))
            submissions.append({
                "studentId": sid,
                "date": day,
                "hours": hours,
                "subjects": str(row.get("topic") or "").strip(),
                "tomorrowTarget": str(row.get("tomorrowTarget") or "").strip(),
                "reason": str(row.get("reason") or "").strip(),
                "mentorSupport": str(row.get("mentorSupport") or "").strip(),
                "proofUrl": str(row.get("proof") or "").strip(),
                "submissionTime": str(row.get("submittedAt") or "").strip(),
                "submittedAt": str(row.get("submittedAt") or "").strip(),
                "solvedQuestions": solved_questions,
                "totalSolved": sum(int(v.get("count") or 0) for v in solved_questions.values()),
                "source": "mongo",
            })
    return submissions


def _fetch_tracker_roster_sync() -> list[dict]:
    """Read only non-sensitive roster columns from the authoritative Students sheet."""
    if not TRACKER_SHEET_ID:
        raise RuntimeError("Tracker sheet is not configured.")
    url = f"https://docs.google.com/spreadsheets/d/{TRACKER_SHEET_ID}/gviz/tq"
    response = requests.get(
        url,
        params={
            "tqx": "out:csv",
            "sheet": "Students",
            # Never fetch email, password or access-control columns.
            "tq": "select A,B,E,F,G",
            "_": str(int(datetime.now().timestamp())),
        },
        headers={"User-Agent": "UPM-mentor-tracker-roster/1.0"},
        timeout=20,
    )
    response.raise_for_status()
    reader = csv.DictReader(io.StringIO(response.content.decode("utf-8-sig")))
    rows = []
    for row in reader:
        sid = normalize_student_id(row.get("Student ID") or "")
        if not sid:
            continue
        rows.append({
            "studentId": sid,
            "studentName": str(row.get("Student Name") or sid).strip() or sid,
            "group": str(row.get("Group") or "Unassigned").strip() or "Unassigned",
            "attempt": str(row.get("Attempt") or "").strip(),
            "batch": str(row.get("Batch") or "Unassigned").strip() or "Unassigned",
        })
    return rows


def _merge_tracker_roster(accounts: list[dict], sheet_rows: list[dict]) -> list[dict]:
    """Use Sheet ID/name/cohort metadata while retaining Mongo joining dates."""
    if not sheet_rows:
        return accounts
    mongo_by_id = {
        normalize_student_id(account.get("studentId") or ""): account
        for account in accounts
        if normalize_student_id(account.get("studentId") or "")
    }
    merged = []
    for sheet_row in sheet_rows:
        sid = normalize_student_id(sheet_row.get("studentId") or "")
        base = dict(mongo_by_id.get(sid) or {})
        base.update(sheet_row)
        base["studentId"] = sid
        merged.append(base)
    return merged


async def _tracker_roster(accounts: list[dict]) -> tuple[list[dict], str]:
    try:
        sheet_rows = await asyncio.to_thread(_fetch_tracker_roster_sync)
    except Exception:
        return accounts, "Mongo fallback"
    # An empty/malformed Sheet response also retains Mongo accounts in the
    # merger. Report that fallback honestly instead of claiming Sheet truth.
    if not sheet_rows:
        return accounts, "Mongo fallback"
    return _merge_tracker_roster(accounts, sheet_rows), "Students Sheet"


def _full_tracker_history_start(
    accounts: list[dict],
    submissions: list[dict],
    today: date,
) -> date:
    """Earliest genuine joining/submission date for the Jan 2027 roster.

    Students with a valid joinedOn still begin on their own date in the report.
    A submission date is also considered so rows with missing joinedOn do not
    lose genuine tracker history from before the earliest known joining date.
    """
    roster_ids = {
        normalize_student_id(account.get("studentId") or "")
        for account in accounts
        if not account.get("master")
        and not _is_removed(account)
        and _attempt_ym(account.get("attempt") or "", account.get("batch") or "") == (2027, 1)
    }
    roster_ids.discard("")
    candidates = []
    for account in accounts:
        sid = normalize_student_id(account.get("studentId") or "")
        if sid not in roster_ids:
            continue
        joined = _parse_tracker_day(account.get("joinedOn") or "")
        if joined and joined <= today:
            candidates.append(joined)
    for row in submissions:
        sid = normalize_student_id(row.get("studentId") or "")
        day = row.get("date")
        if sid in roster_ids and isinstance(day, date) and day <= today:
            candidates.append(day)
    return min(candidates) if candidates else today


def _ist_day_from_ms(value: Any) -> Optional[date]:
    """Epoch milliseconds from an app client -> IST calendar date."""
    try:
        ms = float(value)
    except (TypeError, ValueError):
        return None
    if ms <= 0:
        return None
    if ms > 1e12:  # already milliseconds; guard against seconds being passed
        ms = ms
    try:
        stamp = datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None
    return stamp.astimezone(IST).date()


async def _mcq_days_by_student(db) -> dict:
    """Real MCQ performance per student, keyed by IST day.

    Uses the attempts the app already syncs (``student_mcq_attempts``), so the MCQ
    component of the composite score is genuine data rather than a guess.
    """
    totals: dict = {}
    async for row in db[STUDENT_MCQ_ATTEMPTS].find(
        {}, {"studentId": 1, "completedAt": 1, "score": 1, "total": 1}
    ):
        sid = normalize_student_id(row.get("studentId") or "")
        day = _ist_day_from_ms(row.get("completedAt"))
        if not sid or not day:
            continue
        try:
            total = int(row.get("total") or 0)
            score = int(row.get("score") or 0)
        except (TypeError, ValueError):
            continue
        if total <= 0:
            continue
        by_day = totals.setdefault(sid, {})
        bucket = by_day.setdefault(day, [0, 0])
        bucket[0] += max(0, total)
        bucket[1] += max(0, min(score, total))
    return totals


def _tracker_cohort_accounts(accounts: list) -> list:
    """Jan 2027 cohort, master and removed accounts excluded. Same rule as the tracker."""
    return [
        account for account in accounts
        if not account.get("master")
        and not _is_removed(account)
        and _attempt_ym(account.get("attempt") or "", account.get("batch") or "") == (2027, 1)
    ]


async def _ranking_activities(db, accounts: list, include_sheets: bool = False) -> tuple[list, dict]:
    """Build per-student ranking inputs.

    Hours: the greater of the Mongo study-log total and the legacy Form total for
    each student/day, mirroring the day view so the same submission is never
    counted twice. Submissions: a day counts if either source has a row.

    ``include_sheets`` is False for the stored rebuild that runs inside student
    writes: that path must stay Mongo-only so a slow or unavailable Google Sheets
    can never slow down a student submitting their study log. The mentor endpoint
    passes True, where authoritative Sheet names and full legacy history matter.
    """
    cohort = _tracker_cohort_accounts(accounts)
    mongo_rows = await _fetch_mongo_tracker_submissions(db)
    if include_sheets:
        try:
            form_rows = await asyncio.to_thread(_fetch_tracker_submissions_sync)
            form_ok = True
        except Exception:
            form_rows = []
            form_ok = False
    else:
        form_rows = []
        form_ok = False

    hours: dict = {}
    submitted: dict = {}
    for row in list(mongo_rows) + list(form_rows):
        sid = normalize_student_id(row.get("studentId") or "")
        day = row.get("date")
        if not sid or not isinstance(day, date):
            continue
        try:
            value = max(0.0, float(row.get("hours") or 0))
        except (TypeError, ValueError):
            value = 0.0
        submitted.setdefault(sid, set()).add(day)
        per_student = hours.setdefault(sid, {})
        source = row.get("source") or "form"
        bucket = per_student.setdefault(day, {})
        bucket[source] = max(bucket.get(source, 0.0), value)

    mcq = await _mcq_days_by_student(db)
    verified_mcq = await _verified_daily_days(db)

    activities = []
    for account in cohort:
        sid = normalize_student_id(account.get("studentId") or "")
        if not sid:
            continue
        hours_by_date = {}
        for day, by_source in (hours.get(sid) or {}).items():
            hours_by_date[day] = max(by_source.values()) if by_source else 0.0
        attempted = 0
        correct = 0
        for _, (total, score) in (mcq.get(sid) or {}).items():
            attempted += total
            correct += score
        activities.append(ranking_lib.StudentActivity(
            student_id=sid,
            name=str(account.get("studentName") or "").strip() or sid,
            batch=str(account.get("batch") or "").strip(),
            group=str(account.get("group") or "").strip(),
            attempt=str(account.get("attempt") or "").strip(),
            joined_on=_parse_tracker_day(account.get("joinedOn") or ""),
            hours_by_date=hours_by_date,
            submitted_dates=set(submitted.get(sid) or set()),
            questions_attempted=attempted,
            questions_correct=correct,
            verified_mcq_by_date=verified_mcq.get(sid, {}),
            mcq_by_date=mcq.get(sid) or {},
        ))
    return activities, {
        "mongoRows": len(mongo_rows),
        "formRows": len(form_rows),
        "formRead": form_ok,
        "cohort": len(activities),
    }


def _ranking_row(ranking, display: dict) -> dict:
    """One leaderboard row.

    ``display`` carries the period-independent figures the shipped app/APK always
    renders (weekly hours, total hours, streak); ``ranking`` supplies the rank and
    score for the period being requested.
    """
    return {
        # --- keys the shipped app/APK already reads: keep names and meanings ---
        "studentId": ranking.student_id,
        "studentName": ranking.name,
        "weeklyHours": round(float(display.get("weeklyHours") or 0), 1),
        "totalHours": round(float(display.get("totalHours") or 0), 2),
        "streak": int(display.get("streak") or 0),
        "status": "Active" if display.get("active") else "Inactive",
        # --- ranking fields ---
        "rank": ranking.rank,
        "score": ranking.score,
        "hours": round(ranking.hours, 2),
        "hoursPerDay": ranking.hours_per_day,
        "mcqAccuracy": ranking.accuracy,
        "attendance": round(ranking.attendance_rate * 100),
        "submittedDays": ranking.submitted_days,
        "expectedDays": ranking.expected_days,
        "batch": ranking.batch,
        "group": ranking.group,
        "breakdown": ranking.breakdown,
        "mcqUsed": ranking.mcq_used,
        "components": list(ranking.components or []),
        "notRankedReason": ranking.not_ranked_reason,
    }


def _global_positions(segments: dict) -> dict:
    """student_id -> position when every segment is merged into one list.

    The student app reads a single cross-batch list with a rank column and no batch
    column, so the student-facing number has to be unique across the whole cohort.
    Per-batch ranks would print the same number twice in that list.

    Students who are not ranked yet (not enrolled in the window) are excluded —
    ``rank_segment`` deliberately keeps them at 0, and handing them a merged
    position here would contradict that on every surface that reads it.
    """
    flat = [row for rows in segments.values() for row in rows
            if row.not_ranked_reason is None]
    flat.sort(key=ranking_lib.sort_key)
    return {row.student_id: index for index, row in enumerate(flat, start=1)}


def _ranked_segments(activities: list, period: str, segment_by: str, today: date) -> dict:
    start, end = ranking_lib.period_window(period, today, TRACKER_HISTORY_FLOOR)
    return ranking_lib.rank_segments(
        activities, start, end, period, segment_by, TRACKER_HISTORY_FLOOR
    )


def _activity_streak(activity, today: date) -> int:
    """Consecutive days with a submitted tracker row, ending today or yesterday.

    Computed live from the activity so a student who stops submitting sees their
    streak decay instead of freezing at whatever their last write left behind.
    """
    days = getattr(activity, "submitted_dates", None) or set()
    if not days:
        return 0
    day = today if today in days else today - timedelta(days=1)
    if day not in days:
        return 0
    count = 0
    while day in days:
        count += 1
        day -= timedelta(days=1)
    return count


def _week_dates(today: date) -> tuple[str, str]:
    """Current calendar week as display dates: Sunday..Saturday (ISO).

    Anchored in week_window so the board, the Reports tab and the mentor's export
    cannot drift to different weeks.
    """
    start = week_start_of(today)
    return start.isoformat(), (start + timedelta(days=6)).isoformat()


def _display_fields(activities: list, today: date, streaks: dict) -> dict:
    """Weekly/total hours per student, for the columns the clients always show."""
    weekly = ranking_lib.period_window("weekly", today, TRACKER_HISTORY_FLOOR)
    overall = ranking_lib.period_window("overall", today, TRACKER_HISTORY_FLOOR)
    display = {}
    for activity in activities:
        weekly_row = ranking_lib.score_student(activity, *weekly, "weekly", TRACKER_HISTORY_FLOOR)
        overall_row = ranking_lib.score_student(activity, *overall, "overall", TRACKER_HISTORY_FLOOR)
        streak = _activity_streak(activity, today)
        if weekly_row.is_active:
            # Active students keep the larger of the two: the activity-based count
            # misses legacy Google-Form-only days, and their own writes keep the
            # stored streak fresh anyway. Inactive students fall to the computed
            # value so a stale streak cannot linger forever on the board.
            streak = max(streak, int(streaks.get(activity.student_id) or 0))
        display[activity.student_id] = {
            "weeklyHours": weekly_row.hours,
            "totalHours": overall_row.hours,
            "streak": streak,
            "active": weekly_row.is_active,
        }
    return display


TRACKER_CONFIG = "tracker_config"
# Batch 2 coaching began 5 Oct 2026 (owner-confirmed). Other batches stay unset
# until the mentor configures them; per-student joinedOn/override still applies.
DEFAULT_BATCH_STARTS = {"Before Result Batch 2": "2026-10-05"}


async def backfill_missing_joined_on(db=None) -> dict:
    """Fill missing joinedOn so recent joiners don't inherit the batch start.

    The Students sheet has no join-date column, so joinedOn lives only in Mongo
    and older imports left it blank. Evidence, in order of reliability:
    * the account's createdAt (IST day the student was added to the app), and
    * any tracker activity that predates it (bulk-imported rosters keep their
      first activity day visible).
    The +1-day tracker rule then starts the student the day after the derived
    join date. Idempotent: only accounts with an empty/missing joinedOn change.
    """
    db = db or get_db()
    rows = await db[STUDENT_ACCOUNTS].find(
        {}, {"_id": 0, "studentId": 1, "createdAt": 1, "joinedOn": 1}
    ).to_list(length=5000)
    blank = [a for a in rows if not str(a.get("joinedOn") or "").strip()]
    if not blank:
        return {"fixed": 0, "candidates": 0}

    first_activity: dict[str, date] = {}

    def _note(sid, day):
        if sid and day and (sid not in first_activity or day < first_activity[sid]):
            first_activity[sid] = day

    async for doc in db[DASHBOARD_STUDENTS].find({}, {"studentId": 1, "studyLog": 1}):
        sid = normalize_student_id(doc.get("studentId") or "")
        for row in doc.get("studyLog") or []:
            if isinstance(row, dict):
                _note(sid, _parse_tracker_day(row.get("date") or ""))
    try:
        form_rows = await asyncio.to_thread(_fetch_tracker_submissions_sync)
    except Exception:
        form_rows = []
    for row in form_rows:
        _note(normalize_student_id(row.get("studentId") or ""), row.get("date"))

    fixed = 0
    today = datetime.now(IST).date()
    for account in blank:
        sid = normalize_student_id(account.get("studentId") or "")
        if not sid:
            continue
        created = account.get("createdAt")
        created_day = None
        if isinstance(created, datetime):
            stamp = created if created.tzinfo else created.replace(tzinfo=timezone.utc)
            created_day = stamp.astimezone(IST).date()
        elif created:
            created_day = _parse_tracker_day(created)
        if created_day and created_day > today:
            created_day = today
        activity = first_activity.get(sid)
        if activity and created_day and activity < created_day:
            # Bulk-import artifact: they were active before this account row
            # existed. The +1 rule skips the join day, so derive the join day as
            # the day before their first activity to keep that day visible.
            joined = activity - timedelta(days=1)
        elif created_day:
            joined = created_day
        else:
            continue
        await db[STUDENT_ACCOUNTS].update_one(
            {"studentId": sid},
            {"$set": {"joinedOn": joined.isoformat()}},
        )
        fixed += 1
    return {"fixed": fixed, "candidates": len(blank)}


async def _tracker_start_config(db, create_if_missing: bool = True) -> dict:
    """Read (and lazily create) the tracker start-date configuration."""
    cfg = await db[TRACKER_CONFIG].find_one({"_id": "config"})
    if not cfg:
        cfg = {"_id": "config", "batchStarts": dict(DEFAULT_BATCH_STARTS), "overrides": {}}
        if create_if_missing:
            await db[TRACKER_CONFIG].update_one({"_id": "config"}, {"$set": cfg}, upsert=True)
    return {
        "batchStarts": cfg.get("batchStarts") or {},
        "overrides": cfg.get("overrides") or {},
    }


def _effective_tracker_start(account: dict, cfg: dict) -> tuple:
    """Per-student tracker start = manual override > max(joinedOn + 1, batch start).

    Owner rule (2026-10-13): the day a student joins is never tracked — their
    tracker shows from the NEXT day. Students who were already in the cohort
    when their batch started always begin on the batch start day, so a joining
    date earlier than the batch start never pulls the grid forward.

    Returns (start_date|None, source|None) where source is one of
    "override" / "joined" / "batch".
    """
    sid = normalize_student_id(account.get("studentId") or "")
    override = _parse_tracker_day((cfg.get("overrides") or {}).get(sid) or "")
    if override:
        return override, "override"
    joined = _parse_tracker_day(account.get("joinedOn") or "")
    batch = str(account.get("batch") or "").strip()
    batch_start = _parse_tracker_day((cfg.get("batchStarts") or {}).get(batch) or "")
    joined_start = joined + timedelta(days=1) if joined else None
    candidates = [day for day in (joined_start, batch_start) if day]
    if not candidates:
        return None, None
    start = max(candidates)
    from_join = bool(joined_start) and (not batch_start or joined_start > batch_start)
    return start, ("joined" if from_join else "batch")


def _build_missed_tracker_report(
    accounts: list[dict],
    submissions: list[dict],
    from_day: date,
    to_day: date,
    use_submission_start_for_missing_joined: bool = False,
    cfg: dict | None = None,
    attendance: dict | None = None,
) -> dict:
    submitted_by_student: dict[str, set[date]] = {}
    for row in submissions:
        sid = normalize_student_id(row.get("studentId") or "")
        day = row.get("date")
        if sid and isinstance(day, date) and from_day <= day <= to_day:
            submitted_by_student.setdefault(sid, set()).add(day)

    items = []
    roster_count = 0
    for account in accounts:
        # Access-off students are skipped: they cannot log in or submit, so
        # keeping them here showed "missed" every day (owner, 14 Oct 2026).
        if account.get("master") or _is_removed(account) or _access_blocked(account) or _attempt_ym(account.get("attempt") or "", account.get("batch") or "") != (2027, 1):
            continue
        sid = normalize_student_id(account.get("studentId") or "")
        if not sid:
            continue
        roster_count += 1
        joined = _parse_tracker_day(account.get("joinedOn") or "")
        effective_start, start_source = _effective_tracker_start(account, cfg or {})
        if effective_start:
            # A student is never expected before their own start date, which is
            # the later of their joining date and their batch's start date
            # (or a manual mentor override).
            expected_from = max(from_day, effective_start)
        elif use_submission_start_for_missing_joined:
            expected_from = min(submitted_by_student.get(sid, set()), default=from_day)
        else:
            expected_from = from_day
        expected_dates = []
        if expected_from <= to_day:
            expected_dates = [
                expected_from + timedelta(days=offset)
                for offset in range((to_day - expected_from).days + 1)
            ]
        submitted = submitted_by_student.get(sid, set())
        submitted_dates = [day for day in expected_dates if day in submitted]
        # Leave / absent days are excluded from "missed" but still listed, so the
        # mentor sees a reason instead of an unexplained gap.
        leave_dates = [
            day
            for day in expected_dates
            if day not in submitted
            and str((attendance or {}).get((sid, day), {}).get("kind") or "") == "leave"
        ]
        absent_dates = [
            day
            for day in expected_dates
            if day not in submitted
            and str((attendance or {}).get((sid, day), {}).get("kind") or "") == "absent"
        ]
        excused_dates = set(leave_dates) | set(absent_dates)
        missed_dates = [
            day for day in expected_dates if day not in submitted and day not in excused_dates
        ]
        items.append({
            "studentId": sid,
            "studentName": str(account.get("studentName") or sid).strip() or sid,
            # Access state per row so the batch/date grid can flip it inline.
            "accessEnabled": account.get("accessEnabled") is not False,
            "accessReason": account.get("accessReason") or "",
            "group": str(account.get("group") or "Unassigned").strip() or "Unassigned",
            "batch": str(account.get("batch") or "Unassigned").strip() or "Unassigned",
            "joinedOn": joined.isoformat() if joined else None,
            "effectiveStart": effective_start.isoformat() if effective_start else None,
            "startSource": start_source,
            "expectedFrom": expected_from.isoformat(),
            "expectedDays": len(expected_dates),
            "submittedDays": len(submitted_dates),
            "missedDays": len(missed_dates),
            "submittedDates": [day.isoformat() for day in submitted_dates],
            "missedDates": [day.isoformat() for day in missed_dates],
            "leaveDays": len(leave_dates),
            "absentDays": len(absent_dates),
            "leaveDates": [day.isoformat() for day in leave_dates],
            "absentDates": [day.isoformat() for day in absent_dates],
            # Per-day detail (kind + reason + record id) so the tracker grid can
            # show "A"/"L" with a reason tooltip and cancel straight from a cell.
            "excuseDetails": [
                {
                    "date": day.isoformat(),
                    "kind": str((attendance or {}).get((sid, day), {}).get("kind") or ""),
                    "reason": str((attendance or {}).get((sid, day), {}).get("reason") or ""),
                    "recordId": str((attendance or {}).get((sid, day), {}).get("recordId") or ""),
                }
                for day in sorted(excused_dates)
            ],
        })

    items.sort(key=lambda row: (-row["missedDays"], row["studentName"].lower(), row["studentId"]))
    students_with_misses = sum(1 for row in items if row["missedDays"] > 0)
    return {
        "attempt": "Jan 2027",
        "from": from_day.isoformat(),
        "to": to_day.isoformat(),
        "dayRule": "Every calendar day",
        "totalCalendarDays": (to_day - from_day).days + 1,
        "rosterCount": roster_count,
        "studentsWithMissedDays": students_with_misses,
        "studentsWithNoMissedDays": max(0, roster_count - students_with_misses),
        "items": items,
    }


def _tracker_days_through(today: date, count: int = 14) -> list[date]:
    return [today - timedelta(days=offset) for offset in range(count - 1, -1, -1)]


def _tracker_day_entry(
    form_rows: list[dict],
    mongo_rows: list[dict],
    selected: date,
    attendance: dict | None = None,
    solved_sheet_rows: list[dict] | None = None,
) -> dict:
    submitted = bool(form_rows or mongo_rows)
    form_hours = sum(float(row.get("hours") or 0) for row in form_rows)
    mongo_hours = sum(float(row.get("hours") or 0) for row in mongo_rows)

    def latest_value(field: str) -> str:
        for row in list(mongo_rows) + list(reversed(form_rows)):
            value = str(row.get(field) or "").strip()
            if value:
                return value
        return ""

    subjects = []
    for row in form_rows + mongo_rows:
        value = str(row.get("subjects") or "").strip()
        if value and value not in subjects:
            subjects.append(value)
    # Solved Sheets submissions live in their own collection (never in
    # studyLog), so the day view must merge them in explicitly or the
    # mentor's Solved column stays empty for every app submission.
    solved_questions = _merge_day_solved_questions(
        list(solved_sheet_rows or []) + list(mongo_rows) + list(reversed(form_rows))
    )
    total_solved = sum(int(v.get("count") or 0) for v in solved_questions.values())
    proof_url = latest_value("proofUrl")
    # present > leave/absent (a submitted log always wins) > missed.
    kind = str((attendance or {}).get("kind") or "")
    if submitted:
        status = "present"
    elif kind in {"leave", "absent"}:
        status = kind
    else:
        status = "missed"
    return {
        "date": selected.isoformat(),
        "submitted": submitted,
        "status": status,
        "excused": status in {"leave", "absent"},
        "attendanceReason": str((attendance or {}).get("reason") or ""),
        "attendanceId": str((attendance or {}).get("recordId") or ""),
        # The same app submission can be mirrored into both stores. Taking the
        # larger source total avoids double-counting while still showing all
        # same-day entries from the authoritative source.
        "hours": round(max(form_hours, mongo_hours), 2),
        "subjects": ", ".join(subjects),
        "tomorrowTarget": latest_value("tomorrowTarget"),
        "reason": latest_value("reason"),
        "mentorSupport": latest_value("mentorSupport"),
        "submissionTime": latest_value("submissionTime"),
        "proofUrl": proof_url,
        "mentorProofUrl": _resolve_mentor_proof_url(proof_url),
        "solvedQuestions": solved_questions,
        "totalSolved": total_solved,
        "sources": sorted({str(row.get("source") or "") for row in form_rows + mongo_rows if row.get("source")}),
    }


@router.get("/leaderboard")
async def mentor_leaderboard(
    period: str = Query("overall"),
    segment: str = Query("batch"),
    batch: Optional[str] = Query(None),
    group: Optional[str] = Query(None),
    attempt: Optional[str] = Query(None),
    refresh: int = Query(0),
    _mentor=Depends(require_mentor),
):
    """Ranked leaderboard computed from live Mongo data.

    Replaces the legacy Apps Script ``leaderboard.list`` call, which returned
    every student with zero stats and no rank at all.
    """
    period = (period or "overall").strip().lower()
    if period not in ranking_lib.PERIODS:
        raise HTTPException(status_code=400, detail="period must be overall, weekly or monthly")
    segment = (segment or "batch").strip().lower()
    if segment not in ranking_lib.SEGMENT_MODES:
        raise HTTPException(status_code=400, detail="segment must be batch, group or batch_group")

    db = get_db()
    if refresh:
        # Push corrected ranks into the stored leaderboard and each student's
        # stats straight away, so installed app clients are fixed without waiting
        # for the next student submission to trigger a rebuild. Mongo-only.
        await _rebuild_leaderboard(db)
    accounts = [account async for account in db[STUDENT_ACCOUNTS].find({}) if not _is_removed(account)]
    roster, roster_source = await _tracker_roster(accounts)
    activities, sources = await _ranking_activities(db, roster, include_sheets=True)

    def keep(activity) -> bool:
        if batch and activity.batch != batch:
            return False
        if group and activity.group != group:
            return False
        if attempt and activity.attempt != attempt:
            return False
        return True

    activities = [a for a in activities if keep(a)]
    today = datetime.now(IST).date()
    streaks = {}
    student_stats = {}
    async for doc in db[DASHBOARD_STUDENTS].find({}, {"studentId": 1, "stats": 1}):
        sid = normalize_student_id(doc.get("studentId") or "")
        if sid:
            stats = doc.get("stats") if isinstance(doc.get("stats"), dict) else {}
            student_stats[sid] = stats
            streaks[sid] = int(stats.get("streak") or 0)
    display = _display_fields(activities, today, streaks)

    start, end = ranking_lib.period_window(period, today, TRACKER_HISTORY_FLOOR)
    segments = _ranked_segments(activities, period, segment, today)

    payload = []
    members_by_key = {}
    for activity in activities:
        # same key the ranking uses, so a member list and its board can never disagree
        members_by_key.setdefault(ranking_lib.segment_key(activity, segment), []).append(activity)

    overall_pos = _global_positions(_ranked_segments(activities, "overall", segment, today))
    weekly_pos = _global_positions(_ranked_segments(activities, "weekly", segment, today))
    week_start, week_end = _week_dates(today)

    for key, rankings in segments.items():
        members = members_by_key.get(key) or []
        coverage = ranking_lib.mcq_coverage(members, start, end, TRACKER_HISTORY_FLOOR)
        entries = []
        for r in rankings:
            entry = _ranking_row(r, display.get(r.student_id) or {})
            entry["rankOverall"] = int(overall_pos.get(r.student_id) or 0)
            entry["rankWeekly"] = int(weekly_pos.get(r.student_id) or 0)
            entry["weekStart"] = week_start
            entry["weekEnd"] = week_end
            entries.append(entry)
        payload.append({
            "key": key,
            "label": key,
            "studentCount": len(rankings),
            "mcqUsed": ranking_lib.mcq_enabled(members, start, end, TRACKER_HISTORY_FLOOR),
            "mcqCoverage": round(coverage, 3),
            "mcqPolicy": ranking_lib.mcq_policy_metadata(start, end)["mcqPolicy"],
            "effectiveWeights": dict(zip(
                ("hours", "mcq", "attendance"),
                ranking_lib.weights(ranking_lib.mcq_enabled(members, start, end, TRACKER_HISTORY_FLOOR)),
            )),
            "entries": entries,
        })

    return JSONResponse(
        {
            "period": period,
            "segment": segment,
            "from": start.isoformat(),
            "to": end.isoformat(),
            "weekStart": week_start,
            "weekEnd": week_end,
            "historyFloor": TRACKER_HISTORY_FLOOR.isoformat(),
            "generatedAt": _now(),
            "source": {"roster": roster_source, "scoring": "mongo", **sources},
            "weights": {
                "hours": ranking_lib.W_HOURS,
                "mcq": ranking_lib.W_MCQ,
                "attendance": ranking_lib.W_ATTENDANCE,
                **ranking_lib.mcq_policy_metadata(start, end),
            },
            "segments": payload,
        },
        headers={"Cache-Control": "no-store"},
    )


@router.get("/leaderboard/weekly-tops")
async def mentor_weekly_tops(
    weeks: int = Query(6, ge=1, le=13),
    segment: str = Query("batch"),
    batch: Optional[str] = Query(None),
    group: Optional[str] = Query(None),
    _mentor=Depends(require_mentor),
):
    """Per-week Top 3 history (weekly composite), newest week first.

    Answers "kis week kaun top 3 tha" for the mentor dashboard: one entry per
    calendar week (Sun..Sat, see week_window) with the podium, so week-over-week
    movement is visible without switching period tabs. With segment=batch_group each
    week also carries `boards`: one podium per batch x group, which is how the weekly
    chocolates are decided.
    """
    segment = (segment or "batch").strip().lower()
    if segment not in ranking_lib.SEGMENT_MODES:
        raise HTTPException(status_code=400, detail="segment must be batch, group or batch_group")
    db = get_db()
    accounts = [account async for account in db[STUDENT_ACCOUNTS].find({}) if not _is_removed(account)]
    roster, roster_source = await _tracker_roster(accounts)
    activities, _ = await _ranking_activities(db, roster, include_sheets=True)

    def keep(activity) -> bool:
        if batch and activity.batch != batch:
            return False
        if group and activity.group != group:
            return False
        return True

    activities = [a for a in activities if keep(a)]
    today = datetime.now(IST).date()
    # Sunday opens the week (week_window), so the week that just closed is already a
    # finished entry at i=1 by the time this is read on Monday morning.
    anchor = week_start_of(today)
    out = []
    for i in range(weeks):
        start = anchor - timedelta(days=7 * i)
        end = min(start + timedelta(days=6), today)
        segs = ranking_lib.rank_segments(activities, start, end, "weekly", segment, TRACKER_HISTORY_FLOOR)
        merged = [r for rows in segs.values() for r in rows if not r.not_ranked_reason and r.rank > 0]
        merged.sort(key=ranking_lib.sort_key)
        top3 = [
            {
                "studentId": r.student_id,
                "studentName": r.name,
                "place": place,
                "hours": round(float(r.hours), 1),
                "score": round(float(r.score), 1),
                "batch": r.batch,
                "group": r.group,
            }
            for place, r in enumerate(merged[:3], start=1)
        ]
        entry = {
            "weekStart": start.isoformat(),
            "weekEnd": end.isoformat(),
            "isCurrent": i == 0,
            "studentCount": sum(len(rows) for rows in segs.values()),
            "top3": top3,
        }
        if segment == "batch_group":
            # One podium per batch x group board. The whole-audience podium above stays,
            # but the chocolate list is per group, and a student the sheet cannot place
            # is shown as a board of its own instead of being ranked inside a group.
            per_board = []
            for key, rows in segs.items():
                live = [r for r in rows if not r.not_ranked_reason and r.rank > 0]
                per_board.append({
                    "key": key,
                    "label": key,
                    "batch": key.split(" · ")[0],
                    "group": key.split(" · ")[1] if " · " in key else "",
                    "podiumEligible": "(no group set)" not in key,
                    "studentCount": len(rows),
                    "top3": [
                        {
                            "studentId": r.student_id,
                            "studentName": r.name,
                            "place": place,
                            "hours": round(float(r.hours), 1),
                            "score": round(float(r.score), 1),
                        }
                        for place, r in enumerate(live[:3], start=1)
                    ],
                })
            per_board.sort(key=lambda b: (not b["podiumEligible"], b["key"]))
            entry["boards"] = per_board
        out.append(entry)
    return JSONResponse(
        {
            "weeks": out,
            "segment": segment,
            "generatedAt": _now(),
            "source": roster_source,
        },
        headers={"Cache-Control": "no-store"},
    )


@router.get("/tracker-day")
async def tracker_day(
    day_index: int = Query(default=13, alias="dayIndex", ge=0, le=13),
    batch: str = Query(default="All Batches"),
    _mentor=Depends(require_mentor),
):
    """Live day view merged from app/Mongo logs and legacy Form responses."""
    today = datetime.now(IST).date()
    days = _tracker_days_through(today)
    selected = days[max(0, min(len(days) - 1, day_index))]
    db = get_db()
    cfg = await _tracker_start_config(db)
    accounts = await db[STUDENT_ACCOUNTS].find(
        {},
        {
            "_id": 0,
            "studentId": 1,
            "studentName": 1,
            "attempt": 1,
            "batch": 1,
            "group": 1,
            "joinedOn": 1,
            "master": 1,
            "status": 1,
            "removedAt": 1,
            "accessEnabled": 1,
        },
    ).to_list(length=5000)
    accounts, roster_source = await _tracker_roster(accounts)
    mongo_rows = await _fetch_mongo_tracker_submissions(db)
    form_error = ""
    try:
        form_rows = await asyncio.to_thread(_fetch_tracker_submissions_sync)
    except Exception as exc:
        # Current app submissions are already in Mongo. Keep the live day view
        # usable during a temporary public-Sheet read outage and surface source
        # health in metadata instead of silently marking everyone missed.
        form_rows = []
        form_error = type(exc).__name__

    form_by_student: dict[str, list[dict]] = {}
    mongo_by_student: dict[str, list[dict]] = {}
    for row in form_rows:
        if row.get("date") == selected:
            form_by_student.setdefault(normalize_student_id(row.get("studentId") or ""), []).append(row)
    for row in mongo_rows:
        if row.get("date") == selected:
            mongo_by_student.setdefault(normalize_student_id(row.get("studentId") or ""), []).append(row)
    attendance_map = await attendance_lib.attendance_index(db, selected, selected)
    # Same-day Solved Sheets rows keyed by student — feeds the entry's
    # solvedQuestions chips without counting as a tracker submission.
    solved_rows_by_student: dict[str, list[dict]] = {}
    async for doc in db[STUDENT_SOLVED_SHEETS].find(
        {"date": selected.isoformat()},
        {"_id": 0, "studentId": 1, "date": 1, "subjects": 1, "updatedAt": 1, "submittedAt": 1},
    ):
        sid_key = normalize_student_id(doc.get("studentId") or "")
        if not sid_key:
            continue
        solved_rows_by_student.setdefault(sid_key, []).append({
            "studentId": sid_key,
            "date": selected,
            "solvedQuestions": doc.get("subjects") or {},
            "submittedAt": str(doc.get("updatedAt") or doc.get("submittedAt") or "").strip(),
            "source": "solved_sheets",
        })

    requested_batch = str(batch or "All Batches").strip()
    items = []
    for account in accounts:
        # Access-off students are skipped: they cannot log in or submit, so
        # keeping them here showed "missed" every day (owner, 14 Oct 2026).
        if account.get("master") or _is_removed(account) or _access_blocked(account) or _attempt_ym(account.get("attempt") or "", account.get("batch") or "") != (2027, 1):
            continue
        account_batch = str(account.get("batch") or "Unassigned").strip() or "Unassigned"
        if requested_batch not in {"", "All Batches"} and account_batch != requested_batch:
            continue
        sid = normalize_student_id(account.get("studentId") or "")
        if not sid:
            continue
        name = str(account.get("studentName") or sid).strip() or sid
        effective_start, _start_source = _effective_tracker_start(account, cfg)
        not_expected = bool(effective_start and selected < effective_start)
        items.append({
            "id": sid,
            "name": name,
            "avatar": f"https://ui-avatars.com/api/?background=2563EB&color=fff&size=200&name={sid}",
            "batch": account_batch,
            "group": str(account.get("group") or "Unassigned").strip() or "Unassigned",
            "notExpected": not_expected,
            "effectiveStart": effective_start.isoformat() if effective_start else None,
            # Access state travels with the row so the mentor can flip it right
            # in the day view (absent field means ON - accounts created before
            # the switch existed never stored a value).
            "accessEnabled": account.get("accessEnabled") is not False,
            "accessReason": account.get("accessReason") or "",
            "attendance": attendance_map.get((sid, selected)),
            "entry": _tracker_day_entry(
                form_by_student.get(sid, []),
                mongo_by_student.get(sid, []),
                selected,
                attendance_map.get((sid, selected)),
                solved_rows_by_student.get(sid, []),
            ),
        })
    items.sort(
        key=lambda row: (
            row.get("notExpected", False),
            not row["entry"]["submitted"],
            row["name"].lower(),
            row["id"],
        )
    )
    expected_items = [row for row in items if not row.get("notExpected")]
    submitted = sum(1 for row in expected_items if row["entry"]["submitted"])
    on_leave = sum(1 for row in expected_items if row["entry"]["status"] == "leave")
    absent = sum(1 for row in expected_items if row["entry"]["status"] == "absent")
    missed = sum(1 for row in expected_items if row["entry"]["status"] == "missed")
    # Owner decision (14-Oct-2026): on-leave AND self-reported absent days both
    # sit outside the attendance % - they are reported separately instead.
    countable = max(0, len(expected_items) - on_leave - absent)
    return {
        "list": items,
        "submitted": submitted,
        "missed": missed,
        "onLeave": on_leave,
        "absent": absent,
        "excused": on_leave + absent,
        "countable": countable,
        "rate": round((submitted / countable) * 100) if countable else 0,
        "days": [day.isoformat() for day in days],
        "selectedDay": selected.isoformat(),
        "sources": {
            "formRows": len(form_rows),
            "mongoRows": len(mongo_rows),
            "formReadOk": not bool(form_error),
            "roster": roster_source,
        },
        "generatedAt": _now(),
    }


class SolvedQuestionsRemindBody(BaseModel):
    studentIds: list[str] = Field(default_factory=list, min_length=1, max_length=400)
    date: Optional[str] = None
    subject: Optional[str] = None
    chapterId: Optional[str] = Field(default=None, max_length=64)
    chapterName: Optional[str] = Field(default=None, max_length=160)
    message: Optional[str] = Field(default=None, max_length=400)


# Inline base64 ceiling ≈ Cloud Run's 32 MB request cap minus base64 overhead.
# Larger attachments stage through /api/uploads (chunked); storage is chunked
# (file_chunks) so Mongo's 16 MB document limit no longer binds.
SOLVED_CHAPTER_FILE_MAX_BYTES = 20 * 1024 * 1024
SOLVED_CHAPTER_FILE_MIMES = {
    "application/pdf",
    "image/jpeg",
    "image/png",
    "image/webp",
}


class SolvedChapterAttachmentInput(BaseModel):
    fileName: str = Field(default="document.pdf", max_length=200)
    mimeType: str = Field(default="application/pdf", max_length=120)
    base64: str = Field(default="", max_length=30_000_000)
    stagedId: Optional[str] = Field(default=None, max_length=64)

    @model_validator(mode="after")
    def _one_source(self):
        if bool(self.base64) == bool(self.stagedId):
            raise ValueError("Provide exactly one of base64 or stagedId")
        return self


class CreateSolvedQuestionChapterBody(BaseModel):
    subject: str
    chapterName: str = Field(..., min_length=1, max_length=160)
    batch: str = Field(default="All Batches", max_length=120)
    batches: Optional[list[str]] = Field(default=None, max_length=30)
    group: str = Field(default="All Groups", max_length=60)
    groups: Optional[list[str]] = Field(default=None, max_length=10)
    exclusiveGroup: Optional[bool] = None
    targetQuestions: int = Field(default=0, ge=0, le=500)
    dueDate: Optional[str] = Field(default="", max_length=20)
    questionPaperFile: Optional[SolvedChapterAttachmentInput] = None
    answerKeyFile: Optional[SolvedChapterAttachmentInput] = None
    answerKeyText: Optional[str] = Field(default="", max_length=4000)
    requireProofForAnswer: Optional[bool] = None


class UpdateSolvedQuestionChapterBody(BaseModel):
    subject: Optional[str] = None
    chapterName: Optional[str] = Field(default=None, max_length=160)
    batch: Optional[str] = Field(default=None, max_length=120)
    batches: Optional[list[str]] = Field(default=None, max_length=30)
    group: Optional[str] = Field(default=None, max_length=60)
    groups: Optional[list[str]] = Field(default=None, max_length=10)
    exclusiveGroup: Optional[bool] = None
    targetQuestions: Optional[int] = Field(default=None, ge=0, le=500)
    dueDate: Optional[str] = Field(default=None, max_length=20)
    questionPaperFile: Optional[SolvedChapterAttachmentInput] = None
    answerKeyFile: Optional[SolvedChapterAttachmentInput] = None
    answerKeyText: Optional[str] = Field(default=None, max_length=4000)
    requireProofForAnswer: Optional[bool] = None
    clearQuestionPaper: bool = False
    clearAnswerKey: bool = False


def _chapter_group_bucket(raw_group: Any) -> str:
    req = str(raw_group or "All Groups").strip().lower()
    if req in {"", "all", "all groups"}:
        return "all"
    if req in {"both", "both groups"}:
        return "both"
    if req in {"group1", "group 1", "group i"}:
        return "group1"
    if req in {"group2", "group 2", "group ii"}:
        return "group2"
    return req


def _canonical_chapter_group_label(raw_group: Any) -> str:
    b = _chapter_group_bucket(raw_group)
    if b == "group1":
        return "Group 1"
    if b == "group2":
        return "Group 2"
    if b == "both":
        return "Both"
    if b == "all":
        return "All Groups"
    return str(raw_group or "All Groups").strip() or "All Groups"


def _normalize_chapter_cohorts(
    raw_batches: Optional[list[str]],
    fallback_batch: str,
    raw_groups: Optional[list[str]],
    fallback_group: str,
    canon_subj: str = "",
) -> tuple[list[str], str, list[str], str]:
    """Return (batches_list, batch_summary, groups_list, group_summary)."""
    cleaned_batches: list[str] = []
    for item in (raw_batches if raw_batches is not None else [fallback_batch]):
        txt = str(item or "").strip()
        if not txt:
            continue
        if txt.lower() in {"all", "all batches"}:
            cleaned_batches = ["All Batches"]
            break
        if txt not in cleaned_batches:
            cleaned_batches.append(txt)
    if not cleaned_batches:
        cleaned_batches = ["All Batches"]

    if cleaned_batches == ["All Batches"]:
        batch_summary = "All Batches"
    elif len(cleaned_batches) == 1:
        batch_summary = cleaned_batches[0]
    else:
        batch_summary = f"{len(cleaned_batches)} Batches"

    cleaned_groups: list[str] = []
    source_groups = raw_groups if raw_groups is not None else [fallback_group]
    for item in source_groups:
        txt = str(item or "").strip()
        if not txt or txt.lower() in {"auto", "subject default"}:
            subj_grp = SUBJECT_GROUP_KEY.get(canon_subj, "")
            label = "Group 1" if subj_grp == "group1" else ("Group 2" if subj_grp == "group2" else "All Groups")
        else:
            label = _canonical_chapter_group_label(txt)
        if label == "All Groups":
            cleaned_groups = ["All Groups"]
            break
        if label not in cleaned_groups:
            cleaned_groups.append(label)

    if not cleaned_groups or set(cleaned_groups) >= {"Group 1", "Group 2", "Both"}:
        cleaned_groups = ["All Groups"]

    if cleaned_groups == ["All Groups"]:
        group_summary = "All Groups"
    elif len(cleaned_groups) == 1:
        group_summary = cleaned_groups[0]
    else:
        group_summary = " + ".join(cleaned_groups)

    return cleaned_batches, batch_summary, cleaned_groups, group_summary


def _chapter_batches_list(chapter: dict) -> list[str]:
    raw = chapter.get("batches")
    if isinstance(raw, list) and raw:
        out = [str(x or "").strip() for x in raw if str(x or "").strip()]
        if out:
            return out
    return [str(chapter.get("batch") or "All Batches").strip() or "All Batches"]


def _chapter_groups_list(chapter: dict) -> list[str]:
    raw = chapter.get("groups")
    if isinstance(raw, list) and raw:
        out = [_canonical_chapter_group_label(x) for x in raw if str(x or "").strip()]
        if out:
            return out
    return [_canonical_chapter_group_label(chapter.get("group") or "All Groups")]


def _chapter_matches_mentor_scope(
    chapter: dict,
    requested_batch: str,
    requested_group: str,
) -> bool:
    """Return True when a chapter belongs to the mentor's currently selected cohort."""
    req_batch = str(requested_batch or "All Batches").strip()
    chap_batches = _chapter_batches_list(chapter)
    if req_batch not in {"", "All", "All Batches"}:
        if not any(b.lower() in {"all", "all batches"} or b == req_batch for b in chap_batches):
            return False
    req_grp = _chapter_group_bucket(requested_group)
    chap_grp_buckets = {_chapter_group_bucket(g) for g in _chapter_groups_list(chapter)}
    if req_grp != "all" and "all" not in chap_grp_buckets and req_grp not in chap_grp_buckets:
        return False
    return True


def _chapter_applies_to_student(chapter: dict, account_batch: str, account_group: Any) -> bool:
    """Return True when a mentor-created chapter assignment targets this student."""
    chap_batches = _chapter_batches_list(chapter)
    if not any(b.lower() in {"", "all", "all batches"} or b == account_batch for b in chap_batches):
        return False
    subj = str(chapter.get("subject") or "").strip()
    chap_groups = _chapter_groups_list(chapter)
    chap_grp_buckets = {_chapter_group_bucket(g) for g in chap_groups}
    has_explicit_cohort = (
        bool(chapter.get("exclusiveGroup"))
        or any(b.lower() not in {"", "all", "all batches"} for b in chap_batches)
        or any(g != "all" for g in chap_grp_buckets)
    )
    # A mentor's explicit batch/group assignment is authoritative. Subject
    # defaults only filter legacy assignments that target no specific cohort;
    # otherwise a Group 1 assignment containing all eight subjects was silently
    # reduced to four chapters in student-wise counts.
    if subj and not has_explicit_cohort and not _subject_applicable_to_group(subj, account_group):
        return False
    if "all" in chap_grp_buckets:
        return True
    is_exclusive = (
        bool(chapter.get("exclusiveGroup"))
        or len(chap_groups) > 1
        or any(b.lower() not in {"", "all", "all batches"} for b in chap_batches)
        or "both" in chap_grp_buckets
    )
    if is_exclusive:
        return any(_matches_group_filter(account_group, g) for g in chap_groups)
    bucket = _student_group_bucket(account_group)
    if bucket in {"both", "unassigned"}:
        return True
    if "group1" in chap_grp_buckets and bucket == "group1":
        return True
    if "group2" in chap_grp_buckets and bucket == "group2":
        return True
    return False


def _extract_doc_chapter_submissions(doc: dict) -> list[dict]:
    """Extract normalized chapter/sheet submissions from a student_solved_sheets doc."""
    d_str = str(doc.get("date") or "")[:10]
    sub_at = str(doc.get("updatedAt") or doc.get("submittedAt") or "").strip()
    out: list[dict] = []
    seen_keys: set[tuple[str, str]] = set()

    raw_list = doc.get("chapterSubmissions")
    if isinstance(raw_list, list):
        for item in raw_list:
            if not isinstance(item, dict):
                continue
            subj = _canonical_solved_subject(item.get("subject"))
            if not subj:
                continue
            try:
                cnt = max(0, min(500, int(round(float(item.get("count") or 0)))))
            except (TypeError, ValueError):
                continue
            chap_id = str(item.get("chapterId") or "").strip()[:64]
            chap_name = str(item.get("chapterName") or item.get("sheetName") or "").strip()[:160]
            p_url = str(item.get("proofUrl") or "").strip()[:500]
            notes_val = str(item.get("notes") or "").strip()[:300]
            item_at = str(item.get("submittedAt") or sub_at).strip()
            key = (subj, chap_id or "")
            if key in seen_keys:
                continue
            seen_keys.add(key)
            out.append({
                "chapterId": chap_id,
                "subject": subj,
                "chapterName": chap_name,
                "count": cnt,
                "proofUrl": p_url,
                "mentorProofUrl": _resolve_mentor_proof_url(p_url) if p_url else "",
                "notes": notes_val,
                "date": d_str,
                "submittedAt": item_at,
            })

    sq = _normalize_solved_questions(doc.get("subjects"))
    for subj, detail in sq.items():
        chap_id = str(detail.get("chapterId") or "").strip()[:64]
        chap_name = str(detail.get("sheetName") or "").strip()[:160]
        key = (subj, chap_id or "")
        if key in seen_keys:
            continue
        seen_keys.add(key)
        p_url = str(detail.get("proofUrl") or "").strip()[:500]
        out.append({
            "chapterId": chap_id,
            "subject": subj,
            "chapterName": chap_name,
            "count": int(detail.get("count") or 0),
            "proofUrl": p_url,
            "mentorProofUrl": _resolve_mentor_proof_url(p_url) if p_url else "",
            "notes": str(detail.get("notes") or "").strip()[:300],
            "date": d_str,
            "submittedAt": sub_at,
        })
    return out


def _match_chapter_submission(chapter: dict, submissions: list[dict]) -> Optional[dict]:
    """Find the latest student submission matching a mentor-created chapter."""
    target_id = str(chapter.get("chapterId") or "").strip()
    target_subj = str(chapter.get("subject") or "").strip()
    target_name = str(chapter.get("chapterName") or "").strip().lower()
    best: Optional[dict] = None
    best_sort = ("", "")
    latest_proof = ""
    for sub in submissions:
        sub_id = str(sub.get("chapterId") or "").strip()
        sub_subj = str(sub.get("subject") or "").strip()
        sub_name = str(sub.get("chapterName") or "").strip().lower()
        matched = False
        if target_id and sub_id and sub_id == target_id:
            matched = True
        elif target_subj and sub_subj == target_subj and target_name and sub_name == target_name:
            matched = True
        if matched and (int(sub.get("count") or 0) > 0 or bool(sub.get("proofUrl"))):
            sort_key = (str(sub.get("date") or ""), str(sub.get("submittedAt") or ""))
            if sub.get("proofUrl"):
                latest_proof = str(sub.get("proofUrl"))
            if best is None or sort_key >= best_sort:
                best = dict(sub)
                best_sort = sort_key
    if best is not None and not best.get("proofUrl") and latest_proof:
        best["proofUrl"] = latest_proof
    return best


def _enrich_mentor_chapter_doc(ch: dict) -> dict:
    batches = _chapter_batches_list(ch)
    groups = _chapter_groups_list(ch)
    has_qp = bool(ch.get("questionPaperFileId"))
    has_ak = bool(ch.get("answerKeyFileId") or str(ch.get("answerKeyText") or "").strip())
    return {
        **ch,
        "batches": batches,
        "groups": groups,
        "hasQuestionPaper": has_qp,
        "hasAnswerKey": has_ak,
        "requireProofForAnswer": bool(ch.get("requireProofForAnswer", True)) if has_ak else bool(ch.get("requireProofForAnswer", False)),
    }


def _chapter_records_for_student(
    chapters: list[dict],
    submissions: list[dict],
    account_batch: str,
    account_group: Any,
    exempt_subjects: set[str],
    selected_chapter_doc: Optional[dict] = None,
    canonical_subject: str = "",
    cohort_scoped: bool = False,
) -> list[dict]:
    """Build the student-wise solved-question chapter status used by the mentor PDF report."""
    records: list[dict] = []
    for chapter in chapters:
        if selected_chapter_doc and chapter.get("chapterId") != selected_chapter_doc.get("chapterId"):
            continue
        subject = _canonical_solved_subject(chapter.get("subject"))
        if canonical_subject and subject != canonical_subject:
            continue
        # In an exact batch/group workspace the chapter list has already been
        # scoped to that cohort. Reuse it verbatim so the student denominator
        # cannot drift from the visible chapter summary.
        if not cohort_scoped and not _chapter_applies_to_student(chapter, account_batch, account_group):
            continue
        enriched = _enrich_mentor_chapter_doc(chapter)
        requires_proof = bool(enriched.get("hasAnswerKey") and enriched.get("requireProofForAnswer", True))
        matched = _match_chapter_submission(chapter, submissions)
        submitted = matched is not None and (not requires_proof or bool(matched.get("proofUrl")))
        exempt = subject in exempt_subjects
        status = "exempt" if exempt else "submitted" if submitted else "pending"
        proof_url = str((matched or {}).get("proofUrl") or "")
        records.append({
            "chapterId": str(chapter.get("chapterId") or ""),
            "subject": subject,
            "chapterName": str(chapter.get("chapterName") or ""),
            "targetQuestions": int(chapter.get("targetQuestions") or 0),
            "dueDate": chapter.get("dueDate") or "",
            "status": status,
            "submitted": submitted,
            "exempt": exempt,
            "questionsSolved": int((matched or {}).get("count") or 0) if submitted else 0,
            "submittedDate": str((matched or {}).get("date") or "") if submitted else "",
            "proofUrl": proof_url if submitted else "",
            "mentorProofUrl": _resolve_mentor_proof_url(proof_url) if submitted and proof_url else "",
            "notes": str((matched or {}).get("notes") or "") if submitted else "",
        })
    return records


async def _store_solved_chapter_attachment(
    db,
    chapter_id: str,
    role: Literal["question", "answer"],
    attachment: SolvedChapterAttachmentInput,
    now_iso: str,
) -> dict:
    if attachment.stagedId:
        from routers.chunked_uploads import release_staged, resolve_staged

        raw_bytes, _meta = await resolve_staged(attachment.stagedId)
        await release_staged(attachment.stagedId)
    else:
        raw_b64 = str(attachment.base64 or "").strip()
        if "," in raw_b64 and raw_b64.startswith("data:"):
            raw_b64 = raw_b64.split(",", 1)[1]
        try:
            raw_bytes = base64.b64decode(raw_b64)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Invalid {role} file data.") from exc
        if len(raw_bytes) > SOLVED_CHAPTER_FILE_MAX_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"Single-request uploads accept up to {SOLVED_CHAPTER_FILE_MAX_BYTES // (1024 * 1024)} MB — larger files upload chunked.",
            )
    if not raw_bytes:
        raise HTTPException(status_code=400, detail=f"{role.capitalize()} file cannot be empty.")

    mime = str(attachment.mimeType or "").split(";")[0].strip().lower()
    fname = re.sub(r"[^a-zA-Z0-9._ ()\-]", "_", str(attachment.fileName or "").strip())[:180] or f"{role}.pdf"
    if mime not in SOLVED_CHAPTER_FILE_MIMES:
        ext = fname.lower().rsplit(".", 1)[-1] if "." in fname else ""
        ext_map = {"pdf": "application/pdf", "jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "webp": "image/webp"}
        mime = ext_map.get(ext, "")
    if mime not in SOLVED_CHAPTER_FILE_MIMES:
        raise HTTPException(status_code=415, detail="Only PDF, JPG, PNG, or WebP files are supported.")

    file_id = f"SQF-{role[0].upper()}-{int(datetime.now(timezone.utc).timestamp() * 1000)}-{hashlib.md5(raw_bytes).hexdigest()[:8]}"
    from file_chunks import delete_file as delete_stored_file

    replaced = [
        d["fileId"]
        async for d in db[SOLVED_CHAPTER_FILES].find(
            {"chapterId": chapter_id, "role": role}, {"fileId": 1}
        )
    ]
    await db[SOLVED_CHAPTER_FILES].delete_many({"chapterId": chapter_id, "role": role})
    for fid in replaced:
        await delete_stored_file(db, SOLVED_CHAPTER_FILES, fid)
    await db[SOLVED_CHAPTER_FILES].insert_one(
        {
            "fileId": file_id,
            "chapterId": chapter_id,
            "role": role,
            "fileName": fname,
            "mimeType": mime,
            "size": len(raw_bytes),
            "createdAt": now_iso,
        }
    )
    from file_chunks import put_file as put_stored_file

    await put_stored_file(db, SOLVED_CHAPTER_FILES, file_id, raw_bytes)
    return {"fileId": file_id, "fileName": fname, "mimeType": mime, "size": len(raw_bytes)}


@router.get("/solved-question-chapters")
async def list_solved_question_chapters(
    subject: str = Query(default="All Subjects"),
    batch: str = Query(default="All Batches"),
    group: str = Query(default="All Groups"),
    _mentor=Depends(require_mentor),
):
    """List mentor-created chapter assignments for Solved Questions."""
    db = get_db()
    query: dict[str, Any] = {}
    raw_subj = str(subject or "").strip()
    if raw_subj and raw_subj.lower() not in {"all", "all subjects", "all 8 subjects"}:
        canon = _canonical_solved_subject(raw_subj)
        if not canon:
            raise HTTPException(
                status_code=400,
                detail=f"Unknown subject. Choose one of: {', '.join(SOLVED_QUESTION_SUBJECTS)}.",
            )
        query["subject"] = canon
    raw_chapters = (
        await db[SOLVED_QUESTION_CHAPTERS]
        .find(query, {"_id": 0})
        .sort("createdAt", -1)
        .limit(500)
        .to_list(length=500)
    )
    chapters = [
        _enrich_mentor_chapter_doc(ch)
        for ch in raw_chapters
        if _chapter_matches_mentor_scope(ch, batch, group)
    ]
    return {
        "chapters": chapters,
        "subjects": list(SOLVED_QUESTION_SUBJECTS),
    }


@router.post("/solved-question-chapters")
async def create_solved_question_chapter(
    body: CreateSolvedQuestionChapterBody,
    mentor=Depends(require_mentor),
):
    """Mentor creates a chapter assignment once and targets 1 or many batches & groups."""
    canon_subj = _canonical_solved_subject(body.subject)
    if not canon_subj:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown subject. Choose one of: {', '.join(SOLVED_QUESTION_SUBJECTS)} (DT and GST are tracked separately).",
        )
    chap_name = str(body.chapterName or "").strip()[:160]
    if not chap_name:
        raise HTTPException(status_code=400, detail="Chapter name is required.")

    batches_list, chap_batch, groups_list, chap_group = _normalize_chapter_cohorts(
        body.batches,
        body.batch,
        body.groups,
        body.group,
        canon_subj=canon_subj,
    )
    is_exclusive = (
        bool(body.exclusiveGroup)
        if body.exclusiveGroup is not None
        else (
            (body.batches is not None or body.groups is not None)
            and (chap_batch not in {"", "All", "All Batches"} or chap_group != "All Groups")
        )
    )
    due_str = ""
    if body.dueDate and str(body.dueDate).strip():
        parsed_due = _parse_tracker_day(body.dueDate)
        if not parsed_due:
            raise HTTPException(status_code=400, detail="Due date must be YYYY-MM-DD.")
        due_str = parsed_due.isoformat()

    answer_text = str(body.answerKeyText or "").strip()[:4000]
    has_ak_incoming = bool(body.answerKeyFile or answer_text)
    req_proof = bool(body.requireProofForAnswer) if body.requireProofForAnswer is not None else has_ak_incoming

    db = get_db()
    now = _now()
    existing = await db[SOLVED_QUESTION_CHAPTERS].find_one(
        {
            "subject": canon_subj,
            "batches": batches_list,
            "groups": groups_list,
            "chapterNameLower": chap_name.lower(),
        },
        {"_id": 0},
    ) or await db[SOLVED_QUESTION_CHAPTERS].find_one(
        {
            "subject": canon_subj,
            "batch": chap_batch,
            "group": chap_group,
            "chapterNameLower": chap_name.lower(),
        },
        {"_id": 0},
    )
    if existing:
        cid = existing["chapterId"]
        updates: dict[str, Any] = {
            "chapterName": chap_name,
            "batch": chap_batch,
            "batches": batches_list,
            "group": chap_group,
            "groups": groups_list,
            "exclusiveGroup": is_exclusive,
            "targetQuestions": int(body.targetQuestions or 0),
            "dueDate": due_str,
            "updatedAt": now,
        }
        if body.answerKeyText is not None and answer_text:
            updates["answerKeyText"] = answer_text
        if body.requireProofForAnswer is not None:
            updates["requireProofForAnswer"] = bool(body.requireProofForAnswer)
        if body.questionPaperFile:
            qp_meta = await _store_solved_chapter_attachment(db, cid, "question", body.questionPaperFile, now)
            updates["questionPaperFileId"] = qp_meta["fileId"]
            updates["questionPaperFileName"] = qp_meta["fileName"]
            updates["questionPaperMimeType"] = qp_meta["mimeType"]
        if body.answerKeyFile:
            ak_meta = await _store_solved_chapter_attachment(db, cid, "answer", body.answerKeyFile, now)
            updates["answerKeyFileId"] = ak_meta["fileId"]
            updates["answerKeyFileName"] = ak_meta["fileName"]
            updates["answerKeyMimeType"] = ak_meta["mimeType"]
            if body.requireProofForAnswer is None:
                updates["requireProofForAnswer"] = True
        await db[SOLVED_QUESTION_CHAPTERS].update_one({"chapterId": cid}, {"$set": updates})
        updated = await db[SOLVED_QUESTION_CHAPTERS].find_one({"chapterId": cid}, {"_id": 0})
        return {"ok": True, "chapter": _enrich_mentor_chapter_doc(updated or {}), "alreadyExisted": True}

    chapter_id = f"SQCH-{uuid.uuid4().hex[:8].upper()}"
    qp_meta = (
        await _store_solved_chapter_attachment(db, chapter_id, "question", body.questionPaperFile, now)
        if body.questionPaperFile
        else None
    )
    ak_meta = (
        await _store_solved_chapter_attachment(db, chapter_id, "answer", body.answerKeyFile, now)
        if body.answerKeyFile
        else None
    )
    doc = {
        "chapterId": chapter_id,
        "subject": canon_subj,
        "chapterName": chap_name,
        "chapterNameLower": chap_name.lower(),
        "batch": chap_batch,
        "batches": batches_list,
        "group": chap_group,
        "groups": groups_list,
        "exclusiveGroup": is_exclusive,
        "targetQuestions": int(body.targetQuestions or 0),
        "dueDate": due_str,
        "questionPaperFileId": qp_meta["fileId"] if qp_meta else "",
        "questionPaperFileName": qp_meta["fileName"] if qp_meta else "",
        "questionPaperMimeType": qp_meta["mimeType"] if qp_meta else "",
        "answerKeyFileId": ak_meta["fileId"] if ak_meta else "",
        "answerKeyFileName": ak_meta["fileName"] if ak_meta else "",
        "answerKeyMimeType": ak_meta["mimeType"] if ak_meta else "",
        "answerKeyText": answer_text,
        "requireProofForAnswer": req_proof,
        "createdAt": now,
        "updatedAt": now,
        "createdBy": str((mentor or {}).get("sub") or "mentor"),
    }
    await db[SOLVED_QUESTION_CHAPTERS].insert_one(dict(doc))
    return {"ok": True, "chapter": _enrich_mentor_chapter_doc(doc), "alreadyExisted": False}


@router.patch("/solved-question-chapters/{chapter_id}")
async def update_solved_question_chapter(
    chapter_id: str,
    body: UpdateSolvedQuestionChapterBody,
    _mentor=Depends(require_mentor),
):
    """Update target batches/groups, metadata, Question Paper, or Answer Key on an existing chapter."""
    cid = str(chapter_id or "").strip()
    if not cid:
        raise HTTPException(status_code=400, detail="Chapter ID is required.")
    db = get_db()
    existing = await db[SOLVED_QUESTION_CHAPTERS].find_one({"chapterId": cid}, {"_id": 0})
    if not existing:
        raise HTTPException(status_code=404, detail="Chapter not found.")

    now = _now()
    updates: dict[str, Any] = {"updatedAt": now}
    canon_subj = existing.get("subject") or "DT"
    if body.subject is not None:
        parsed_subj = _canonical_solved_subject(body.subject)
        if not parsed_subj:
            raise HTTPException(status_code=400, detail="Invalid subject.")
        canon_subj = parsed_subj
        updates["subject"] = canon_subj

    if body.chapterName is not None:
        cname = str(body.chapterName or "").strip()[:160]
        if not cname:
            raise HTTPException(status_code=400, detail="Chapter name cannot be empty.")
        updates["chapterName"] = cname
        updates["chapterNameLower"] = cname.lower()

    if any(v is not None for v in (body.batches, body.batch, body.groups, body.group)):
        b_list, b_sum, g_list, g_sum = _normalize_chapter_cohorts(
            body.batches if body.batches is not None else _chapter_batches_list(existing) if body.batch is None else None,
            body.batch if body.batch is not None else existing.get("batch") or "All Batches",
            body.groups if body.groups is not None else _chapter_groups_list(existing) if body.group is None else None,
            body.group if body.group is not None else existing.get("group") or "All Groups",
            canon_subj=canon_subj,
        )
        updates["batches"] = b_list
        updates["batch"] = b_sum
        updates["groups"] = g_list
        updates["group"] = g_sum
        updates["exclusiveGroup"] = (
            bool(body.exclusiveGroup)
            if body.exclusiveGroup is not None
            else (b_sum not in {"", "All", "All Batches"} or g_sum != "All Groups")
        )
    elif body.exclusiveGroup is not None:
        updates["exclusiveGroup"] = bool(body.exclusiveGroup)

    if body.targetQuestions is not None:
        updates["targetQuestions"] = int(body.targetQuestions)
    if body.dueDate is not None:
        raw_due = str(body.dueDate or "").strip()
        if raw_due:
            parsed_due = _parse_tracker_day(raw_due)
            if not parsed_due:
                raise HTTPException(status_code=400, detail="Due date must be YYYY-MM-DD.")
            updates["dueDate"] = parsed_due.isoformat()
        else:
            updates["dueDate"] = ""

    if body.clearQuestionPaper:
        await db[SOLVED_CHAPTER_FILES].delete_many({"chapterId": cid, "role": "question"})
        updates["questionPaperFileId"] = ""
        updates["questionPaperFileName"] = ""
        updates["questionPaperMimeType"] = ""
    elif body.questionPaperFile:
        qp_meta = await _store_solved_chapter_attachment(db, cid, "question", body.questionPaperFile, now)
        updates["questionPaperFileId"] = qp_meta["fileId"]
        updates["questionPaperFileName"] = qp_meta["fileName"]
        updates["questionPaperMimeType"] = qp_meta["mimeType"]

    if body.clearAnswerKey:
        await db[SOLVED_CHAPTER_FILES].delete_many({"chapterId": cid, "role": "answer"})
        updates["answerKeyFileId"] = ""
        updates["answerKeyFileName"] = ""
        updates["answerKeyMimeType"] = ""
        if body.answerKeyText is None:
            updates["answerKeyText"] = ""
    elif body.answerKeyFile:
        ak_meta = await _store_solved_chapter_attachment(db, cid, "answer", body.answerKeyFile, now)
        updates["answerKeyFileId"] = ak_meta["fileId"]
        updates["answerKeyFileName"] = ak_meta["fileName"]
        updates["answerKeyMimeType"] = ak_meta["mimeType"]
        if body.requireProofForAnswer is None and not existing.get("answerKeyFileId"):
            updates["requireProofForAnswer"] = True

    if body.answerKeyText is not None:
        updates["answerKeyText"] = str(body.answerKeyText or "").strip()[:4000]
    if body.requireProofForAnswer is not None:
        updates["requireProofForAnswer"] = bool(body.requireProofForAnswer)

    await db[SOLVED_QUESTION_CHAPTERS].update_one({"chapterId": cid}, {"$set": updates})
    updated = await db[SOLVED_QUESTION_CHAPTERS].find_one({"chapterId": cid}, {"_id": 0})
    return {"ok": True, "chapter": _enrich_mentor_chapter_doc(updated or {})}


@router.delete("/solved-question-chapters/{chapter_id}")
async def delete_solved_question_chapter(
    chapter_id: str,
    _mentor=Depends(require_mentor),
):
    """Remove a mentor-created chapter assignment and its attached files."""
    cid = str(chapter_id or "").strip()
    if not cid:
        raise HTTPException(status_code=400, detail="Chapter ID is required.")
    db = get_db()
    res = await db[SOLVED_QUESTION_CHAPTERS].delete_one({"chapterId": cid})
    if not res.deleted_count:
        raise HTTPException(status_code=404, detail="Chapter not found.")
    from file_chunks import delete_file as delete_stored_file

    replaced = [d["fileId"] async for d in db[SOLVED_CHAPTER_FILES].find({"chapterId": cid}, {"fileId": 1})]
    await db[SOLVED_CHAPTER_FILES].delete_many({"chapterId": cid})
    for fid in replaced:
        await delete_stored_file(db, SOLVED_CHAPTER_FILES, fid)
    return {"ok": True, "deleted": True, "chapterId": cid}


@router.get("/solved-chapter-files/{chapter_id}/{role}")
async def get_solved_chapter_file(
    chapter_id: str,
    role: Literal["question", "answer"],
    request: Request,
    response: Response,
):
    """Serve Question Paper or submission-gated Answer Key PDF/image.

    - Mentor JWT (`Authorization: Bearer <token>`) can always preview both.
    - Student (`X-Student-Id` + `X-Session-Password`) must belong to the target
      batch/group, and for `role == 'answer'` MUST have already submitted their
      solved work for this chapter (including proof sheet when required).
    """
    cid = str(chapter_id or "").strip()
    db = get_db()
    chapter = await db[SOLVED_QUESTION_CHAPTERS].find_one({"chapterId": cid}, {"_id": 0})
    if not chapter:
        raise HTTPException(status_code=404, detail="Chapter not found.")

    auth_header = request.headers.get("Authorization", "")
    is_mentor = False
    if auth_header.startswith("Bearer "):
        from auth import decode_token

        try:
            claims = decode_token(auth_header[len("Bearer "):].strip())
            if claims.get("role") != "mentor":
                raise HTTPException(status_code=403, detail="Mentor role required.")
            is_mentor = True
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=401, detail="Invalid or expired mentor token.") from exc

    if not is_mentor:
        principal = await dashboard_student(request, response)
        sid = principal["studentId"]
        account = await db[STUDENT_ACCOUNTS].find_one(
            {"studentId": sid}, {"_id": 0, "batch": 1, "group": 1}
        ) or {}
        if not _chapter_applies_to_student(
            chapter,
            str(account.get("batch") or "Unassigned").strip() or "Unassigned",
            account.get("group") or "",
        ):
            raise HTTPException(status_code=403, detail="This chapter is not assigned to your batch/group.")

        if role == "answer":
            docs = (
                await db[STUDENT_SOLVED_SHEETS]
                .find({"studentId": sid}, {"_id": 0})
                .sort("date", -1)
                .limit(180)
                .to_list(length=180)
            )
            subs: list[dict] = []
            for d in docs:
                subs.extend(_extract_doc_chapter_submissions(d))
            matched = _match_chapter_submission(chapter, subs)
            req_proof = bool(chapter.get("requireProofForAnswer", True))
            if matched is None:
                raise HTTPException(
                    status_code=403,
                    detail="Submit your solved questions for this chapter first to unlock the answer key.",
                )
            if req_proof and not matched.get("proofUrl"):
                raise HTTPException(
                    status_code=403,
                    detail="Upload your solved answer sheet (PDF or photo) for this chapter to unlock the answer key.",
                )

    file_id = chapter.get("questionPaperFileId" if role == "question" else "answerKeyFileId") or ""
    if file_id:
        file_doc = await db[SOLVED_CHAPTER_FILES].find_one({"fileId": file_id, "chapterId": cid})
    else:
        # Older chapter records may have retained the attachment metadata row
        # without the fileId reference on the chapter document. Resolve that
        # row by chapter + role so existing papers/keys remain visible.
        file_doc = await db[SOLVED_CHAPTER_FILES].find_one(
            {"chapterId": cid, "role": role},
            sort=[("createdAt", -1)],
        )
        file_id = str((file_doc or {}).get("fileId") or "")
    if not file_id or not file_doc:
        raise HTTPException(status_code=404, detail=f"No {role} file attached for this chapter.")
    if not file_doc:
        raise HTTPException(status_code=404, detail="Attached file not found.")

    if file_doc.get("data") is not None:
        raw_bytes = base64.b64decode(file_doc["data"])  # legacy single-doc store
    else:
        from file_chunks import get_file as get_stored_file

        raw_bytes = await get_stored_file(db, SOLVED_CHAPTER_FILES, file_doc["fileId"])
        if raw_bytes is None:
            raise HTTPException(status_code=404, detail="File data not found.")
    safe_name = re.sub(r'["\\\r\n]', "_", str(file_doc.get("fileName") or f"{role}.pdf"))
    return Response(
        content=raw_bytes,
        media_type=str(file_doc.get("mimeType") or "application/pdf"),
        headers={
            "Content-Disposition": f'inline; filename="{safe_name}"',
            "Content-Length": str(len(raw_bytes)),
            "Cache-Control": "private, no-store",
        },
    )


@router.get("/notes/file/{file_id}")
async def get_student_note_file(
    file_id: str,
    request: Request,
    response: Response,
):
    """Stream a published Notes PDF from Drive after checking student access.

    The annotator must receive PDF bytes, not Drive's HTML preview page. A file
    id alone is never sufficient: the current student session and note audience
    are both verified before the server service-account fetches the file.
    """
    principal = await dashboard_student(request, response)
    sid = principal["studentId"]
    fid = str(file_id or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{5,200}", fid):
        raise HTTPException(status_code=404, detail="Document not found.")

    db = get_db()
    account = await db[STUDENT_ACCOUNTS].find_one({"studentId": sid}, {"_id": 0}) or {}
    student_doc = await db[DASHBOARD_STUDENTS].find_one({"studentId": sid})
    if student_doc and isinstance(student_doc.get("notes"), list):
        source_notes = student_doc.get("notes") or []
    else:
        shared = await db[DASHBOARD_SHARED].find_one({"_id": "shared"}) or {}
        source_notes = shared.get("notes") or []

    visible_notes = _notes_for_student(await _visible_materials(db, source_notes), account)
    visible_tests = await _closed_test_materials_for_student(db, sid, account)
    authorized_ids = {
        str(row.get("fileId") or "").strip()
        for row in visible_notes + visible_tests
        if str(row.get("fileId") or "").strip()
    }

    # The Tests screen opens test attachments while the window is available.
    # Those files are not necessarily in closed-test Materials yet, so checking
    # only notes and closed materials incorrectly returned 404 ("Missing PDF").
    # Authorize only published tests assigned to this student's batch/group and
    # only the QP/answer-sheet URLs the paper endpoint exposes for that window.
    if fid not in authorized_ids:
        from routers.student_tests import matches_target, window_state

        now = datetime.now(timezone.utc)
        now_ms = int(now.timestamp() * 1000)
        lockouts = await access_lib.off_intervals(db, sid, account)
        async for test in db[MENTOR_TESTS].find({"published": True}).sort("createdAt", -1).limit(500):
            if not matches_target(test, account):
                continue
            extra_minutes = access_lib.credit_for(lockouts, test, now)
            student_view = access_lib.shifted_view(test, extra_minutes)
            if window_state(student_view, now_ms) == "closed":
                continue
            attachment_urls = (
                str(test.get("paper_url") or "").strip(),
                str(test.get("answer_sheet_url") or "").strip(),
            )
            if any(
                (match := re.search(r"(?:/d/|[?&]id=)([A-Za-z0-9_-]{5,200})", url))
                and match.group(1) == fid
                for url in attachment_urls
            ):
                authorized_ids.add(fid)
                break

    if fid not in authorized_ids:
        raise HTTPException(status_code=404, detail="Document not found.")

    from routers.notes_inbox import DRIVE, _drive_headers

    def fetch_drive_file():
        upstream = requests.get(
            f"{DRIVE}/files/{fid}",
            headers=_drive_headers(),
            params={"alt": "media", "supportsAllDrives": "true"},
            timeout=(10, 90),
            stream=True,
        )
        if upstream.status_code >= 400:
            upstream.close()
            return upstream.status_code, b"", ""
        chunks = []
        size = 0
        try:
            for chunk in upstream.iter_content(chunk_size=1024 * 256):
                if not chunk:
                    continue
                size += len(chunk)
                if size > 100 * 1024 * 1024:
                    return 413, b"", ""
                chunks.append(chunk)
        finally:
            upstream.close()
        return 200, b"".join(chunks), upstream.headers.get("Content-Type", "application/pdf")

    try:
        status, pdf_bytes, mime_type = await asyncio.to_thread(fetch_drive_file)
    except Exception as exc:
        logger.warning("Student note Drive read failed for %s: %s", fid, exc)
        raise HTTPException(status_code=503, detail="Document temporarily unavailable. Please retry.") from exc
    if status == 413:
        raise HTTPException(status_code=413, detail="Document is too large to preview.")
    if status != 200 or not pdf_bytes:
        raise HTTPException(status_code=404, detail="Document file is unavailable.")
    mime_type = mime_type.split(";", 1)[0].strip().lower()
    if mime_type not in {"application/pdf", "application/octet-stream"} or not pdf_bytes.startswith(b"%PDF-"):
        raise HTTPException(status_code=415, detail="This attachment is not a readable PDF.")

    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Length": str(len(pdf_bytes)),
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": "inline; filename=protected-note.pdf",
        },
    )


async def _fetch_solved_sheets_by_student_day(
    db, from_day: date, to_day: date
) -> tuple[dict[tuple[str, date], dict], int]:
    """Read dedicated student_solved_sheets submissions (strictly separate from Daily Study Tracker)."""
    by_student_day: dict[tuple[str, date], dict] = {}
    row_count = 0
    cursor = db[STUDENT_SOLVED_SHEETS].find(
        {"date": {"$gte": from_day.isoformat(), "$lte": to_day.isoformat()}},
        {"_id": 0, "studentId": 1, "date": 1, "subjects": 1, "updatedAt": 1, "submittedAt": 1},
    )
    async for doc in cursor:
        sid = normalize_student_id(doc.get("studentId") or "")
        day = _parse_tracker_day(doc.get("date") or "")
        if not sid or not day or not (from_day <= day <= to_day):
            continue
        sq = _normalize_solved_questions(doc.get("subjects"))
        if not sq:
            continue
        enriched_sq: dict[str, dict] = {}
        for subj, detail in sq.items():
            d_copy = dict(detail)
            if d_copy.get("proofUrl"):
                d_copy["mentorProofUrl"] = _resolve_mentor_proof_url(d_copy.get("proofUrl"))
            enriched_sq[subj] = d_copy
        by_student_day[(sid, day)] = {
            "subjects": enriched_sq,
            "submittedAt": str(doc.get("updatedAt") or doc.get("submittedAt") or "").strip(),
        }
        row_count += 1
    return by_student_day, row_count


def _solved_history_entry(
    doc: dict,
    chapter_submissions: Optional[list[dict]] = None,
) -> Optional[dict]:
    """Normalize one Solved Sheets document for both student and mentor history views."""
    d_str = str(doc.get("date") or "")[:10]
    sq = _normalize_solved_questions(doc.get("subjects"))
    doc_chap_subs = (
        chapter_submissions
        if chapter_submissions is not None
        else _extract_doc_chapter_submissions(doc)
    )
    if not d_str or (not sq and not doc_chap_subs):
        return None

    sub_at = str(doc.get("updatedAt") or doc.get("submittedAt") or "").strip()
    items: list[dict] = []
    if doc_chap_subs:
        for csub in doc_chap_subs:
            p_url = str(csub.get("proofUrl") or "").strip()
            items.append({
                "subject": csub["subject"],
                "chapterId": str(csub.get("chapterId") or ""),
                "count": int(csub.get("count") or 0),
                "sheetName": str(csub.get("chapterName") or csub.get("sheetName") or "").strip(),
                "proofUrl": p_url,
                "mentorProofUrl": _resolve_mentor_proof_url(p_url) if p_url else "",
                "notes": str(csub.get("notes") or ""),
            })
    else:
        for subj in SOLVED_QUESTION_SUBJECTS:
            detail = sq.get(subj)
            if not detail:
                continue
            p_url = str(detail.get("proofUrl") or "").strip()
            items.append({
                "subject": subj,
                "chapterId": str(detail.get("chapterId") or ""),
                "count": int(detail.get("count") or 0),
                "sheetName": str(detail.get("sheetName") or "").strip(),
                "proofUrl": p_url,
                "mentorProofUrl": _resolve_mentor_proof_url(p_url) if p_url else "",
                "notes": str(detail.get("notes") or ""),
            })

    return {
        "date": d_str,
        "totalSolved": sum(int(item["count"]) for item in items),
        "subjects": sq,
        "items": items,
        "submittedAt": sub_at,
    }


async def _student_solved_history_page(
    db,
    student_id: str,
    before: Optional[date],
    limit: int,
) -> dict:
    """Newest-first Solved Sheets history with an exclusive date cursor."""
    query: dict[str, Any] = {"studentId": student_id}
    if before:
        query["date"] = {"$lt": before.isoformat()}
    docs = (
        await db[STUDENT_SOLVED_SHEETS]
        .find(query, {"_id": 0})
        .sort("date", -1)
        .limit(limit + 1)
        .to_list(length=limit + 1)
    )
    has_more = len(docs) > limit
    entries: list[dict] = []
    for doc in docs[:limit]:
        entry = _solved_history_entry(doc)
        if entry:
            entries.append(entry)
    next_before = None
    if has_more and entries:
        oldest = _parse_tracker_day(entries[-1].get("date"))
        if oldest:
            next_before = (oldest - timedelta(days=1)).isoformat()
    return {"items": entries, "nextBefore": next_before, "hasMore": has_more}


async def _student_solved_sheets_summary(db, student_id: str) -> dict:
    """Return a student's own Solved Sheets history, subject totals & mentor-assigned chapters."""
    today_iso = datetime.now(IST).date().isoformat()
    docs = (
        await db[STUDENT_SOLVED_SHEETS]
        .find({"studentId": student_id}, {"_id": 0})
        .sort("date", -1)
        .limit(180)
        .to_list(length=180)
    )
    entries: list[dict] = []
    all_chapter_subs: list[dict] = []
    by_subject = {subj: 0 for subj in SOLVED_QUESTION_SUBJECTS}
    sheets_by_subject = {subj: 0 for subj in SOLVED_QUESTION_SUBJECTS}
    today_subjects: list[str] = []
    dated: set[date] = set()
    total_sheets = 0

    for doc in docs:
        doc_chap_subs = _extract_doc_chapter_submissions(doc)
        entry = _solved_history_entry(doc, doc_chap_subs)
        if not entry:
            continue
        all_chapter_subs.extend(doc_chap_subs)
        d_str = entry["date"]
        day_obj = _parse_tracker_day(d_str)
        if day_obj:
            dated.add(day_obj)
        for item in entry["items"]:
            subj = item["subject"]
            cnt = int(item.get("count") or 0)
            p_url = str(item.get("proofUrl") or "").strip()
            by_subject[subj] = by_subject.get(subj, 0) + cnt
            if p_url:
                sheets_by_subject[subj] = sheets_by_subject.get(subj, 0) + 1
                total_sheets += 1
            if d_str == today_iso and subj not in today_subjects:
                today_subjects.append(subj)
        entries.append(entry)

    account = await db[STUDENT_ACCOUNTS].find_one(
        {"studentId": student_id},
        {"_id": 0, "batch": 1, "group": 1},
    ) or {}
    student_batch = str(account.get("batch") or "Unassigned").strip() or "Unassigned"
    student_group = str(account.get("group") or "").strip()

    all_chapters = (
        await db[SOLVED_QUESTION_CHAPTERS]
        .find({}, {"_id": 0})
        .sort("createdAt", -1)
        .limit(500)
        .to_list(length=500)
    )
    assigned_candidates = [
        chap for chap in all_chapters
        if _chapter_applies_to_student(chap, student_batch, student_group)
    ]
    chapter_ids = [str(chap.get("chapterId") or "") for chap in assigned_candidates]
    material_by_chapter_role: dict[tuple[str, str], dict] = {}
    if chapter_ids:
        material_cursor = (
            db[SOLVED_CHAPTER_FILES]
            .find(
                {"chapterId": {"$in": chapter_ids}, "role": {"$in": ["question", "answer"]}},
                {"_id": 0, "chapterId": 1, "role": 1, "fileId": 1, "fileName": 1, "mimeType": 1, "createdAt": 1},
            )
            .sort("createdAt", -1)
        )
        async for material in material_cursor:
            key = (str(material.get("chapterId") or ""), str(material.get("role") or ""))
            material_by_chapter_role.setdefault(key, material)

    assigned_chapters: list[dict] = []
    for chap in assigned_candidates:
        matched = _match_chapter_submission(chap, all_chapter_subs)
        cid_val = str(chap.get("chapterId") or "")
        qp_material = material_by_chapter_role.get((cid_val, "question"), {})
        answer_material = material_by_chapter_role.get((cid_val, "answer"), {})
        qp_file_id = chap.get("questionPaperFileId") or qp_material.get("fileId") or ""
        answer_file_id = chap.get("answerKeyFileId") or answer_material.get("fileId") or ""
        has_qp = bool(qp_file_id)
        has_ak = bool(answer_file_id or str(chap.get("answerKeyText") or "").strip())
        req_proof = bool(chap.get("requireProofForAnswer", True)) if has_ak else False
        is_submitted = matched is not None and (not req_proof or bool(matched.get("proofUrl")))
        answer_unlocked = bool(has_ak and is_submitted)
        assigned_chapters.append({
            "chapterId": cid_val,
            "subject": chap.get("subject") or "",
            "chapterName": chap.get("chapterName") or "",
            "batch": chap.get("batch") or "All Batches",
            "batches": _chapter_batches_list(chap),
            "group": chap.get("group") or "All Groups",
            "groups": _chapter_groups_list(chap),
            "targetQuestions": int(chap.get("targetQuestions") or 0),
            "dueDate": chap.get("dueDate") or "",
            "createdAt": chap.get("createdAt") or "",
            "submitted": is_submitted,
            "questionsSolved": int((matched or {}).get("count") or 0),
            "submittedDate": (matched or {}).get("date") or "",
            "proofUrl": (matched or {}).get("proofUrl") or "",
            "notes": (matched or {}).get("notes") or "",
            "hasQuestionPaper": has_qp,
            "questionPaperFileName": (chap.get("questionPaperFileName") or qp_material.get("fileName") or "") if has_qp else "",
            "questionPaperUrl": f"/api/mentor/api/student-dashboard/solved-chapter-files/{cid_val}/question" if has_qp else "",
            "hasAnswerKey": has_ak,
            "requireProofForAnswer": req_proof,
            "answerUnlocked": answer_unlocked,
            "answerKeyFileName": (chap.get("answerKeyFileName") or answer_material.get("fileName") or "") if answer_unlocked else "",
            "answerKeyUrl": (
                f"/api/mentor/api/student-dashboard/solved-chapter-files/{cid_val}/answer"
                if (answer_unlocked and answer_file_id)
                else ""
            ),
            "answerKeyText": (str(chap.get("answerKeyText") or "").strip()) if answer_unlocked else "",
        })

    today_date = datetime.now(IST).date()
    cursor = today_date if today_date in dated else today_date - timedelta(days=1)
    streak = 0
    while cursor in dated:
        streak += 1
        cursor = cursor - timedelta(days=1)

    return {
        "entries": entries,
        "assignedChapters": assigned_chapters,
        "chaptersCompleted": sum(1 for c in assigned_chapters if c.get("submitted")),
        "chaptersPending": sum(1 for c in assigned_chapters if not c.get("submitted")),
        "bySubject": by_subject,
        "sheetsBySubject": sheets_by_subject,
        "todaySubjects": today_subjects,
        "todaySubmitted": len(today_subjects) > 0,
        "totalQuestions": sum(by_subject.values()),
        "totalSheets": total_sheets,
        "daysSubmitted": len(dated),
        "streak": streak,
        "subjects": list(SOLVED_QUESTION_SUBJECTS),
    }


@router.get("/solved-questions-report")
async def solved_questions_report(
    from_value: Optional[str] = Query(default=None, alias="from"),
    to_value: Optional[str] = Query(default=None, alias="to"),
    batch: str = Query(default="All Batches"),
    group: str = Query(default="All Groups"),
    subject: str = Query(default="All Subjects"),
    chapter_id: str = Query(default="", alias="chapterId"),
    _mentor=Depends(require_mentor),
):
    """Subject-wise & Mentor-Chapter solved questions & practice sheet submission tracker.

    Strictly separate from Daily Study Tracker: reads exclusively from
    ``student_solved_sheets``, separating DT and GST into 8 canonical subjects
    and supporting mentor-created chapter completion tracking (`chapterId`).
    """
    today = datetime.now(IST).date()
    from_day = _parse_tracker_day(from_value) if from_value else today
    to_day = _parse_tracker_day(to_value) if to_value else from_day
    if not from_day or not to_day or from_day > to_day:
        raise HTTPException(status_code=400, detail="Valid from and to dates (YYYY-MM-DD, from <= to) are required.")
    if (to_day - from_day).days > 93:
        raise HTTPException(status_code=400, detail="Date range cannot exceed 93 days.")

    raw_subject = str(subject or "All Subjects").strip()
    canonical_subject = ""
    if raw_subject and raw_subject.lower() not in {"all", "all subjects", "all 8 subjects"}:
        canonical_subject = _canonical_solved_subject(raw_subject)
        if not canonical_subject:
            raise HTTPException(
                status_code=400,
                detail=f"Unknown subject. Choose one of: {', '.join(SOLVED_QUESTION_SUBJECTS)}.",
            )

    db = get_db()
    all_chapters = (
        await db[SOLVED_QUESTION_CHAPTERS]
        .find({}, {"_id": 0})
        .sort("createdAt", -1)
        .limit(500)
        .to_list(length=500)
    )
    requested_chapter_id = str(chapter_id or "").strip()
    selected_chapter_doc: Optional[dict] = None
    if requested_chapter_id:
        for ch in all_chapters:
            if ch.get("chapterId") == requested_chapter_id:
                selected_chapter_doc = ch
                break
        if not selected_chapter_doc:
            raise HTTPException(status_code=404, detail="Selected chapter assignment not found.")
        canonical_subject = str(selected_chapter_doc.get("subject") or canonical_subject)

    cfg = await _tracker_start_config(db)
    accounts = await db[STUDENT_ACCOUNTS].find(
        {},
        {
            "_id": 0,
            "studentId": 1,
            "studentName": 1,
            "attempt": 1,
            "batch": 1,
            "group": 1,
            "joinedOn": 1,
            "master": 1,
            "status": 1,
            "removedAt": 1,
            "accessEnabled": 1,
            "accessReason": 1,
        },
    ).to_list(length=5000)
    accounts, roster_source = await _tracker_roster(accounts)
    exemptions_by_student: dict[str, set[str]] = {}
    for exemption_doc in await exemptions_lib.all_exemptions(db):
        exemption_sid = normalize_student_id(exemption_doc.get("studentId") or "")
        if exemption_sid:
            exemptions_by_student[exemption_sid] = set(
                exemptions_lib.normalize_subjects(exemption_doc.get("subjects"))
            )
    solved_by_student_day, solved_row_count = await _fetch_solved_sheets_by_student_day(db, from_day, to_day)

    all_subs_by_student: dict[str, list[dict]] = {}
    if all_chapters:
        all_cursor = db[STUDENT_SOLVED_SHEETS].find(
            {},
            {"_id": 0, "studentId": 1, "date": 1, "subjects": 1, "chapterSubmissions": 1, "updatedAt": 1, "submittedAt": 1},
        )
        async for doc in all_cursor:
            sid_key = normalize_student_id(doc.get("studentId") or "")
            if not sid_key:
                continue
            all_subs_by_student.setdefault(sid_key, []).extend(_extract_doc_chapter_submissions(doc))

    attendance_map = await attendance_lib.attendance_index(db, from_day, to_day)
    requested_batch = str(batch or "All Batches").strip()
    all_batches_seen: set[str] = set()
    window_days = [from_day + timedelta(days=offset) for offset in range((to_day - from_day).days + 1)]

    eligible_roster: list[tuple[str, dict, str, str]] = []
    for account in accounts:
        if (
            account.get("master")
            or _is_removed(account)
            or _access_blocked(account)
            or _attempt_ym(account.get("attempt") or "", account.get("batch") or "") != (2027, 1)
        ):
            continue
        sid = normalize_student_id(account.get("studentId") or "")
        if not sid:
            continue
        account_batch = str(account.get("batch") or "Unassigned").strip() or "Unassigned"
        account_group = str(account.get("group") or "Unassigned").strip() or "Unassigned"
        all_batches_seen.add(account_batch)
        eligible_roster.append((sid, account, account_batch, account_group))

    report_chapters = [
        ch for ch in all_chapters
        if _chapter_matches_mentor_scope(ch, requested_batch, group)
    ]
    exact_cohort_scope = (
        requested_batch not in {"", "All", "All Batches"}
        and _chapter_group_bucket(group) != "all"
    )
    chapters_summary: list[dict] = []
    for ch in report_chapters:
        enriched_ch = _enrich_mentor_chapter_doc(ch)
        ch_req_proof = bool(enriched_ch.get("hasAnswerKey") and enriched_ch.get("requireProofForAnswer", True))
        ch_expected = 0
        ch_submitted = 0
        ch_questions = 0
        for sid, _acc, acc_batch, acc_group in eligible_roster:
            if requested_batch not in {"", "All Batches"} and acc_batch != requested_batch:
                continue
            if not _matches_group_filter(acc_group, group):
                continue
            if not exact_cohort_scope and not _chapter_applies_to_student(ch, acc_batch, acc_group):
                continue
            if _canonical_solved_subject(ch.get("subject")) in exemptions_by_student.get(sid, set()):
                continue
            ch_expected += 1
            matched = _match_chapter_submission(ch, all_subs_by_student.get(sid, []))
            if matched is not None and (not ch_req_proof or bool(matched.get("proofUrl"))):
                ch_submitted += 1
                ch_questions += int(matched.get("count") or 0)
        ch_pending = max(0, ch_expected - ch_submitted)
        chapters_summary.append({
            **enriched_ch,
            "expectedCount": ch_expected,
            "submittedCount": ch_submitted,
            "notSubmittedCount": ch_pending,
            "totalQuestionsSolved": ch_questions,
            "submissionRate": round((ch_submitted / ch_expected) * 100) if ch_expected else 0,
        })

    subject_totals = {
        subj: {
            "subject": subj,
            "group": SUBJECT_GROUP_KEY.get(subj, ""),
            "questionsSolved": 0,
            "studentsSubmitted": 0,
            "sheetsUploaded": 0,
        }
        for subj in SOLVED_QUESTION_SUBJECTS
    }

    items = []
    for sid, account, account_batch, account_group in eligible_roster:
        if requested_batch not in {"", "All Batches"} and account_batch != requested_batch:
            continue
        if not _matches_group_filter(account_group, group):
            continue
        if selected_chapter_doc and not _chapter_applies_to_student(selected_chapter_doc, account_batch, account_group):
            continue

        effective_start, _start_source = _effective_tracker_start(account, cfg)
        expected_from = max(from_day, effective_start) if effective_start else from_day
        expected_days = [d for d in window_days if d >= expected_from]

        by_subject = {subj: 0 for subj in SOLVED_QUESTION_SUBJECTS}
        subjects_logged_set: set[str] = set()
        sheets: list[dict] = []
        daily_entries: list[dict] = []
        submitted_days_set: set[date] = set()
        leave_days_list: list[str] = []
        absent_days_list: list[str] = []

        for day in window_days:
            sq_record = solved_by_student_day.get((sid, day))
            att = attendance_map.get((sid, day))
            if sq_record:
                sq = sq_record.get("subjects") or {}
                submitted_days_set.add(day)
                day_total = 0
                first_proof = ""
                for subj, detail in sq.items():
                    cnt = int(detail.get("count") or 0)
                    day_total += cnt
                    by_subject[subj] = by_subject.get(subj, 0) + cnt
                    subjects_logged_set.add(subj)
                    s_proof = str(detail.get("proofUrl") or "").strip()
                    s_name = str(detail.get("sheetName") or "").strip()
                    if s_proof and not first_proof:
                        first_proof = s_proof
                    if s_proof or s_name or cnt > 0:
                        sheets.append({
                            "date": day.isoformat(),
                            "subject": subj,
                            "count": cnt,
                            "sheetName": s_name,
                            "proofUrl": s_proof,
                            "mentorProofUrl": _resolve_mentor_proof_url(s_proof),
                        })
                daily_entries.append({
                    "date": day.isoformat(),
                    "subjects": ", ".join(sq.keys()),
                    "totalSolved": day_total,
                    "solvedQuestions": sq,
                    "proofUrl": first_proof,
                    "mentorProofUrl": _resolve_mentor_proof_url(first_proof),
                    "submissionTime": sq_record.get("submittedAt") or "",
                })
            elif day in expected_days:
                kind = str((att or {}).get("kind") or "")
                if kind == "leave":
                    leave_days_list.append(day.isoformat())
                elif kind == "absent":
                    absent_days_list.append(day.isoformat())

        chapter_match: Optional[dict] = None
        if selected_chapter_doc:
            raw_match = _match_chapter_submission(
                selected_chapter_doc, all_subs_by_student.get(sid, [])
            )
            sel_enriched = _enrich_mentor_chapter_doc(selected_chapter_doc)
            sel_req_proof = bool(sel_enriched.get("hasAnswerKey") and sel_enriched.get("requireProofForAnswer", True))
            chapter_match = raw_match if (raw_match and (not sel_req_proof or bool(raw_match.get("proofUrl")))) else None
            not_expected = False
            excused_count = len(leave_days_list) + len(absent_days_list)
            missed_days_count = 0 if chapter_match else 1
            if chapter_match:
                status = "submitted"
                has_selected_subject = True
                selected_solved = int(chapter_match.get("count") or 0)
                ch_subj = str(selected_chapter_doc.get("subject") or "")
                by_subject[ch_subj] = selected_solved
                subjects_logged_set.add(ch_subj)
                c_proof = str(chapter_match.get("proofUrl") or "").strip()
                sheets = [{
                    "date": str(chapter_match.get("date") or ""),
                    "subject": ch_subj,
                    "chapterId": str(selected_chapter_doc.get("chapterId") or ""),
                    "count": selected_solved,
                    "sheetName": str(selected_chapter_doc.get("chapterName") or ""),
                    "proofUrl": c_proof,
                    "mentorProofUrl": _resolve_mentor_proof_url(c_proof) if c_proof else "",
                    "notes": str(chapter_match.get("notes") or ""),
                }]
            elif len(expected_days) > 0 and excused_count >= len(expected_days):
                status = "leave" if leave_days_list else "absent"
                has_selected_subject = False
                selected_solved = 0
            else:
                status = "not_submitted"
                has_selected_subject = False
                selected_solved = 0
            total_solved_all = sum(by_subject.values())
        else:
            not_expected = len(expected_days) == 0 and len(submitted_days_set) == 0
            subject_applicable = (
                True
                if not canonical_subject
                else (_subject_applicable_to_group(canonical_subject, account_group) or canonical_subject in subjects_logged_set)
            )
            if canonical_subject and not subject_applicable:
                continue

            expected_submitted = sum(1 for d in expected_days if d in submitted_days_set)
            excused_count = len(leave_days_list) + len(absent_days_list)
            missed_days_count = max(0, len(expected_days) - expected_submitted - excused_count)

            total_solved_all = sum(by_subject.values())
            selected_solved = by_subject.get(canonical_subject, 0) if canonical_subject else total_solved_all
            has_selected_subject = (
                (canonical_subject in subjects_logged_set)
                if canonical_subject
                else bool(subjects_logged_set)
            )

            if not_expected:
                status = "not_expected"
            elif has_selected_subject:
                status = "submitted"
            elif canonical_subject and submitted_days_set:
                status = "logged_other"
            elif len(expected_days) > 0 and excused_count >= len(expected_days):
                status = "leave" if leave_days_list else "absent"
            else:
                status = "not_submitted"

        student_exempt_subjects = exemptions_by_student.get(sid, set())
        if canonical_subject:
            applicable_subjects = (
                [canonical_subject]
                if _subject_applicable_to_group(canonical_subject, account_group)
                or canonical_subject in subjects_logged_set
                else []
            )
        else:
            applicable_subjects = [
                subj
                for subj in SOLVED_QUESTION_SUBJECTS
                if _subject_applicable_to_group(subj, account_group)
            ]
        applicable_exempt_subjects = [
            subj for subj in applicable_subjects if subj in student_exempt_subjects
        ]
        required_subjects = [
            subj for subj in applicable_subjects if subj not in student_exempt_subjects
        ]
        pending_subjects = [
            subj for subj in required_subjects if subj not in subjects_logged_set
        ]
        submitted_subjects = [
            subj for subj in required_subjects if subj in subjects_logged_set
        ]
        exempt_subjects = applicable_exempt_subjects
        if applicable_subjects and not required_subjects:
            exemption_status = "Fully exempt"
        elif applicable_exempt_subjects:
            exemption_status = "Partially exempt"
        else:
            exemption_status = "Not exempt"
        if exemption_status == "Fully exempt" and status != "submitted":
            status = "exempt"

        student_chapter_records = _chapter_records_for_student(
            report_chapters,
            all_subs_by_student.get(sid, []),
            account_batch,
            account_group,
            student_exempt_subjects,
            selected_chapter_doc,
            canonical_subject,
            exact_cohort_scope,
        )
        if student_chapter_records:
            # Assigned chapters are the authoritative solved-question work for
            # this report. Daily subject rollups can omit chapter submissions,
            # cap a subject at 500, or include unrelated sheets; none of those
            # may change the per-chapter counts shown in the page and PDF.
            not_expected = False
            applicable_subjects = [
                subj for subj in SOLVED_QUESTION_SUBJECTS
                if any(record.get("subject") == subj for record in student_chapter_records)
            ]
            applicable_exempt_subjects = [
                subj for subj in applicable_subjects if subj in student_exempt_subjects
            ]
            required_subjects = [
                subj for subj in applicable_subjects if subj not in student_exempt_subjects
            ]
            exemption_status = (
                "Fully exempt" if applicable_subjects and not required_subjects
                else "Partially exempt" if applicable_exempt_subjects
                else "Not exempt"
            )
            by_subject = {subj: 0 for subj in SOLVED_QUESTION_SUBJECTS}
            subjects_logged_set = set()
            sheets = []
            submitted_days_set = set()
            for record in student_chapter_records:
                if not record.get("submitted"):
                    continue
                subj = record["subject"]
                by_subject[subj] = by_subject.get(subj, 0) + int(record.get("questionsSolved") or 0)
                subjects_logged_set.add(subj)
                submitted_day = _parse_tracker_day(record.get("submittedDate") or "")
                if submitted_day:
                    submitted_days_set.add(submitted_day)
                sheets.append({
                    "date": record.get("submittedDate") or "",
                    "subject": subj,
                    "chapterId": record.get("chapterId") or "",
                    "count": int(record.get("questionsSolved") or 0),
                    "sheetName": record.get("chapterName") or "",
                    "proofUrl": record.get("proofUrl") or "",
                    "mentorProofUrl": record.get("mentorProofUrl") or "",
                    "notes": record.get("notes") or "",
                })
            total_solved_all = sum(by_subject.values())
            selected_solved = by_subject.get(canonical_subject, 0) if canonical_subject else total_solved_all
            has_selected_subject = bool(subjects_logged_set)
            if has_selected_subject:
                status = "submitted"
            elif status in {"submitted", "logged_other"}:
                status = "not_submitted"
            if exemption_status == "Fully exempt" and status != "submitted":
                status = "exempt"
            pending_subjects = [
                subj for subj in required_subjects if subj not in subjects_logged_set
            ]
            submitted_subjects = [
                subj for subj in required_subjects if subj in subjects_logged_set
            ]
            exempt_subjects = applicable_exempt_subjects

        latest_proof = ""
        if chapter_match and chapter_match.get("proofUrl"):
            latest_proof = str(chapter_match.get("proofUrl") or "")
        else:
            for sheet in sheets:
                if sheet.get("proofUrl"):
                    latest_proof = str(sheet.get("proofUrl") or "")
            if not latest_proof:
                for d_entry in reversed(daily_entries):
                    if d_entry.get("proofUrl"):
                        latest_proof = d_entry.get("proofUrl") or ""
                        break

        if not not_expected:
            for subj in SOLVED_QUESTION_SUBJECTS:
                q_count = by_subject.get(subj, 0)
                subject_totals[subj]["questionsSolved"] += q_count
                if subj in subjects_logged_set:
                    subject_totals[subj]["studentsSubmitted"] += 1
                subj_sheets = sum(
                    1 for s in sheets if s.get("subject") == subj and s.get("proofUrl")
                )
                subject_totals[subj]["sheetsUploaded"] += subj_sheets

        items.append({
            "studentId": sid,
            "studentName": str(account.get("studentName") or sid).strip() or sid,
            "batch": account_batch,
            "group": account_group,
            "accessEnabled": account.get("accessEnabled") is not False,
            "accessReason": account.get("accessReason") or "",
            "joinedOn": _parse_tracker_day(account.get("joinedOn") or "").isoformat()
            if _parse_tracker_day(account.get("joinedOn") or "")
            else None,
            "effectiveStart": effective_start.isoformat() if effective_start else None,
            "notExpected": not_expected,
            "status": status,
            "submittedAnyLog": bool(submitted_days_set) or bool(chapter_match),
            "submittedSolved": bool(has_selected_subject),
            "expectedDays": len(expected_days),
            "submittedDays": len(submitted_days_set),
            "missedDays": missed_days_count,
            "leaveDays": len(leave_days_list),
            "absentDays": len(absent_days_list),
            "totalSolved": selected_solved,
            "totalSolvedAllSubjects": total_solved_all,
            "bySubject": by_subject,
            "applicableSubjects": applicable_subjects,
            "submittedSubjects": submitted_subjects,
            "pendingSubjects": pending_subjects,
            "exemptSubjects": exempt_subjects,
            "exemptionStatus": exemption_status,
            "sheets": sheets,
            "chapterRecords": student_chapter_records,
            "chapterSubmission": chapter_match,
            "latestProofUrl": latest_proof,
            "latestMentorProofUrl": _resolve_mentor_proof_url(latest_proof) if latest_proof else "",
            "dailyEntries": list(reversed(daily_entries)),
        })

    status_rank = {
        "not_submitted": 0,
        "logged_other": 1,
        "submitted": 2,
        "exempt": 3,
        "leave": 4,
        "absent": 5,
        "not_expected": 6,
    }
    items.sort(
        key=lambda row: (
            status_rank.get(row.get("status") or "", 9),
            -int(row.get("totalSolved") or 0),
            str(row.get("studentName") or "").lower(),
            str(row.get("studentId") or ""),
        )
    )

    expected_items = [r for r in items if not r.get("notExpected")]
    submitted_solved = sum(1 for r in expected_items if r.get("status") == "submitted")
    logged_other = sum(1 for r in expected_items if r.get("status") == "logged_other")
    exempt = sum(1 for r in expected_items if r.get("status") == "exempt")
    excused = sum(1 for r in expected_items if r.get("status") in {"leave", "absent", "exempt"})
    not_submitted = sum(1 for r in expected_items if r.get("status") in {"not_submitted", "logged_other"})
    countable = max(0, len(expected_items) - excused)
    rate = round((submitted_solved / countable) * 100) if countable else 0
    total_questions = sum(int(r.get("totalSolved") or 0) for r in expected_items)
    total_sheets = sum(
        sum(1 for s in (r.get("sheets") or []) if s.get("proofUrl"))
        for r in expected_items
    )

    selected_chapter_summary = None
    if selected_chapter_doc:
        selected_chapter_summary = next(
            (c for c in chapters_summary if c.get("chapterId") == selected_chapter_doc.get("chapterId")),
            selected_chapter_doc,
        )

    return {
        "from": from_day.isoformat(),
        "to": to_day.isoformat(),
        "selectedBatch": requested_batch,
        "selectedGroup": group,
        "selectedSubject": canonical_subject or "All Subjects",
        "selectedChapterId": requested_chapter_id,
        "selectedChapter": selected_chapter_summary,
        "chapters": chapters_summary,
        "subjects": list(SOLVED_QUESTION_SUBJECTS),
        "batches": ["All Batches"] + sorted(all_batches_seen),
        "summary": {
            "expectedCount": len(expected_items),
            "submittedCount": submitted_solved,
            "submittedSolvedCount": submitted_solved,
            "loggedOnlyCount": logged_other,
            "notSubmittedCount": not_submitted,
            "excusedCount": excused,
            "exemptCount": exempt,
            "countable": countable,
            "submissionRate": rate,
            "totalQuestionsSolved": total_questions,
            "totalSheetsUploaded": total_sheets,
        },
        "subjectTotals": [subject_totals[s] for s in SOLVED_QUESTION_SUBJECTS],
        "items": items,
        "sources": {
            "solvedSheetRows": solved_row_count,
            "roster": roster_source,
            "separateFromTracker": True,
        },
        "generatedAt": _now(),
    }


@router.post("/solved-questions-remind")
async def solved_questions_remind(
    body: SolvedQuestionsRemindBody,
    _mentor=Depends(require_mentor),
):
    """Send a push notification + in-app mentor reminder to non-submitting students."""
    db = get_db()
    target_date = str(body.date or _today())[:10]
    canon_subj = _canonical_solved_subject(body.subject) if body.subject else ""
    chap_label = str(body.chapterName or "").strip()
    if not chap_label and body.chapterId:
        chap_doc = await db[SOLVED_QUESTION_CHAPTERS].find_one(
            {"chapterId": str(body.chapterId).strip()}, {"_id": 0}
        )
        if chap_doc:
            chap_label = str(chap_doc.get("chapterName") or "").strip()
            canon_subj = canon_subj or str(chap_doc.get("subject") or "")
    if chap_label:
        default_msg = (
            f"Reminder: Please submit your solved questions for {canon_subj} — {chap_label} in Solved Questions."
            if canon_subj
            else f"Reminder: Please submit your solved questions for {chap_label} in Solved Questions."
        )
    else:
        default_msg = (
            f"Reminder: Please submit your {canon_subj} solved questions & practice sheet for {target_date} in Solved Sheets."
            if canon_subj
            else f"Reminder: Please submit today's subject-wise solved questions & practice sheet ({target_date}) in Solved Sheets."
        )
    msg_text = str(body.message or "").strip() or default_msg
    now = _now()

    seen: set[str] = set()
    reminded: list[str] = []
    exempt_skipped: list[str] = []
    for raw_sid in body.studentIds:
        sid = normalize_student_id(raw_sid or "")
        if not sid or sid in seen:
            continue
        seen.add(sid)
        account = await db[STUDENT_ACCOUNTS].find_one({"studentId": sid})
        if not account or account.get("master") or _is_removed(account) or _access_blocked(account):
            continue
        # Exemption filter: never remind a student for a subject they declared
        # exempt ("Do you have any exemptions?" popup / mentor override).
        exempt = await exemptions_lib.exempt_subjects(db, sid)
        if exempt:
            if canon_subj:
                if canon_subj in exempt:
                    exempt_skipped.append(sid)
                    continue
            elif exemptions_lib.is_fully_exempt(exempt):
                exempt_skipped.append(sid)
                continue
        doc = await _student_doc(db, sid)
        item = {
            "id": f"FB-SQ-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}-{len(reminded) + 1}",
            "studentId": sid,
            "date": _today(),
            "mentor": "Ujjwal Pathak",
            "message": msg_text,
        }
        feedback = [item] + list(doc.get("feedback") or [])
        await db[DASHBOARD_STUDENTS].update_one(
            {"studentId": sid},
            {"$set": {"studentId": sid, "feedback": feedback[:200], "updatedAt": now}},
            upsert=True,
        )
        push_service.spawn(push_service.push_to_student(
            sid,
            "📝 Solved Sheets Submission Reminder",
            msg_text[:180],
            link="solvedsheets",
            tag=f"solved-remind-{target_date}-{sid}",
        ))
        reminded.append(sid)

    return {
        "ok": True,
        "remindedCount": len(reminded),
        "studentIds": reminded,
        "exemptSkipped": exempt_skipped,
        "message": msg_text,
    }


@router.get("/tracker-missed-report")
async def tracker_missed_report(
    from_value: Optional[str] = Query(default=None, alias="from"),
    to_value: Optional[str] = Query(default=None, alias="to"),
    scope: str = Query(default="range"),
    _mentor=Depends(require_mentor),
):
    normalized_scope = str(scope or "range").strip().lower()
    full_history = normalized_scope in {"full", "joined-to-date", "joined_to_date"}
    if not full_history and normalized_scope != "range":
        raise HTTPException(status_code=400, detail="Scope must be range or joined-to-date.")

    today = datetime.now(IST).date()
    if full_history:
        # The exact start is resolved after loading the roster and complete
        # tracker history. The end is deliberately always today in India.
        from_day = None
        to_day = today
    else:
        from_day = _parse_tracker_day(from_value)
        to_day = _parse_tracker_day(to_value)
        if not from_day or not to_day:
            raise HTTPException(status_code=400, detail="From and To must be valid YYYY-MM-DD dates.")
        if from_day > to_day:
            raise HTTPException(status_code=400, detail="From date cannot be after To date.")
        if (to_day - from_day).days > 365:
            raise HTTPException(status_code=400, detail="Choose a date range of 366 days or fewer.")
        if to_day > today:
            raise HTTPException(status_code=400, detail="To date cannot be in the future.")
        history_floor = min(TRACKER_HISTORY_FLOOR, today)
        if to_day < history_floor:
            raise HTTPException(status_code=400, detail=f"Tracker attendance is available from {history_floor.isoformat()}.")
        from_day = max(from_day, history_floor)

    db = get_db()
    accounts = await db[STUDENT_ACCOUNTS].find(
        {},
        {
            "studentId": 1,
            "studentName": 1,
            "group": 1,
            "batch": 1,
            "attempt": 1,
            "joinedOn": 1,
            "master": 1,
            "status": 1,
            "removedAt": 1,
            "accessEnabled": 1,
        },
    ).to_list(length=2000)
    accounts, roster_source = await _tracker_roster(accounts)
    try:
        form_submissions = await asyncio.to_thread(_fetch_tracker_submissions_sync)
    except Exception as exc:
        raise HTTPException(status_code=502, detail="Tracker form data could not be loaded. No report was calculated.") from exc
    mongo_submissions = await _fetch_mongo_tracker_submissions(db)
    submissions = form_submissions + mongo_submissions

    if full_history:
        resolved_start = _full_tracker_history_start(accounts, submissions, today)
        from_day = max(resolved_start, min(TRACKER_HISTORY_FLOOR, today))
        if (to_day - from_day).days > 1095:
            raise HTTPException(status_code=400, detail="Full tracker history exceeds the supported three-year window.")

    cfg = await _tracker_start_config(db, create_if_missing=False)
    report = _build_missed_tracker_report(
        accounts,
        submissions,
        from_day,
        to_day,
        use_submission_start_for_missing_joined=full_history,
        cfg=cfg,
        attendance=await attendance_lib.attendance_index(db, from_day, to_day),
    )
    report["scope"] = "joined-to-date" if full_history else "range"
    report["source"] = "Form responses 1 + Mongo study logs"
    report["sourceSubmissionRows"] = len(form_submissions)
    report["sourceMongoRows"] = len(mongo_submissions)
    report["rosterSource"] = roster_source
    report["historyFloor"] = min(TRACKER_HISTORY_FLOOR, today).isoformat()
    report["generatedAt"] = _now()
    return JSONResponse(report, headers={"Cache-Control": "no-store"})


class TrackerStartConfigBody(BaseModel):
    batchStarts: dict = {}
    overrides: dict = {}


@router.get("/tracker-start-config")
async def get_tracker_start_config(_mentor=Depends(require_mentor)):
    """Mentor view of batch start dates + per-student tracker start overrides."""
    db = get_db()
    cfg = await _tracker_start_config(db)
    return {"ok": True, "batchStarts": cfg["batchStarts"], "overrides": cfg["overrides"]}


@router.post("/tracker-start-config")
async def set_tracker_start_config(body: TrackerStartConfigBody, _mentor=Depends(require_mentor)):
    """Set/clear batch start dates and per-student overrides (null clears)."""
    db = get_db()
    cfg = await _tracker_start_config(db)
    batch_starts = dict(cfg.get("batchStarts") or {})
    overrides = dict(cfg.get("overrides") or {})
    for key, value in (body.batchStarts or {}).items():
        name = str(key or "").strip()
        if not name:
            continue
        if value in (None, ""):
            batch_starts.pop(name, None)
        else:
            parsed = _parse_tracker_day(value)
            if not parsed:
                raise HTTPException(status_code=400, detail=f"Invalid batch start date for {name}.")
            batch_starts[name] = parsed.isoformat()
    for key, value in (body.overrides or {}).items():
        sid = normalize_student_id(key or "")
        if not sid:
            continue
        if value in (None, ""):
            overrides.pop(sid, None)
        else:
            parsed = _parse_tracker_day(value)
            if not parsed:
                raise HTTPException(status_code=400, detail=f"Invalid start date for {sid}.")
            overrides[sid] = parsed.isoformat()
    await db[TRACKER_CONFIG].update_one(
        {"_id": "config"},
        {"$set": {"batchStarts": batch_starts, "overrides": overrides, "updatedAt": _now()}},
        upsert=True,
    )
    return {"ok": True, "batchStarts": batch_starts, "overrides": overrides}


def _import_allowed(request: Request) -> bool:
    if settings.dev_auth_bypass:
        return True
    header = (request.headers.get("X-UMP-Import") or "").strip()
    expected = (getattr(settings, "student_import_key", "") or "").strip()
    if expected and header and header == expected:
        return True
    return False


class DashboardStudentItem(BaseModel):
    model_config = ConfigDict(extra="ignore")
    studentId: str = Field(min_length=1, max_length=64)
    studentName: str = ""
    stats: Any = None
    studyLog: Any = None
    reports: Any = None
    mentorNotes: Any = None
    feedback: Any = None
    notes: Any = None


class DashboardImportBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    announcements: Optional[list] = None
    leaderboard: Optional[list] = None
    notes: Optional[list] = None
    students: list[DashboardStudentItem] = Field(default_factory=list, max_length=2000)


class DashboardGetBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    action: str = ""
    studentId: Optional[str] = None
    payload: Optional[dict] = None


class DashboardWriteBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    studentId: Optional[str] = None
    action: str = ""
    payload: Optional[dict] = None
    result: Optional[Any] = None


def _parse_day(value):
    try:
        return datetime.strptime(str(value or "")[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def _merge_logs(old, new) -> list:
    """One row per date+topic+hours. Extra proof-only copies from dual-write are collapsed."""
    best = {}
    order = []
    optional_str_fields = (
        "tomorrowTarget",
        "reason",
        "mentorSupport",
        "targetCompleted",
        "submittedAt",
    )
    for row in list(new or []) + list(old or []):
        if not isinstance(row, dict):
            continue
        try:
            hours = round(float(row.get("hours") or 0), 2)
        except (TypeError, ValueError):
            hours = 0.0
        date = str(row.get("date") or "")[:10]
        topic = str(row.get("topic") or row.get("subjects") or "")
        proof = str(row.get("proof") or "")
        if not date and not hours:
            continue
        solved_questions = _normalize_solved_questions(row.get("solvedQuestions"))
        key = (date, topic, hours)
        current = best.get(key)
        if current is None:
            merged_row: dict[str, Any] = {
                "date": date,
                "topic": topic,
                "hours": hours,
                "proof": proof,
            }
            if solved_questions:
                merged_row["solvedQuestions"] = solved_questions
                merged_row["totalSolved"] = sum(
                    int(v.get("count") or 0) for v in solved_questions.values()
                )
            for field in optional_str_fields:
                val = str(row.get(field) or "").strip()
                if val:
                    merged_row[field] = val
            best[key] = merged_row
            order.append(key)
        else:
            if len(proof) > len(str(current.get("proof") or "")):
                current["proof"] = proof
            if solved_questions and not current.get("solvedQuestions"):
                current["solvedQuestions"] = solved_questions
                current["totalSolved"] = sum(
                    int(v.get("count") or 0) for v in solved_questions.values()
                )
            for field in optional_str_fields:
                val = str(row.get(field) or "").strip()
                if val and not current.get(field):
                    current[field] = val
    out = [best[key] for key in order]
    out.sort(key=lambda r: r.get("date") or "", reverse=True)
    return out[:400]


def _recompute_stats(logs: list, prev: Optional[dict] = None) -> dict:
    prev = dict(prev or {})
    today = datetime.now(IST).date()
    month_key = today.strftime("%Y-%m")
    week_start = today - timedelta(days=6)
    last7 = [0.0] * 7
    total = 0.0
    today_h = 0.0
    month_h = 0.0
    week_h = 0.0
    last_sub = ""
    entries = 0
    for row in logs or []:
        if not isinstance(row, dict):
            continue
        day = _parse_day(row.get("date"))
        try:
            hours = float(row.get("hours") or 0)
        except (TypeError, ValueError):
            hours = 0.0
        if not day or hours <= 0:
            continue
        entries += 1
        total += hours
        if day == today:
            today_h += hours
        if day.strftime("%Y-%m") == month_key:
            month_h += hours
        if week_start <= day <= today:
            week_h += hours
            last7[(day.weekday() + 1) % 7] += hours
        iso = day.isoformat()
        if iso > last_sub:
            last_sub = iso
    dated = set()
    for row in logs or []:
        if not isinstance(row, dict):
            continue
        day = _parse_day(row.get("date"))
        try:
            row_hours = float(row.get("hours") or 0)
        except (TypeError, ValueError):
            row_hours = 0.0
        if day and row_hours > 0:
            dated.add(day)
    cursor = today if today in dated else today - timedelta(days=1)
    streak = 0
    while cursor in dated:
        streak += 1
        cursor = cursor - timedelta(days=1)
    return {
        "totalHours": round(total, 2),
        "monthlyHours": round(month_h, 2),
        "weeklyHours": round(week_h, 2),
        "todayHours": round(today_h, 2),
        "averageHours": round(total / entries, 2) if entries else 0,
        "totalEntries": entries,
        "lastSubmission": last_sub,
        "last7": [round(x, 1) for x in last7],
        "streak": streak,
        # Rank fields are written by _rebuild_leaderboard and carried through here,
        # so recomputing hours never silently drops a student's ranking.
        "rank": int(prev.get("rank") or 0),
        "weeklyRank": int(prev.get("weeklyRank") or 0),
        "monthlyRank": int(prev.get("monthlyRank") or 0),
        "rankInBatch": int(prev.get("rankInBatch") or 0),
        "rankBatch": str(prev.get("rankBatch") or ""),
        "score": prev.get("score") or 0,
    }


def _weekly_reports_from_logs(logs: list, stats: Optional[dict] = None,
                              weekly_ranks: Optional[dict] = None) -> list:
    """Weekly reports. `weekly_ranks` maps week key -> ranked-for-that-week value.

    A week with no known rank reports ``None`` rather than 0, so clients stop
    showing "Rank #0" for history the backend cannot rank.
    """
    stats = dict(stats or {})
    weekly_ranks = dict(weekly_ranks or {})
    buckets: dict = {}
    for row in logs or []:
        if not isinstance(row, dict):
            continue
        day = _parse_day(row.get("date"))
        try:
            hours = float(row.get("hours") or 0)
        except (TypeError, ValueError):
            hours = 0.0
        if not day or hours <= 0:
            continue
        key = week_start_of(day).isoformat()
        bucket = buckets.setdefault(key, {"hours": 0.0, "days": set()})
        bucket["hours"] += hours
        bucket["days"].add(day)
    today = datetime.now(IST).date()
    this_week = week_start_of(today).isoformat()
    out = []
    for key in sorted(buckets.keys(), reverse=True):
        hours = round(buckets[key]["hours"], 1)
        if hours <= 0:
            continue
        if hours >= 35:
            level = "Excellent"
        elif hours >= 20:
            level = "Strong"
        else:
            level = "Progressing"
        start = datetime.strptime(key, "%Y-%m-%d").date()
        item = {
            "weekOf": start.strftime("%d %b %Y"),
            "weeklyHours": hours,
            "streak": int(stats.get("streak") or 0) if key == this_week else len(buckets[key]["days"]),
            "rank": (int(stats.get("weeklyRank") or stats.get("rank") or 0) if key == this_week
                     else weekly_ranks.get(key)),
            "level": level,
        }
        out.append(item)
    return out[:12]


RANK_DROP_COOLDOWN_HOURS = 24


async def _notify_rank_drops(db, rows: list, existing: dict) -> None:
    """Push to students who were just overtaken on the leaderboard.

    English, motivating, with a 24h per-student cooldown stored at
    ``stats.lastRankDropPush``. The named overtaker is the student who was
    ranked BELOW the victim before this rebuild and now sits directly ABOVE
    them. Best-effort: a no-op when FCM is not configured, and a rebuild must
    never fail because of it.
    """
    if not push_service.configured():
        return
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    cooldown_ms = RANK_DROP_COOLDOWN_HOURS * 3600 * 1000
    for row in rows:
        sid = str(row.get("studentId") or "")
        new_rank = int(row.get("rank") or 0)
        current = existing.get(sid) or {}
        old_rank = int(current.get("rank") or 0)
        if not sid or old_rank <= 0 or new_rank <= old_rank:
            continue  # newcomer, improved, or unchanged
        if now_ms - int(current.get("lastRankDropPush") or 0) < cooldown_ms:
            continue
        overtaker = None
        for other in rows:
            osid = str(other.get("studentId") or "")
            if not osid or osid == sid:
                continue
            o_new = int(other.get("rank") or 0)
            o_old = int((existing.get(osid) or {}).get("rank") or 0)
            # Was behind the victim before, is ahead of the victim now.
            if o_old > old_rank and 0 < o_new < new_rank:
                if overtaker is None or o_new > int(overtaker.get("rank") or 0):
                    overtaker = other
        if overtaker is None:
            continue  # window roll reshuffled ranks; nobody specifically overtook
        name = str(overtaker.get("studentName") or "").strip() or "Another student"
        # Reserve the cooldown BEFORE sending so a failed send can never turn
        # into repeat spam on the next rebuild.
        await db[DASHBOARD_STUDENTS].update_one(
            {"studentId": sid},
            {"$set": {"stats.lastRankDropPush": now_ms}},
        )
        push_service.spawn(push_service.push_to_student(
            sid,
            f"{name} overtook you on the leaderboard",
            f"You slipped to #{new_rank}. Put in the hours and take your spot back!",
            link="leaderboard",
            tag=f"rank-drop-{sid}",
        ))


async def _rebuild_leaderboard(db) -> None:
    """Recompute the stored leaderboard from live Mongo data.

    Rank is per Batch segment (owner decision), unique, and composite-scored. The
    stored rows keep every key the shipped app/APK reads, so installed clients get
    corrected ranks without a new build.
    """
    accounts = [account async for account in db[STUDENT_ACCOUNTS].find({}) if not _is_removed(account)]
    # Mongo-only on purpose: this runs inside student write requests, so it must
    # never wait on Google Sheets. The mentor endpoint merges the Sheet roster.
    roster_source = "Mongo"
    activities, sources = await _ranking_activities(db, accounts, include_sheets=False)
    today = datetime.now(IST).date()

    streaks = {}
    student_stats = {}
    async for doc in db[DASHBOARD_STUDENTS].find({}, {"studentId": 1, "stats": 1}):
        sid = normalize_student_id(doc.get("studentId") or "")
        if sid:
            stats = doc.get("stats") if isinstance(doc.get("stats"), dict) else {}
            student_stats[sid] = stats
            streaks[sid] = int(stats.get("streak") or 0)
    display = _display_fields(activities, today, streaks)

    by_batch = _ranked_segments(activities, "overall", "batch", today)
    by_batch_weekly = _ranked_segments(activities, "weekly", "batch", today)
    by_batch_monthly = _ranked_segments(activities, "monthly", "batch", today)

    # Two views of the same computation:
    #   batch_rank  -> position inside the student's own batch. The mentor
    #                  dashboard ranks this way (owner decision).
    #   global_rank -> position in the merged cohort list. This is what students
    #                  see, because the app renders one cross-batch table whose
    #                  rank column would otherwise repeat the same number.
    batch_rank = {r.student_id: r.rank for rows in by_batch_weekly.values() for r in rows}
    batch_rank_overall = {r.student_id: r.rank for rows in by_batch.values() for r in rows}
    global_rank = _global_positions(by_batch)
    weekly_rank = _global_positions(by_batch_weekly)
    monthly_rank = _global_positions(by_batch_monthly)

    flat = [r for rows in by_batch_weekly.values() for r in rows]
    # Not-yet-enrolled rows (rank 0) ride at the bottom so every ranked
    # student's position in this list still equals the rank stored on their
    # row — interleaving them by student id would desync tile and table.
    flat.sort(key=lambda r: (1 if r.not_ranked_reason is not None else 0,)
                            + ranking_lib.sort_key(r))

    # The stored board is the WEEKLY board (owner decision, 2026-10-13): the card
    # shows this week's hours, so the rank badge and the list order follow the
    # same week. The overall position rides along on every row for clients that
    # show both.
    week_start, week_end = _week_dates(today)

    rows = []
    for ranking in flat:
        row = _ranking_row(ranking, display.get(ranking.student_id) or {})
        sid = ranking.student_id
        row["rank"] = int(weekly_rank.get(sid) or 0)
        row["rankWeekly"] = int(weekly_rank.get(sid) or 0)
        row["rankOverall"] = int(global_rank.get(sid) or 0)
        row["rankInBatch"] = int(batch_rank.get(sid) or 0)
        row["rankOverallInBatch"] = int(batch_rank_overall.get(sid) or 0)
        row["weekStart"] = week_start
        row["weekEnd"] = week_end
        rows.append(row)

    # Push the period ranks onto each student's stats — but only when a value
    # actually changed, so a routinely-refreshing snapshot costs almost no writes.
    existing = {sid: (stats or {}) for sid, stats in student_stats.items()}
    for row in rows:
        sid = row["studentId"]
        target = {
            # `rank` must equal the student's position in the list they are shown,
            # otherwise the tile and the table disagree on the same screen.
            "rank": int(weekly_rank.get(sid) or 0),
            "rankOverall": int(global_rank.get(sid) or 0),
            "weeklyRank": int(weekly_rank.get(sid) or 0),
            "monthlyRank": int(monthly_rank.get(sid) or 0),
            "rankInBatch": int(batch_rank.get(sid) or 0),
            "score": row.get("score"),
            "rankBatch": row.get("batch") or "",
            "streak": int(row.get("streak") or 0),
        }
        current = existing.get(sid) or {}
        if all(current.get(key) == value for key, value in target.items()):
            continue
        await db[DASHBOARD_STUDENTS].update_one(
            {"studentId": sid},
            {"$set": {f"stats.{key}": value for key, value in target.items()}},
        )

    # Tell students who were just overtaken (best-effort, cooldown-guarded).
    # `existing` still holds the PRE-rebuild ranks, which is the comparison base.
    # The first rebuild after the rank basis switched to weekly must not compare
    # apples to oranges (old overall ranks vs new weekly ranks) and spam pushes.
    try:
        prior = await db[DASHBOARD_SHARED].find_one({"_id": "shared"}, {"leaderboardMeta": 1}) or {}
        prior_basis = str(((prior.get("leaderboardMeta") or {}).get("rankBasis")) or "")
        if prior_basis == "weekly":
            await _notify_rank_drops(db, rows, existing)
    except Exception:
        pass  # a push failure must never break the leaderboard rebuild

    await db[DASHBOARD_SHARED].update_one(
        {"_id": "shared"},
        {"$set": {
            "leaderboard": rows,
            "leaderboardMeta": {
                "generatedAt": _now(),
                "segment": "batch",
                "rankBasis": "weekly",
                "weekStart": week_start,
                "weekEnd": week_end,
                "historyFloor": TRACKER_HISTORY_FLOOR.isoformat(),
                "rosterSource": roster_source,
                **sources,
            },
        }},
        upsert=True,
    )


def _seconds_since(iso_value: str, now: datetime) -> Optional[float]:
    raw = str(iso_value or "").strip()
    if not raw:
        return None
    try:
        return (now - datetime.fromisoformat(raw)).total_seconds()
    except (TypeError, ValueError):
        return None


async def _claim_rebuild(db, now: datetime) -> bool:
    """Atomically claim the right to rebuild, so concurrent readers cannot stampede.

    A conditional upsert would be one round trip, but a failed condition turns into
    an insert and raises a duplicate-key error, which mongomock does not raise
    identically. This read-then-claim form behaves the same on both.
    """
    cutoff = (now - timedelta(seconds=LEADERBOARD_REBUILD_LOCK_SECONDS)).isoformat()
    claim = await db[DASHBOARD_SHARED].find_one({"_id": LEADERBOARD_REBUILD_CLAIM})
    if claim and str(claim.get("at") or "") > cutoff:
        return False            # someone rebuilt very recently
    try:
        if claim:
            result = await db[DASHBOARD_SHARED].update_one(
                {"_id": LEADERBOARD_REBUILD_CLAIM, "at": {"$lte": cutoff}},
                {"$set": {"at": now.isoformat()}},
            )
            return bool(result.modified_count)
        await db[DASHBOARD_SHARED].insert_one({"_id": LEADERBOARD_REBUILD_CLAIM, "at": now.isoformat()})
        return True
    except Exception:
        return False            # lost the race; the other caller is rebuilding


async def _leaderboard_snapshot(db, force: bool = False) -> dict:
    """The stored leaderboard, rebuilt automatically when it has gone stale.

    This is what makes ranks update by themselves. The installed app cannot request
    a refresh and there is no scheduler, so freshness is driven by reads: whichever
    request first finds the snapshot older than LEADERBOARD_MAX_AGE_SECONDS
    rebuilds it, everyone else keeps serving the existing rows. That also covers
    the case nobody submits anything — ranks still roll over correctly when the
    weekly window moves.
    """
    shared = await db[DASHBOARD_SHARED].find_one({"_id": "shared"}) or {}
    now = datetime.now(timezone.utc)

    if not force:
        # The snapshot's own timestamp is the single source of truth for freshness.
        # A missing timestamp means it has never been built (first run on a fresh
        # database), which is the only case that forces one.
        age = _seconds_since(((shared.get("leaderboardMeta") or {}).get("generatedAt")), now)
        if age is not None and age < LEADERBOARD_MAX_AGE_SECONDS:
            return shared

    if not await _claim_rebuild(db, now):
        return shared           # another request is already rebuilding

    await _rebuild_leaderboard(db)
    return await db[DASHBOARD_SHARED].find_one({"_id": "shared"}) or shared


def _all_groups(value: str) -> bool:
    """True when a group value means "every group".

    Students sheet stores their group as 'Group 1' / 'Group 2' / 'Both' — the
    string is 'Both', NOT 'Both Groups', so an exact match against the old
    label silently dropped Group 1/Group 2 notes for every Both student.
    """
    v = str(value or "").strip().lower()
    if not v:
        return True
    return (
        "both" in v
        or v == "all"
        or "combined" in v
        or "group 1 and 2" in v
        or "group i and ii" in v
    )


def _group_ok(note_group: str, student_group: str) -> bool:
    """Note visibility by CA group.

    - A note tagged both/all-groups (or untagged) reaches everyone.
    - A student in 'Both' (both groups) studies Group 1 and Group 2 subjects,
      so they see Group 1 and Group 2 notes too.
    - Otherwise the groups must match (case-insensitive).
    """
    if _all_groups(note_group) or _all_groups(student_group):
        return True
    return str(note_group or "").strip().lower() == str(student_group or "").strip().lower()


def _announcements_for_student(rows: list, account: Optional[dict]) -> list:
    """Shared announcements a student may read: their own batch, or "All Batches".

    An announcement published for one batch must not appear in another batch's
    app. The shared reader used to hand every shared row to every student, so a
    batch-targeted announcement leaked across the whole programme.
    """
    if not isinstance(rows, list):
        return []
    if not account:
        return rows
    batch = str(account.get("batch") or "").strip()
    out = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        audience = str(row.get("audience") or "All Batches").strip()
        if audience in ("", "All Batches", "All"):
            out.append(row)
            continue
        if batch and audience.lower() == batch.lower():
            out.append(row)
    return out


def _notes_for_student(notes: list, account: Optional[dict]) -> list:
    if not isinstance(notes, list):
        return []
    if not account:
        return notes
    batch = str(account.get("batch") or "")
    group = str(account.get("group") or "")
    # Sept 2026 attempt students (old cohort) see no material at all — the
    # program is open for Jan 2027 attempt onwards (same rule as login gate).
    # Master accounts keep full visibility for mentor testing.
    if not account.get("master") and not _attempt_access_allowed(
        str(account.get("attempt") or ""), batch
    ):
        return []
    out = []
    for note in notes:
        if not isinstance(note, dict):
            continue
        audience = str(note.get("audience") or "All Batches")
        note_group = str(note.get("group") or "Both Groups")
        # "All Batches" means every batch in the programme, but a note can still
        # name batches that must not receive it (e.g. a note published for the four
        # CA batches is not for Super 30). Master accounts keep full visibility.
        excluded = {str(b or "").strip().lower() for b in (note.get("excludeBatches") or [])}
        if not account.get("master") and batch.strip().lower() in excluded:
            continue
        # A note published to several batches is ONE row with a batch list.
        listed = {str(b or "").strip().lower() for b in (note.get("batches") or [])}
        if listed:
            batch_ok = "all batches" in listed or "all" in listed or batch.strip().lower() in listed
        else:
            batch_ok = audience in ("", "All Batches") or audience == batch
        group_ok = _group_ok(note_group, group)
        if batch_ok and group_ok:
            out.append(note)
    # Folder-wise (series) + chapter-wise order: subject → series → Ch 1, 2, 3 …
    # App list ko isi order me dikhata hai, isliye series folder ke andar files
    # chapter order me aati hain (upload order me nahi).
    out.sort(key=_note_order_key)
    return out


async def _closed_test_materials_for_student(db, student_id: str, account: Optional[dict]) -> list:
    """Expose a closed test's QP + answer paper in Materials, within its audience.

    These are virtual material rows: the existing Drive files are reused, and
    nothing is copied into Notes or uploaded a second time. A test with several
    chapter tags appears under each tagged chapter; untagged legacy tests fall
    back to the existing "Other material" folder.
    """
    if not student_id or not account:
        return []
    if not account.get("master") and not _attempt_access_allowed(
        str(account.get("attempt") or ""), str(account.get("batch") or "")
    ):
        return []

    # Share the exact audience, window, and access-makeup rules used by the test
    # list/paper endpoints, so a student's Materials view cannot close earlier
    # than their own extended window.
    from routers.student_tests import direct_download_url, matches_target, window_state

    now = datetime.now(timezone.utc)
    now_ms = int(now.timestamp() * 1000)
    lockouts = await access_lib.off_intervals(db, student_id, account)
    result = []
    async for test in db[MENTOR_TESTS].find({"published": True}).sort("createdAt", -1).limit(500):
        if not matches_target(test, account):
            continue
        extra_minutes = access_lib.credit_for(lockouts, test, now)
        student_view = access_lib.shifted_view(test, extra_minutes)
        if window_state(student_view, now_ms) != "closed":
            continue

        question_url = str(test.get("paper_url") or "").strip()
        answer_url = str(test.get("answer_sheet_url") or "").strip()
        answer_text = str(test.get("answer_sheet_text") or "").strip()
        resources = []
        if question_url:
            resources.append(("question-paper", "Question Paper", direct_download_url(question_url), ""))
        if answer_url:
            resources.append(("answer-paper", "Answer Paper", direct_download_url(answer_url), ""))
        elif answer_text:
            resources.append(("answer-paper", "Answer Paper", "", answer_text))
        if not resources:
            continue

        raw_chapters = test.get("chapters") or []
        if isinstance(raw_chapters, str):
            raw_chapters = [raw_chapters]
        chapters = list(dict.fromkeys(str(value).strip() for value in raw_chapters if str(value).strip()))
        legacy_chapter = str(test.get("chapter") or "").strip()
        if legacy_chapter and legacy_chapter not in chapters:
            chapters.append(legacy_chapter)
        if not chapters:
            chapters = ["Other material"]

        test_id = str(test.get("testId") or "").strip()
        title = str(test.get("title") or "Mentor test").strip()
        subject = str(test.get("subject") or "Other").strip() or "Other"
        date = str(student_view.get("window_end") or test.get("test_date") or "")[:10]
        description = f"Closed mentor test · {test_id}" if test_id else "Closed mentor test"
        for chapter_index, chapter in enumerate(chapters):
            for kind, label, url, text_content in resources:
                # Keep the Drive ID on virtual rows so protected PDF reads can
                # verify the attachment against this student's visible materials.
                drive_match = re.search(r"(?:/d/|[?&]id=)([A-Za-z0-9_-]{5,200})", url or "")
                row = {
                    "id": f"mentor-test:{test_id}:{chapter_index}:{kind}",
                    "testId": test_id,
                    "fileId": drive_match.group(1) if drive_match else "",
                    "title": f"{title} — {label}",
                    "description": description,
                    "date": date,
                    "subject": subject,
                    "category": "Mentor Tests",
                    "series": "Mentor Tests",
                    "chapter": chapter,
                    "url": url,
                    "fileUrl": url,
                    "fileName": f"{title} - {label}",
                    "source": "mentor-test",
                    "materialType": kind,
                }
                if text_content:
                    row["textContent"] = text_content
                result.append(row)
    return result


_SUBJECT_ORDER = ["Accounts", "Law", "DT", "GST", "Costing", "Audit", "FM", "SM"]


def _note_order_key(note: dict):
    subject = str(note.get("subject") or "").strip()
    index = _SUBJECT_ORDER.index(subject) if subject in _SUBJECT_ORDER else len(_SUBJECT_ORDER)
    # App me folder = category (= SERIES: "Super 75"/teacher), aur us folder ke
    # andar notes chapter number se sorted ("Ch 2" → "Ch 10" → "Ch 11"). App
    # list ko isi order me dikhata hai, isliye sort yahan hota hai.
    folder = str(note.get("category") or note.get("series") or "").strip()
    chapter = str(note.get("chapter") or "").strip()
    number_match = re.search(r"\d+", chapter)
    number = int(number_match.group()) if number_match else 999
    return (
        index,
        subject.lower(),
        folder.lower(),
        number,
        str(note.get("title") or "").lower(),
    )


async def _leaderboard_for_student(db, rows, student_id: str) -> list:
    """Student-safe leaderboard: the caller's own batch segment, ranked.

    Ranking is per Batch (owner decision), so a student sees how they stand among
    their own batch rather than against the whole cohort. Closed/unknown cohorts
    stay hidden at read time without deleting stored history.
    """
    allowed = {(2027, 1): "Jan 2027", (2027, 5): "May 2027"}
    attempts = {}
    batches = {}
    async for account in db[STUDENT_ACCOUNTS].find({}, {"studentId": 1, "attempt": 1, "batch": 1}):
        sid = normalize_student_id(account.get("studentId") or "")
        if not sid:
            continue
        attempts[sid] = _attempt_ym(account.get("attempt") or "", "")
        batches[sid] = str(account.get("batch") or "").strip()

    wanted = normalize_student_id(student_id or "")
    wanted_attempt = attempts.get(wanted) if wanted else None
    if wanted and wanted_attempt not in allowed:
        return []

    result = []
    seen = set()
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        sid = normalize_student_id(row.get("studentId") or "")
        attempt = attempts.get(sid)
        if not sid or sid in seen or attempt not in allowed:
            continue
        if wanted and attempt != wanted_attempt:
            continue
        # Deliberately NOT filtered to the caller's batch. The app renders one
        # table with a rank column and no batch column, and older clients send no
        # studentId at all, so a batch-restricted list would give different
        # students different numbers for the same rank (a web caller sees a
        # cohort-wide #78 while the tile says #11). One meaning, every client.
        # Per-batch ranking lives on the mentor dashboard, which can see batches.
        seen.add(sid)
        item = dict(row)
        item["studentId"] = sid
        item["attempt"] = allowed[attempt]
        item["rankInBatch"] = int(row.get("rankInBatch") or row.get("rank") or 0)
        item["rankOverall"] = int(row.get("rankOverall") or row.get("rank") or 0)
        # `rank` is the cohort-wide position for every caller, so the value a
        # student sees is identical whether they identify themselves or not, and a
        # flat table can never show the same number twice.
        item["rank"] = item["rankOverall"]
        # Never ship contact details to a student client.
        for secret in ("email", "phone", "proof", "proofUrl"):
            item.pop(secret, None)
        result.append(item)
    result.sort(key=lambda r: (int(r.get("rankOverall") or 0), str(r.get("studentId"))))
    return result


@router.get("/status")
async def dashboard_status():
    db = get_db()
    shared = await db[DASHBOARD_SHARED].find_one({"_id": "shared"})
    students = await db[DASHBOARD_STUDENTS].count_documents({})
    return {
        "ok": True,
        "shared": bool(shared),
        "students": students,
        "announcements": len((shared or {}).get("announcements") or []),
        "notes": len((shared or {}).get("notes") or []),
        "leaderboard": len((shared or {}).get("leaderboard") or []),
        "updatedAt": (shared or {}).get("updatedAt"),
    }


def _dashboard_timestamp_day(value: Any) -> Optional[date]:
    """Convert a timestamp to its India calendar day; fall back to date parsing."""
    if isinstance(value, datetime):
        stamp = value
    else:
        text = str(value or "").strip()
        try:
            stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return _parse_tracker_day(value)
    if stamp.tzinfo:
        return stamp.astimezone(IST).date()
    return stamp.date()


def _dashboard_day_label(day: date, today: date) -> str:
    if day == today:
        return "Today"
    if day == today - timedelta(days=1):
        return "Yesterday"
    return day.strftime("%d %b").lstrip("0")


def _dashboard_period_counts(
    account: dict,
    student_id: str,
    start: date,
    end: date,
    submitted_by_student: dict,
    tracker_cfg: dict,
    attendance_index: dict,
) -> tuple[int, int, bool]:
    """Return submitted days, countable expected days, and whether any were expected."""
    effective_start, _source = _effective_tracker_start(account, tracker_cfg)
    # Do not count days before the tracker's configured history begins; those
    # rows cannot exist and must not turn older chart weeks into false misses.
    expected_start = max(start, TRACKER_HISTORY_FLOOR)
    if effective_start:
        expected_start = max(expected_start, effective_start)
    if expected_start > end:
        return 0, 0, False
    submitted_dates = submitted_by_student.get(student_id, set())
    submitted_count = 0
    countable_count = 0
    cursor = expected_start
    while cursor <= end:
        is_submitted = cursor in submitted_dates
        if is_submitted:
            submitted_count += 1
        kind = str((attendance_index.get((student_id, cursor), {}) or {}).get("kind") or "")
        # A submitted log always wins over an absent/leave marker, matching the
        # tracker day view and missed-attendance report.
        if is_submitted or kind not in {"leave", "absent"}:
            countable_count += 1
        cursor += timedelta(days=1)
    return submitted_count, countable_count, True


async def _dashboard_app_activity(db, today: date) -> tuple[dict, list]:
    """Read app activity sources used for the Today's Active KPI and feed."""
    window_start = today - timedelta(days=6)
    start_ms = int(datetime(
        window_start.year, window_start.month, window_start.day, tzinfo=IST
    ).astimezone(timezone.utc).timestamp() * 1000)
    end_ms = int(datetime(
        today.year, today.month, today.day, tzinfo=IST
    ).astimezone(timezone.utc).timestamp() * 1000) + 24 * 60 * 60 * 1000

    activity_days: dict[str, set[date]] = {}
    events = []
    try:
        async for row in db[STUDENT_MCQ_ATTEMPTS].find(
            {"completedAt": {"$gte": start_ms, "$lt": end_ms}},
            {"studentId": 1, "completedAt": 1, "kind": 1},
        ):
            sid = normalize_student_id(row.get("studentId") or "")
            day = _ist_day_from_ms(row.get("completedAt"))
            if not sid or not day or day < window_start or day > today:
                continue
            activity_days.setdefault(sid, set()).add(day)
            events.append({
                "id": f"mcq-{sid}-{row.get('completedAt')}",
                "studentId": sid,
                "date": day,
                "type": "submission",
                "action": "completed an MCQ attempt",
                "sortAt": int(row.get("completedAt") or 0),
            })
    except Exception as exc:  # app activity enriches the tracker; it cannot break it
        logger.warning("dashboard MCQ activity read failed: %s", exc)

    try:
        async for row in db[ANALYTICS_TEST_HISTORY].find(
            {"kind": "paper-test", "at_ms": {"$gte": start_ms, "$lt": end_ms}},
            {"studentId": 1, "at_ms": 1, "at": 1},
        ):
            sid = normalize_student_id(row.get("studentId") or "")
            day = _ist_day_from_ms(row.get("at_ms")) or _dashboard_timestamp_day(row.get("at"))
            if not sid or not day or day < window_start or day > today:
                continue
            activity_days.setdefault(sid, set()).add(day)
            events.append({
                "id": f"paper-test-{sid}-{row.get('at_ms') or row.get('at')}",
                "studentId": sid,
                "date": day,
                "type": "submission",
                "action": "submitted a paper test",
                "sortAt": int(row.get("at_ms") or 0),
            })
    except Exception as exc:  # optional test history cannot break the dashboard
        logger.warning("dashboard paper-test activity read failed: %s", exc)

    try:
        async for row in db["login_failures"].find({}, {"_id": 1, "lastOkAt": 1}):
            sid = normalize_student_id(row.get("_id") or row.get("studentId") or "")
            day = _dashboard_timestamp_day(row.get("lastOkAt"))
            if not sid or not day or day < window_start or day > today:
                continue
            activity_days.setdefault(sid, set()).add(day)
            events.append({
                "id": f"login-{sid}-{row.get('lastOkAt')}",
                "studentId": sid,
                "date": day,
                "type": "event",
                "action": "signed in to the student app",
                "sortAt": str(row.get("lastOkAt") or ""),
            })
    except Exception as exc:  # login telemetry is best-effort
        logger.warning("dashboard login activity read failed: %s", exc)
    return activity_days, events


def _dashboard_kpis_from_tracker(
    accounts: list[dict],
    tracker_rows: list[dict],
    today: date,
    tracker_cfg: Optional[dict] = None,
    attendance_index: Optional[dict] = None,
    app_activity_days: Optional[dict] = None,
    app_activity_events: Optional[list] = None,
    solved_sheet_events: Optional[list] = None,
) -> dict:
    """Build dashboard cards and charts from tracker submissions and app activity.

    ``dashboard_students.stats`` is not the source of truth for attendance or
    submission rates: ``_recompute_stats`` does not persist those fields. Here we
    count actual submitted days, respect the tracker start configuration and
    excused leave/absent dates, and merge Mongo/Form hours without double-counting
    the same source's duplicate rows or the same day mirrored into both sources.
    """
    roster = []
    account_by_id = {}
    for account in accounts:
        sid = normalize_student_id(account.get("studentId") or "")
        if not sid or _is_removed(account):
            continue
        roster.append((sid, account))
        account_by_id[sid] = account

    roster_ids = set(account_by_id)
    tracker_cfg = tracker_cfg or {"batchStarts": dict(DEFAULT_BATCH_STARTS), "overrides": {}}
    attendance_index = attendance_index or {}
    app_activity_days = app_activity_days or {}
    app_activity_events = app_activity_events or []

    # student -> date -> source -> hours. For a given source/day, sum multiple
    # entries, then choose the larger Mongo/Form total as the tracker itself does.
    by_student_day: dict[str, dict[date, dict[str, float]]] = {}
    submitted_by_student: dict[str, set[date]] = {}
    for row in tracker_rows:
        sid = normalize_student_id(row.get("studentId") or "")
        day = _parse_tracker_day(row.get("date"))
        if not sid or sid not in roster_ids or not day or day > today:
            continue
        try:
            hours = max(0.0, float(row.get("hours") or 0))
        except (TypeError, ValueError):
            hours = 0.0
        source = str(row.get("source") or "form")
        submitted_by_student.setdefault(sid, set()).add(day)
        sources = by_student_day.setdefault(sid, {}).setdefault(day, {})
        sources[source] = sources.get(source, 0.0) + hours

    recent_start = today - timedelta(days=29)
    rolling_week_start = today - timedelta(days=6)
    today_activity_ids = {
        sid for sid, dates in app_activity_days.items() if today in (dates or set())
    }
    today_activity_ids.update(
        sid for sid, dates in submitted_by_student.items() if today in dates
    )

    total = len(roster)
    active = sum(1 for sid, _account in roster if sid in today_activity_ids)
    pending = 0
    at_risk = 0
    hours_sum = 0.0
    attendance_sum = weekly_submission_sum = 0.0
    attendance_count = weekly_count = 0
    bands = {"Excellent": 0, "Good": 0, "Average": 0, "At Risk": 0}
    follow_ups = []
    batch_stats = {}

    # Pre-aggregate the same daily study totals used by the live tracker day view.
    daily_hours: dict[date, float] = {}
    weekly_hours_by_student: dict[str, float] = {}
    for sid, days in by_student_day.items():
        for day, source_hours in days.items():
            day_hours = max(source_hours.values()) if source_hours else 0.0
            if rolling_week_start <= day <= today:
                weekly_hours_by_student[sid] = weekly_hours_by_student.get(sid, 0.0) + day_hours
                daily_hours[day] = daily_hours.get(day, 0.0) + day_hours

    for sid, account in roster:
        submitted_dates = submitted_by_student.get(sid, set())
        access_off = account.get("accessEnabled") is False
        if access_off:
            # Students whose app access is OFF are not expected to submit. Keep
            # them in the roster/At Risk count, but out of tracker rates and pending.
            today_submitted, today_countable, today_expected = 0, 0, False
            recent_submitted, recent_countable, recent_expected = 0, 0, False
            weekly_submitted, weekly_countable, weekly_expected = 0, 0, False
        else:
            today_submitted, today_countable, today_expected = _dashboard_period_counts(
                account, sid, today, today, submitted_by_student, tracker_cfg, attendance_index
            )
            recent_submitted, recent_countable, recent_expected = _dashboard_period_counts(
                account, sid, recent_start, today, submitted_by_student, tracker_cfg, attendance_index
            )
            weekly_submitted, weekly_countable, weekly_expected = _dashboard_period_counts(
                account, sid, rolling_week_start, today, submitted_by_student, tracker_cfg, attendance_index
            )
        if today_expected and today_countable and not today_submitted:
            pending += 1

        attendance = (recent_submitted / recent_countable * 100) if recent_countable else None
        weekly_submission = (weekly_submitted / weekly_countable * 100) if weekly_countable else None

        weekly_hours = weekly_hours_by_student.get(sid, 0.0)
        hours_sum += weekly_hours
        if attendance is not None:
            attendance_sum += attendance
            attendance_count += 1
        if weekly_submission is not None:
            weekly_submission_sum += weekly_submission
            weekly_count += 1

        is_at_risk = access_off or (attendance is not None and attendance < 70) or (
            weekly_submission is not None and weekly_submission < 60
        )
        if is_at_risk:
            at_risk += 1

        if access_off or (attendance is not None and attendance < 70) or (
            weekly_submission is not None and weekly_submission < 60
        ):
            if recent_expected or access_off:
                bands["At Risk"] += 1
        elif attendance is not None and weekly_submission is not None:
            if attendance >= 90 and weekly_submission >= 80:
                bands["Excellent"] += 1
            elif attendance >= 80 and weekly_submission >= 70:
                bands["Good"] += 1
            else:
                bands["Average"] += 1

        batch_name = str(account.get("batch") or "(Unassigned)").strip() or "(Unassigned)"
        bucket = batch_stats.setdefault(batch_name, {"students": 0, "attendanceSum": 0.0, "attendanceCount": 0})
        bucket["students"] += 1
        if attendance is not None:
            bucket["attendanceSum"] += attendance
            bucket["attendanceCount"] += 1

        if today_expected and today_countable and not today_submitted:
            follow_ups.append({
                "studentId": sid,
                "student": str(account.get("studentName") or sid).strip() or sid,
                "batch": batch_name,
                "reason": "No tracker submitted today",
                "attendance": round(attendance) if attendance is not None else None,
                "priority": "high" if is_at_risk else "medium",
            })

    colors = {
        "Excellent": "#10B981",
        "Good": "#2563EB",
        "Average": "#F59E0B",
        "At Risk": "#EF4444",
    }
    eligible_performance = sum(bands.values())
    performance_mix = [
        {"name": name, "value": bands[name], "color": colors[name]}
        for name in ["Excellent", "Good", "Average", "At Risk"]
        if bands[name] > 0 or eligible_performance == 0
    ]

    weekly_study = [
        {
            "day": (today - timedelta(days=offset)).strftime("%a"),
            "hours": round(daily_hours.get(today - timedelta(days=offset), 0.0) / total, 1) if total else 0,
            "target": 7,
        }
        for offset in range(6, -1, -1)
    ]

    attendance_trend = []
    current_week_start = week_start_of(today)
    for weeks_back in range(7, -1, -1):
        period_start = current_week_start - timedelta(days=7 * weeks_back)
        period_end = min(period_start + timedelta(days=6), today)
        submitted_total = expected_total = 0
        for sid, account in roster:
            submitted_days, countable_days, _expected = _dashboard_period_counts(
                account, sid, period_start, period_end, submitted_by_student, tracker_cfg, attendance_index
            )
            submitted_total += submitted_days
            expected_total += countable_days
        if expected_total:
            attendance_trend.append({
                "week": period_start.strftime("%d %b").lstrip("0"),
                "attendance": round(submitted_total / expected_total * 100),
            })

    batch_overview = [
        {
            "name": name,
            "students": stats["students"],
            "attendance": round(stats["attendanceSum"] / stats["attendanceCount"]) if stats["attendanceCount"] else 0,
        }
        for name, stats in sorted(batch_stats.items(), key=lambda item: (-item[1]["students"], item[0].lower()))
    ]

    recent_activity = []
    for sid, days in submitted_by_student.items():
        for day in days:
            if day < today - timedelta(days=6):
                continue
            account = account_by_id[sid]
            recent_activity.append({
                "id": f"tracker-{sid}-{day.isoformat()}",
                "studentId": sid,
                "date": day,
                "type": "submission",
                "action": "submitted the daily tracker",
                "sortAt": 0,
            })
    recent_activity.extend(
        event for event in app_activity_events
        if normalize_student_id(event.get("studentId") or "") in roster_ids
        and isinstance(event.get("date"), date)
        and today - timedelta(days=7) <= event["date"] <= today
    )
    # Solved Sheets submissions are app activity too — without this the home
    # feed only ever shows tracker logs and the mentor never sees "X solved
    # N questions" updates land.
    recent_activity.extend(
        event for event in (solved_sheet_events or [])
        if normalize_student_id(event.get("studentId") or "") in roster_ids
        and isinstance(event.get("date"), date)
        and today - timedelta(days=6) <= event["date"] <= today
    )
    for event in recent_activity:
        sid = normalize_student_id(event.get("studentId") or "")
        event["student"] = str((account_by_id.get(sid) or {}).get("studentName") or sid)
        event["time"] = _dashboard_day_label(event["date"], today)
    recent_activity.sort(key=lambda event: (event["date"], str(event.get("sortAt") or "")), reverse=True)

    follow_ups.sort(key=lambda item: (item["priority"] != "high", item["attendance"] if item["attendance"] is not None else 101, item["student"].lower()))
    return {
        "total": total,
        "active": active,
        "atRisk": at_risk,
        "pending": pending,
        "avgHours": round(hours_sum / total, 1) if total else 0,
        "avgAttendance": round(attendance_sum / attendance_count) if attendance_count else 0,
        "weeklySub": round(weekly_submission_sum / weekly_count) if weekly_count else 0,
        "performanceMix": performance_mix,
        "weeklyStudy": weekly_study,
        "attendanceTrend": attendance_trend,
        "batchOverview": batch_overview,
        "recentActivity": recent_activity[:10],
        "followUps": follow_ups[:6],
        "today": today.isoformat(),
    }


async def _dashboard_kpi_payload(db) -> dict:
    today = datetime.now(IST).date()
    accounts = await db[STUDENT_ACCOUNTS].find(
        {},
        {"_id": 0, "studentId": 1, "studentName": 1, "batch": 1, "joinedOn": 1,
         "master": 1, "status": 1, "removedAt": 1, "accessEnabled": 1},
    ).to_list(length=5000)
    mongo_rows = await _fetch_mongo_tracker_submissions(db)
    try:
        form_rows = await asyncio.to_thread(_fetch_tracker_submissions_sync)
    except Exception as exc:
        # Do not turn an unavailable legacy tracker source into believable zeros.
        logger.warning("dashboard tracker source unavailable: %s", exc)
        payload = _dashboard_kpis_from_tracker(accounts, mongo_rows, today)
        for field in (
            "active", "atRisk", "pending", "avgHours", "avgAttendance", "weeklySub",
            "performanceMix", "weeklyStudy", "attendanceTrend", "batchOverview",
            "recentActivity", "followUps",
        ):
            payload[field] = None
        payload["trackerDataAvailable"] = False
        payload["trackerSource"] = f"Mongo study logs only — {TRACKER_FORM_SHEET} read unavailable"
        payload["trackerRows"] = {"mongo": len(mongo_rows), "form": None}
        payload["source"] = "partial"
        return payload

    tracker_cfg = await _tracker_start_config(db, create_if_missing=False)
    attendance_start = today - timedelta(days=55)
    attendance = await attendance_lib.attendance_index(db, attendance_start, today)
    app_activity_days, app_activity_events = await _dashboard_app_activity(db, today)
    solved_sheet_events: list[dict] = []
    week_start_iso = (today - timedelta(days=6)).isoformat()
    async for doc in db[STUDENT_SOLVED_SHEETS].find(
        {"date": {"$gte": week_start_iso, "$lte": today.isoformat()}},
        {"_id": 0, "studentId": 1, "date": 1, "subjects": 1},
    ):
        event_sid = normalize_student_id(doc.get("studentId") or "")
        event_day = _parse_tracker_day(doc.get("date") or "")
        if not event_sid or not event_day:
            continue
        subjects = doc.get("subjects") or {}
        parts = [
            f"{subj}: {int(detail.get('count') or 0)}"
            for subj in SOLVED_QUESTION_SUBJECTS
            for detail in [subjects.get(subj) or {}]
            if int(detail.get("count") or 0) > 0
        ]
        solved_sheet_events.append({
            "id": f"solved-{event_sid}-{event_day.isoformat()}",
            "studentId": event_sid,
            "date": event_day,
            "type": "submission",
            "action": (
                "submitted solved questions (" + ", ".join(parts) + ")"
                if parts else "submitted solved questions"
            ),
            "sortAt": 0,
        })
    payload = _dashboard_kpis_from_tracker(
        accounts,
        [*mongo_rows, *form_rows],
        today,
        tracker_cfg=tracker_cfg,
        attendance_index=attendance,
        app_activity_days=app_activity_days,
        app_activity_events=app_activity_events,
        solved_sheet_events=solved_sheet_events,
    )
    payload["trackerDataAvailable"] = True
    payload["trackerSource"] = f"Mongo study logs + {TRACKER_FORM_SHEET}"
    payload["trackerRows"] = {"mongo": len(mongo_rows), "form": len(form_rows)}
    payload["source"] = "mongo+tracker-sheet"
    payload["generatedAt"] = _now()
    return payload


@router.get("/dashboard/kpis")
async def dashboard_kpis(_mentor=Depends(require_mentor)):
    """Live dashboard cards/charts from Mongo activity and tracker submissions."""
    return await _dashboard_kpi_payload(get_db())


@router.get("/dashboard/performance-mix")
async def dashboard_performance_mix(_mentor=Depends(require_mentor)):
    """Performance mix from the same live tracker sources as the dashboard cards."""
    payload = await _dashboard_kpi_payload(get_db())
    if not payload["trackerDataAvailable"]:
        raise HTTPException(status_code=503, detail="Tracker data is unavailable; performance mix is not shown.")
    return payload["performanceMix"]


@router.get("/students/access-off")
async def students_access_off(
    from_value: Optional[str] = Query(default=None, alias="from"),
    to_value: Optional[str] = Query(default=None, alias="to"),
    _mentor=Depends(require_mentor),
):
    """List all students whose app access is OFF (mentor blocked them).

    Returns id, name, batch, group, accessReason and accessUpdatedAt so the
    mentor can review and turn access back ON for any of them, enriched with
    historical lockout counts and intervals from `student_access_events`.
    ``from``/``to`` bound the submission strip + not-submitted counts (last
    20 days by default), counted only from each student's tracker start.
    """
    range_start, range_end = _parse_day_range(from_value, to_value)
    db = get_db()
    accounts = await db[STUDENT_ACCOUNTS].find(
        {"accessEnabled": False},
        {
            "_id": 0,
            "studentId": 1,
            "studentName": 1,
            "batch": 1,
            "group": 1,
            "accessEnabled": 1,
            "accessReason": 1,
            "accessUpdatedAt": 1,
            "accessUpdatedBy": 1,
            "joinedOn": 1,
            "trackerStartDate": 1,
        },
    ).to_list(length=5000)

    sids = [
        str(acc.get("studentId") or "").strip().upper()
        for acc in accounts
        if str(acc.get("studentId") or "").strip()
    ]
    events_by_sid: dict[str, list] = {}
    if sids:
        from db import STUDENT_ACCESS_EVENTS

        ev_rows = await db[STUDENT_ACCESS_EVENTS].find(
            {"studentId": {"$in": sids}},
            {"_id": 0, "studentId": 1, "enabled": 1, "at": 1, "reason": 1, "by": 1},
        ).to_list(length=20000)
        for ev in ev_rows:
            esid = str(ev.get("studentId") or "").strip().upper()
            if esid:
                events_by_sid.setdefault(esid, []).append(ev)

    stats_by_id: dict[str, dict] = {}
    async for doc in db[DASHBOARD_STUDENTS].find({}, {"_id": 0, "studentId": 1, "stats": 1}):
        stats_by_id[str(doc.get("studentId") or "").upper()] = doc.get("stats") or {}

    tracker_cfg = await _tracker_start_config(db, create_if_missing=False)
    now_dt = datetime.now(timezone.utc)
    today_ist = now_dt.astimezone(IST).date()
    # Leave/absent marks for the strip window — rendered as L/A dots and
    # excused from the not-submitted count.
    att_kind_by_sid: dict[str, dict] = {}
    att_index = await attendance_lib.attendance_index(db, range_start, range_end)
    for (a_sid, a_day), a_val in att_index.items():
        a_key = str(a_sid or "").strip().upper()
        a_kind = str((a_val or {}).get("kind") or "")
        if a_key and a_day and a_kind:
            att_kind_by_sid.setdefault(a_key, {})[a_day] = a_kind
    submitted_dates_by_sid: dict[str, set[date]] = {}
    async for doc in db[DASHBOARD_STUDENTS].find({}, {"_id": 0, "studentId": 1, "studyLog": 1}):
        sid = str(doc.get("studentId") or "").strip().upper()
        if not sid:
            continue
        for row in doc.get("studyLog") or []:
            if not isinstance(row, dict):
                continue
            d = access_report_lib._parse_tracker_day_str(row.get("date"))
            if d and d <= today_ist:
                submitted_dates_by_sid.setdefault(sid, set()).add(d)

    try:
        form_rows = await _fetch_tracker_form_rows()
        for row in form_rows or []:
            sid = str(row.get("studentId") or "").strip().upper()
            d = row.get("date")
            if isinstance(d, str):
                d = access_report_lib._parse_tracker_day_str(d)
            if sid and d and d <= today_ist:
                submitted_dates_by_sid.setdefault(sid, set()).add(d)
    except Exception:
        pass

    items = []
    for acc in accounts:
        sid = str(acc.get("studentId") or "").strip().upper()
        if not sid:
            continue
        stats = stats_by_id.get(sid, {})
        intervals = access_report_lib.build_student_intervals(
            events_by_sid.get(sid, []), acc, now_utc=now_dt
        )
        sub_dates = submitted_dates_by_sid.get(sid, set())
        last_d = max(sub_dates) if sub_dates else None
        eff_start, _start_source = _effective_tracker_start(acc, tracker_cfg)
        enriched = access_report_lib._student_record_from_intervals(
            sid,
            acc,
            intervals,
            stats,
            last_tracker_date=last_d,
            today_ist=today_ist,
            submitted_dates=sub_dates,
            tracker_start_date=eff_start,
            range_start=range_start,
            range_end=range_end,
            attendance_by_day=att_kind_by_sid.get(sid, {}),
        )
        items.append({
            "id": sid,
            "studentId": sid,
            "name": acc.get("studentName") or sid,
            "batch": acc.get("batch") or "",
            "group": acc.get("group") or "",
            "canonicalBatch": enriched["batch"],
            "canonicalGroup": enriched["group"],
            "accessReason": acc.get("accessReason") or "",
            "accessUpdatedAt": acc.get("accessUpdatedAt") or "",
            "accessUpdatedBy": acc.get("accessUpdatedBy") or "",
            "attendance": float((stats or {}).get("attendance") or 0),
            "studyHours": float((stats or {}).get("averageHours") or 0),
            "timesBlocked": enriched["timesBlocked"],
            "previousBlocksCount": enriched["previousBlocksCount"],
            "wasBlockedBefore": enriched["wasBlockedBefore"],
            "currentBlockLabel": enriched["currentBlockLabel"],
            "totalDaysBlocked": enriched["totalDaysBlocked"],
            "totalDurationLabel": enriched["totalDurationLabel"],
            "blockedSinceIst": enriched["blockedSinceIst"],
            "lastTrackerDate": enriched["lastTrackerDate"],
            "lastTrackerLabel": enriched["lastTrackerLabel"],
            "daysSinceLastTracker": enriched["daysSinceLastTracker"],
            "daysSinceLastTrackerLabel": enriched["daysSinceLastTrackerLabel"],
            "recentTrackerDays": enriched["recentTrackerDays"],
            "rangeFrom": enriched["rangeFrom"],
            "rangeTo": enriched["rangeTo"],
            "expectedDays": enriched["expectedDays"],
            "submittedDays": enriched["submittedDays"],
            "leaveDays": enriched["leaveDays"],
            "absentDays": enriched["absentDays"],
            "notSubmittedDays": enriched["notSubmittedDays"],
            "intervals": enriched["intervals"],
        })

    items.sort(key=lambda r: (r["accessUpdatedAt"] or ""), reverse=True)
    return {"students": items, "count": len(items), "source": "mongo"}


@router.get("/students/access-snapshots")
async def students_access_snapshots(
    from_value: Optional[str] = Query(default=None, alias="from"),
    to_value: Optional[str] = Query(default=None, alias="to"),
    _mentor=Depends(require_mentor),
):
    """Stored 'who was OFF at this time' notes — one row per day.

    Rows are upserted automatically on every access toggle and can also be
    captured manually. ``from``/``to`` default to the last 20 days.
    """
    range_start, range_end = _parse_day_range(from_value, to_value)
    db = get_db()
    rows = await db[ACCESS_SNAPSHOTS].find(
        {"date": {"$gte": range_start.isoformat(), "$lte": range_end.isoformat()}},
        {"_id": 0},
    ).sort("date", -1).to_list(length=200)
    return {
        "snapshots": rows,
        "count": len(rows),
        "from": range_start.isoformat(),
        "to": range_end.isoformat(),
    }


@router.post("/students/access-snapshots")
async def capture_access_snapshot_now(_mentor=Depends(require_mentor)):
    """Manually save today's 'who is OFF right now' note."""
    db = get_db()
    doc = await _capture_access_snapshot(db)
    return {"ok": True, "snapshot": doc}


@router.get("/students/access-history")
async def students_access_history(
    sync_sheet: bool = Query(default=False, alias="syncSheet"),
    from_value: Optional[str] = Query(default=None, alias="from"),
    to_value: Optional[str] = Query(default=None, alias="to"),
    _mentor=Depends(require_mentor),
):
    """Full Batch-wise & Group-wise access lockout history (currently OFF + previously OFF).

    ``from``/``to`` (YYYY-MM-DD) bound the submission strip and the
    not-submitted day counts; defaults to the last 20 days ending today.
    """
    range_start, range_end = _parse_day_range(from_value, to_value)
    db = get_db()
    report = await access_report_lib.build_access_history_report(
        db, range_start=range_start, range_end=range_end
    )
    if sync_sheet:
        report["sheetSynced"] = await access_report_lib.sync_access_history_to_tracker_sheet(
            db, report
        )
    return JSONResponse(report, headers={"Cache-Control": "no-store"})


@router.get("/students/access-history.pdf")
async def students_access_history_pdf(
    scope: str = Query(default="all"),
    batch: str = Query(default=""),
    group: str = Query(default=""),
    _mentor=Depends(require_mentor),
):
    """Download a multi-page Batch-wise & Group-wise Student Access Block & History PDF."""
    db = get_db()
    report = await access_report_lib.build_access_history_report(db)
    pdf_bytes = access_report_lib.render_access_history_pdf(
        report,
        scope=scope,
        batch_filter=batch,
        group_filter=group,
    )
    stamp = datetime.now(IST).strftime("%Y-%m-%d")
    filename = f"UPM_Student_Access_History_Batch_Group_{stamp}.pdf"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/import")
async def import_dashboard(body: DashboardImportBody, request: Request):
    if not _import_allowed(request):
        try:
            await require_mentor(request)
        except HTTPException:
            raise HTTPException(status_code=401, detail="Import not allowed")

    db = get_db()
    shared_set = {"updatedAt": _now()}
    if body.announcements is not None:
        shared_set["announcements"] = await _visible_announcements(db, body.announcements)
    if body.notes is not None:
        # MERGE, not replace (14 Oct 2026). The Sheet "Notes" tab is only a
        # best-effort mirror of what mentors publish (the web Notes Inbox writes
        # straight to Mongo, and that sheet copy can silently fail). This import
        # runs every 10 minutes from the Apps Script sync; a replace here wiped
        # every Mongo-published note that had not reached the sheet, which is
        # exactly how students ended up with an empty/partial list. Publish wins
        # on (fileId, audience, group); Mongo-only notes are kept.
        incoming = await _visible_materials(db, body.notes)
        shared_doc = await db[DASHBOARD_SHARED].find_one({"_id": "shared"}) or {}
        existing = [
            n for n in (shared_doc.get("notes") or []) if isinstance(n, dict)
        ]
        # Mongo is authoritative for a published row whose batch list has been
        # edited in the mentor dashboard. The Sheet mirror can still contain an
        # older one-row-per-batch copy (or only the first row may have updated),
        # so do not re-import those stale rows over the canonical Drive-file row.
        canonical_file_ids = {
            str(note.get("fileId") or "").strip()
            for note in existing
            if (note.get("batchAudienceEdited") or (
                isinstance(note.get("batches"), list) and note.get("batches")
            ))
            and str(note.get("fileId") or "").strip()
        }
        if canonical_file_ids:
            incoming = [
                note for note in incoming
                if str((note or {}).get("fileId") or "").strip() not in canonical_file_ids
            ]
        seen = set()
        merged: list = []
        for note in incoming + existing:
            key = _note_merge_key(note)
            if key in seen:
                continue
            seen.add(key)
            merged.append(note)
        shared_set["notes"] = merged[:400]
    if len(shared_set) > 1:
        await db[DASHBOARD_SHARED].update_one(
            {"_id": "shared"},
            {"$set": shared_set},
            upsert=True,
        )

    upserted = 0
    for item in body.students:
        sid = normalize_student_id(item.studentId)
        if not sid:
            continue
        existing = await db[DASHBOARD_STUDENTS].find_one({"studentId": sid}) or {}
        incoming_logs = item.studyLog if isinstance(item.studyLog, list) else []
        existing_logs = existing.get("studyLog") if isinstance(existing.get("studyLog"), list) else []
        merged_logs = _merge_logs(existing_logs, incoming_logs)
        prev_stats = dict(existing.get("stats") or {})
        if item.stats and isinstance(item.stats, dict):
            for key, value in item.stats.items():
                if value not in (None, "", []):
                    prev_stats[key] = value
        stats = _recompute_stats(merged_logs, prev_stats)
        doc = {
            "studentId": sid,
            "updatedAt": _now(),
            "studyLog": merged_logs,
            "stats": stats,
            "reports": _weekly_reports_from_logs(merged_logs, stats),
        }
        name = (item.studentName or "").strip()
        if name:
            doc["studentName"] = name
        if item.mentorNotes is not None:
            doc["mentorNotes"] = item.mentorNotes
        if item.feedback is not None:
            doc["feedback"] = item.feedback
        if item.notes is not None:
            doc["notes"] = item.notes
        await db[DASHBOARD_STUDENTS].update_one(
            {"studentId": sid},
            {"$set": doc},
            upsert=True,
        )
        upserted += 1

    await _rebuild_leaderboard(db)
    return {"ok": True, "students": upserted}


@router.post("/get")
async def get_dashboard_section(body: DashboardGetBody, principal=Depends(dashboard_student)):
    action = str(body.action or "").strip()
    if action not in READ_ACTIONS:
        deny(403, "Student action denied.")
    payload = own_payload(principal, body.payload, body.studentId)
    student_id = principal["studentId"]
    db = get_db()

    # Access OFF (or removed) blocks every student-facing read — the same
    # behaviour as the mentor's original access tool.
    if student_id:
        account = await db[STUDENT_ACCOUNTS].find_one(
            {"studentId": student_id}, {"_id": 0, "accessEnabled": 1, "removedAt": 1, "status": 1}
        )
        if account and (
            account.get("accessEnabled") is False
            or account.get("removedAt")
            or str(account.get("status") or "").strip().lower() == "removed"
        ):
            deny(403, "Student access unavailable.")

    if action in SHARED_ACTIONS:
        # getLeaderboard carries the rank snapshot, so refresh it automatically
        # before serving. Announcements do not need a rebuild.
        if action == "getLeaderboard":
            shared = await _leaderboard_snapshot(db)
        else:
            shared = await db[DASHBOARD_SHARED].find_one({"_id": "shared"})
        # Workspace/private announcements use the authenticated student reader;
        # never expose them through this legacy ID-only read path.
        if not shared or SHARED_ACTIONS[action] not in shared:
            return {"found": False}
        rows = shared.get(SHARED_ACTIONS[action]) or []
        if action == "getLeaderboard":
            rows = await _leaderboard_for_student(db, rows, student_id)
        elif action == "getAnnouncements":
            rows = await _visible_announcements(db, rows)
            account = await db[STUDENT_ACCOUNTS].find_one(
                {"studentId": student_id}, {"_id": 0, "batch": 1, "group": 1}
            )
            rows = _announcements_for_student(rows, account)
        return {"found": True, "result": rows}

    if action == "notes.listForStudent":
        student_doc = await db[DASHBOARD_STUDENTS].find_one({"studentId": student_id}) if student_id else None
        account = await db[STUDENT_ACCOUNTS].find_one({"studentId": student_id}) if student_id else None
        if student_doc and isinstance(student_doc.get("notes"), list):
            source_notes = student_doc.get("notes") or []
            has_note_source = True
        else:
            shared = await db[DASHBOARD_SHARED].find_one({"_id": "shared"})
            has_note_source = bool(shared and "notes" in shared)
            source_notes = (shared or {}).get("notes") or []

        visible_notes = _notes_for_student(await _visible_materials(db, source_notes), account)
        test_materials = await _closed_test_materials_for_student(db, student_id, account)
        result = sorted(visible_notes + test_materials, key=_note_order_key)
        if has_note_source or test_materials:
            return {"found": True, "result": result}
        return {"found": False}

    if action == "attendance.status":
        if not student_id:
            return {"found": False}
        try:
            return {"found": True, "result": await attendance_lib.student_status(db, student_id)}
        except HTTPException as exc:
            return {"found": False, "message": str(exc.detail)}

    if action == "getSolvedQuestions":
        if not student_id:
            return {"found": False}
        return {"found": True, "result": await _student_solved_sheets_summary(db, student_id)}

    field = PERSONAL_ACTIONS.get(action)
    if not field or not student_id:
        return {"found": False}
    if field == "stats":
        # Rank fields live on the student document; refresh the snapshot first so
        # the rank a student sees is never stale.
        await _leaderboard_snapshot(db)
    doc = await db[DASHBOARD_STUDENTS].find_one({"studentId": student_id})
    if not doc:
        if field == "stats":
            return {"found": True, "result": {}}
        return {"found": True, "result": []}
    logs = _merge_logs(doc.get("studyLog") if isinstance(doc.get("studyLog"), list) else [], [])
    stats = doc.get("stats") if isinstance(doc.get("stats"), dict) else {}
    if field == "studyLog":
        raw = doc.get("studyLog") if isinstance(doc.get("studyLog"), list) else []
        if len(logs) != len(raw):
            stats = _recompute_stats(logs, stats)
            reports = _weekly_reports_from_logs(logs, stats)
            await db[DASHBOARD_STUDENTS].update_one(
                {"studentId": student_id},
                {"$set": {"studyLog": logs, "stats": stats, "reports": reports, "updatedAt": _now()}},
            )
            await _rebuild_leaderboard(db)
        return {"found": True, "result": logs}
    if field == "stats":
        if logs:
            stats = _recompute_stats(logs, stats)
        return {"found": True, "result": stats or {}}
    if field == "reports":
        generated = _weekly_reports_from_logs(logs, stats)
        return {"found": True, "result": generated or doc.get("reports") or []}
    if field not in doc:
        return {"found": False}
    return {"found": True, "result": doc.get(field) or []}


async def _student_doc(db, student_id: str) -> dict:
    doc = await db[DASHBOARD_STUDENTS].find_one({"studentId": student_id}) or {}
    doc.setdefault("studentId", student_id)
    doc.setdefault("stats", {})
    doc.setdefault("studyLog", [])
    doc.setdefault("reports", [])
    doc.setdefault("mentorNotes", [])
    doc.setdefault("feedback", [])
    return doc


async def apply_dashboard_write(action: str, payload: dict, result: Any = None) -> dict:
    payload = payload or {}
    db = get_db()
    now = _now()

    # Student self-reported leave / absent (owner spec 14-Oct-2026). Both are
    # shown in the mentor tracker and are excluded from the attendance %, but
    # the mentor can cancel them from the dashboard (mentor override wins).
    if action in {"attendance.markAbsent", "attendance.requestLeave", "attendance.cancelLeave"}:
        try:
            if action == "attendance.markAbsent":
                out = await attendance_lib.mark_absent(
                    db, payload.get("studentId"), payload.get("date"), payload.get("reason"), "student"
                )
            elif action == "attendance.requestLeave":
                out = await attendance_lib.request_leave(
                    db,
                    payload.get("studentId"),
                    payload.get("from") or payload.get("start"),
                    payload.get("to") or payload.get("end"),
                    payload.get("reason"),
                    "student",
                )
            else:
                out = await attendance_lib.cancel_leave(
                    db, payload.get("studentId"), payload.get("leaveId"), payload.get("date"), actor="student"
                )
        except HTTPException as exc:
            return {"ok": False, "success": False, "message": str(exc.detail)}
        return {"ok": True, "success": True, **out}

    if action == "addSolvedQuestions":
        sid = normalize_student_id(payload.get("studentId") or "")
        if not sid:
            return {"ok": False, "message": "Student ID missing."}
        entry_date = str(payload.get("date") or _today())[:10]
        parsed_day = _parse_tracker_day(entry_date)
        if not parsed_day:
            return {"ok": False, "message": "Valid date (YYYY-MM-DD) is required."}
        today_ist = datetime.now(IST).date()
        if parsed_day > today_ist:
            return {"ok": False, "message": "Solved sheet submission date cannot be in the future."}

        top_chapter_id = str(payload.get("chapterId") or "").strip()[:64]
        resolved_chapter: Optional[dict] = None
        if top_chapter_id:
            resolved_chapter = await db[SOLVED_QUESTION_CHAPTERS].find_one(
                {"chapterId": top_chapter_id}, {"_id": 0}
            )
            if not resolved_chapter:
                return {"ok": False, "message": "Selected chapter assignment was not found."}

        raw_sq = payload.get("solvedQuestions")
        if raw_sq is None and (payload.get("subject") or resolved_chapter):
            raw_sq = [{
                "subject": (resolved_chapter or {}).get("subject") or payload.get("subject"),
                "chapterId": top_chapter_id,
                "count": payload.get("count") if payload.get("count") is not None else payload.get("questions"),
                "sheetName": (
                    (resolved_chapter or {}).get("chapterName")
                    or payload.get("chapterName")
                    or payload.get("sheetName")
                    or payload.get("topic")
                    or ""
                ),
                "proofUrl": payload.get("proofUrl") or payload.get("sheetUrl") or "",
                "notes": payload.get("notes") or "",
            }]

        incoming_list: list[dict] = []
        if isinstance(raw_sq, list):
            for entry in raw_sq:
                if not isinstance(entry, dict):
                    continue
                entry_cid = str(entry.get("chapterId") or "").strip()[:64]
                chap_doc = resolved_chapter if (entry_cid and resolved_chapter and entry_cid == top_chapter_id) else None
                if entry_cid and not chap_doc:
                    chap_doc = await db[SOLVED_QUESTION_CHAPTERS].find_one(
                        {"chapterId": entry_cid}, {"_id": 0}
                    )
                subj = _canonical_solved_subject(
                    (chap_doc or {}).get("subject") or entry.get("subject")
                )
                if not subj:
                    continue
                raw_cnt = entry.get("count") if entry.get("count") is not None else entry.get("questions")
                try:
                    cnt = max(0, min(500, int(round(float(raw_cnt)))))
                except (TypeError, ValueError):
                    continue
                if cnt <= 0 and not str(entry.get("proofUrl") or entry.get("sheetUrl") or "").strip():
                    continue
                entry_proof = str(entry.get("proofUrl") or entry.get("sheetUrl") or "").strip()[:500]
                if chap_doc:
                    chap_has_ak = bool(chap_doc.get("answerKeyFileId") or str(chap_doc.get("answerKeyText") or "").strip())
                    if chap_has_ak and bool(chap_doc.get("requireProofForAnswer", True)) and not entry_proof:
                        prior_docs = (
                            await db[STUDENT_SOLVED_SHEETS]
                            .find({"studentId": sid}, {"_id": 0})
                            .limit(180)
                            .to_list(length=180)
                        )
                        prior_subs: list[dict] = []
                        for pd in prior_docs:
                            prior_subs.extend(_extract_doc_chapter_submissions(pd))
                        prior_match = _match_chapter_submission(chap_doc, prior_subs)
                        if prior_match and prior_match.get("proofUrl"):
                            entry_proof = str(prior_match["proofUrl"])[:500]
                        else:
                            return {
                                "ok": False,
                                "success": False,
                                "message": "Please upload your solved answer sheet (PDF or photo) to submit this chapter and unlock the answer key.",
                            }
                incoming_list.append({
                    "chapterId": entry_cid,
                    "subject": subj,
                    "chapterName": str(
                        (chap_doc or {}).get("chapterName")
                        or entry.get("chapterName")
                        or entry.get("sheetName")
                        or entry.get("topic")
                        or ""
                    ).strip()[:160],
                    "count": cnt,
                    "proofUrl": entry_proof,
                    "notes": str(entry.get("notes") or "").strip()[:300],
                    "submittedAt": now,
                })
        else:
            norm_dict = _normalize_solved_questions(raw_sq)
            for subj, detail in norm_dict.items():
                incoming_list.append({
                    "chapterId": str(detail.get("chapterId") or "").strip()[:64],
                    "subject": subj,
                    "chapterName": str(detail.get("sheetName") or "").strip()[:160],
                    "count": int(detail.get("count") or 0),
                    "proofUrl": str(detail.get("proofUrl") or "").strip()[:500],
                    "notes": str(detail.get("notes") or "").strip()[:300],
                    "submittedAt": now,
                })

        if not incoming_list:
            return {
                "ok": False,
                "message": "Select at least one valid chapter or subject (Accounts, Law, DT, GST, Costing, Audit, FM, SM) and enter solved question count.",
            }

        existing_doc = await db[STUDENT_SOLVED_SHEETS].find_one(
            {"studentId": sid, "date": parsed_day.isoformat()}
        ) or {}
        existing_chap_subs = _extract_doc_chapter_submissions(existing_doc)
        chap_map: dict[tuple[str, str], dict] = {}
        for prev_sub in existing_chap_subs:
            k = (prev_sub["subject"], prev_sub.get("chapterId") or "")
            chap_map[k] = dict(prev_sub)

        for inc in incoming_list:
            k = (inc["subject"], inc.get("chapterId") or "")
            prev_sub = chap_map.get(k) or {}
            merged_sub = dict(inc)
            if not merged_sub.get("proofUrl") and prev_sub.get("proofUrl"):
                merged_sub["proofUrl"] = prev_sub["proofUrl"]
            if not merged_sub.get("chapterName") and prev_sub.get("chapterName"):
                merged_sub["chapterName"] = prev_sub["chapterName"]
            if not merged_sub.get("notes") and prev_sub.get("notes"):
                merged_sub["notes"] = prev_sub["notes"]
            chap_map[k] = merged_sub

        final_chap_subs = [
            {
                "chapterId": v.get("chapterId") or "",
                "subject": v["subject"],
                "chapterName": v.get("chapterName") or "",
                "count": int(v.get("count") or 0),
                "proofUrl": v.get("proofUrl") or "",
                "notes": v.get("notes") or "",
                "submittedAt": v.get("submittedAt") or now,
            }
            for v in chap_map.values()
        ]

        rolled_subjects: dict[str, dict] = {}
        for csub in final_chap_subs:
            subj = csub["subject"]
            agg = rolled_subjects.setdefault(subj, {"count": 0})
            agg["count"] = min(500, int(agg.get("count") or 0) + int(csub.get("count") or 0))
            if csub.get("chapterName"):
                if agg.get("sheetName") and csub["chapterName"] not in agg["sheetName"]:
                    agg["sheetName"] = f"{agg['sheetName']}; {csub['chapterName']}"[:160]
                else:
                    agg["sheetName"] = csub["chapterName"]
            if csub.get("proofUrl"):
                agg["proofUrl"] = csub["proofUrl"]
            if csub.get("chapterId") and not agg.get("chapterId"):
                agg["chapterId"] = csub["chapterId"]

        ordered_subjects = {
            subj: rolled_subjects[subj]
            for subj in SOLVED_QUESTION_SUBJECTS
            if subj in rolled_subjects
        }
        day_total = sum(int(v.get("count") or 0) for v in ordered_subjects.values())
        await db[STUDENT_SOLVED_SHEETS].update_one(
            {"studentId": sid, "date": parsed_day.isoformat()},
            {
                "$set": {
                    "studentId": sid,
                    "date": parsed_day.isoformat(),
                    "subjects": ordered_subjects,
                    "chapterSubmissions": final_chap_subs,
                    "totalSolved": day_total,
                    "updatedAt": now,
                },
                "$setOnInsert": {"submittedAt": now},
            },
            upsert=True,
        )
        summary = await _student_solved_sheets_summary(db, sid)
        return {
            "ok": True,
            "result": {
                "success": True,
                "date": parsed_day.isoformat(),
                "solvedQuestions": ordered_subjects,
                "chapterSubmissions": final_chap_subs,
                "totalSolved": day_total,
                "summary": summary,
            },
        }

    if action == "deleteSolvedQuestions":
        sid = normalize_student_id(payload.get("studentId") or "")
        entry_date = str(payload.get("date") or "")[:10]
        parsed_day = _parse_tracker_day(entry_date)
        if not sid or not parsed_day:
            return {"ok": False, "message": "Valid date is required."}
        raw_subject = str(payload.get("subject") or "").strip()
        canon_subj = _canonical_solved_subject(raw_subject) if raw_subject else ""
        target_cid = str(payload.get("chapterId") or "").strip()
        existing_doc = await db[STUDENT_SOLVED_SHEETS].find_one(
            {"studentId": sid, "date": parsed_day.isoformat()}
        )
        removed = False
        if existing_doc:
            if target_cid or canon_subj:
                existing_chap_subs = _extract_doc_chapter_submissions(existing_doc)
                kept_subs = []
                for csub in existing_chap_subs:
                    if target_cid and csub.get("chapterId") == target_cid:
                        removed = True
                        continue
                    if not target_cid and canon_subj and csub.get("subject") == canon_subj:
                        removed = True
                        continue
                    kept_subs.append(csub)
                if kept_subs:
                    rolled_subjects: dict[str, dict] = {}
                    for csub in kept_subs:
                        subj = csub["subject"]
                        agg = rolled_subjects.setdefault(subj, {"count": 0})
                        agg["count"] = min(500, int(agg.get("count") or 0) + int(csub.get("count") or 0))
                        if csub.get("chapterName"):
                            agg["sheetName"] = csub["chapterName"]
                        if csub.get("proofUrl"):
                            agg["proofUrl"] = csub["proofUrl"]
                        if csub.get("chapterId") and not agg.get("chapterId"):
                            agg["chapterId"] = csub["chapterId"]
                    ordered_subjects = {
                        subj: rolled_subjects[subj]
                        for subj in SOLVED_QUESTION_SUBJECTS
                        if subj in rolled_subjects
                    }
                    day_total = sum(int(v.get("count") or 0) for v in ordered_subjects.values())
                    await db[STUDENT_SOLVED_SHEETS].update_one(
                        {"studentId": sid, "date": parsed_day.isoformat()},
                        {
                            "$set": {
                                "subjects": ordered_subjects,
                                "chapterSubmissions": kept_subs,
                                "totalSolved": day_total,
                                "updatedAt": now,
                            }
                        },
                    )
                else:
                    await db[STUDENT_SOLVED_SHEETS].delete_one(
                        {"studentId": sid, "date": parsed_day.isoformat()}
                    )
            else:
                await db[STUDENT_SOLVED_SHEETS].delete_one(
                    {"studentId": sid, "date": parsed_day.isoformat()}
                )
                removed = True
        summary = await _student_solved_sheets_summary(db, sid)
        return {
            "ok": True,
            "result": {
                "success": True,
                "removed": removed,
                "summary": summary,
            },
        }

    if action == "addStudyLog":
        sid = normalize_student_id(payload.get("studentId") or "")
        if not sid:
            return {"ok": False, "message": "Student ID missing."}
        hours = float(payload.get("hours") or 0)
        entry_date = str(payload.get("date") or _today())[:10]
        proof = ""
        if isinstance(result, dict):
            proof = str(result.get("proofUrl") or "")
        proof = proof or str(payload.get("proofUrl") or "")
        row: dict[str, Any] = {
            "date": entry_date,
            "topic": str(payload.get("subjects") or payload.get("reason") or payload.get("topic") or ""),
            "hours": hours,
            "proof": proof,
        }
        for field, max_len in (
            ("tomorrowTarget", 300),
            ("reason", 300),
            ("mentorSupport", 120),
            ("targetCompleted", 40),
        ):
            val = str(payload.get(field) or "").strip()[:max_len]
            if val:
                row[field] = val
        row["submittedAt"] = now
        doc = await _student_doc(db, sid)
        logs = _merge_logs(doc.get("studyLog") or [], [row])
        stats = _recompute_stats(logs, doc.get("stats") or {})
        reports = _weekly_reports_from_logs(logs, stats)
        await db[DASHBOARD_STUDENTS].update_one(
            {"studentId": sid},
            {"$set": {"studentId": sid, "studyLog": logs, "stats": stats, "reports": reports, "updatedAt": now}},
            upsert=True,
        )
        await _rebuild_leaderboard(db)
        return {
            "ok": True,
            "success": True,
            "proofUrl": proof,
            "stats": stats,
        }

    if action == "deleteStudyLog":
        sid = normalize_student_id(payload.get("studentId") or "")
        date = str(payload.get("date") or "")[:10]
        topic = str(payload.get("topic") or payload.get("subjects") or "")
        try:
            hours = round(float(payload.get("hours") or 0), 2)
        except (TypeError, ValueError):
            hours = 0.0
        if not sid or not date:
            return {"ok": False, "message": "Date missing."}
        doc = await _student_doc(db, sid)
        logs = []
        removed = False
        for row in list(doc.get("studyLog") or []):
            if not isinstance(row, dict):
                continue
            try:
                row_hours = round(float(row.get("hours") or 0), 2)
            except (TypeError, ValueError):
                row_hours = 0.0
            same = (
                str(row.get("date") or "")[:10] == date
                and row_hours == hours
                and (not topic or str(row.get("topic") or "") == topic)
            )
            if same and not removed:
                removed = True
                continue
            logs.append(row)
        logs = _merge_logs(logs, [])
        stats = _recompute_stats(logs, doc.get("stats") or {})
        reports = _weekly_reports_from_logs(logs, stats)
        await db[DASHBOARD_STUDENTS].update_one(
            {"studentId": sid},
            {"$set": {"studentId": sid, "studyLog": logs, "stats": stats, "reports": reports, "updatedAt": now}},
            upsert=True,
        )
        await _rebuild_leaderboard(db)
        return {"ok": True, "success": True, "removed": removed, "stats": stats}

    if action == "announcements.create":
        created = result if isinstance(result, dict) else {}
        item = {
            "id": created.get("id") or f"ANN-{datetime.now(timezone.utc).strftime('%H%M%S')}",
            "title": created.get("title") or payload.get("title") or "",
            "message": created.get("body") or created.get("message") or payload.get("body") or payload.get("message") or "",
            "audience": created.get("audience") or payload.get("audience") or "All Batches",
            "date": created.get("date") or _today(),
            "pinned": bool(created.get("pinned")),
            "author": created.get("author") or "Ujjwal Pathak",
        }
        shared = await db[DASHBOARD_SHARED].find_one({"_id": "shared"}) or {}
        announcements = await _visible_announcements(db, [item] + list(shared.get("announcements") or []))
        await db[DASHBOARD_SHARED].update_one(
            {"_id": "shared"},
            {"$set": {"announcements": announcements[:200], "updatedAt": now}},
            upsert=True,
        )
        push_service.spawn(push_service.push_to_all(
            f"📢 {item.get('title') or 'New announcement'}",
            str(item.get("message") or "")[:180] or "Open the app to read the full announcement.",
            link="home",
            tag=f"ann-{item.get('id')}",
            batch=str(item.get("audience") or ""),
        ))
        return {"ok": True, "result": item}

    if action in {"notes.create", "notes.finalizeUpload"}:
        created = result if isinstance(result, dict) else {}
        item = {
            "id": created.get("id") or payload.get("id") or f"NOTE-{datetime.now(timezone.utc).strftime('%H%M%S')}",
            "title": payload.get("title") or created.get("title") or "",
            "description": payload.get("description") or "",
            "subject": payload.get("subject") or "",
            "audience": payload.get("audience") or "All Batches",
            "group": payload.get("group") or "Both Groups",
            "fileName": payload.get("fileName") or "",
            "fileId": created.get("fileId") or payload.get("fileId") or "",
            "fileUrl": payload.get("fileUrl") or created.get("fileUrl") or "",
            "uploadedBy": "Ujjwal Pathak",
            "date": _today(),
            "category": payload.get("category") or "",
        }
        shared = await db[DASHBOARD_SHARED].find_one({"_id": "shared"}) or {}
        notes = await _visible_materials(db, [item] + list(shared.get("notes") or []))
        await db[DASHBOARD_SHARED].update_one(
            {"_id": "shared"},
            {"$set": {"notes": notes[:400], "updatedAt": now}},
            upsert=True,
        )
        push_service.spawn(push_service.push_to_all(
            f"📚 New material: {item.get('title') or item.get('subject') or 'Study notes'}",
            str(item.get("description") or "")[:180] or "New study material is waiting in the Material tab.",
            link="notes",
            tag=f"note-{item.get('id')}",
            batch=str(item.get("audience") or ""),
            group=str(item.get("group") or ""),
        ))
        return {"ok": True, "result": item}

    if action == "notes.delete":
        # Apps Script ke sync/mirror se aata hai jab Drive se koi file hatti hai
        # (ya mentor row hataata hai). Pehle ye action support hi nahi tha —
        # isliye Mongo me hataya hua note pada reh jaata tha (BRB2 wala case).
        note_id = str(payload.get("id") or payload.get("noteId") or "").strip()
        file_id = str(payload.get("fileId") or "").strip()
        if not note_id and not file_id:
            return {"ok": False, "message": "Note id missing."}
        shared = await db[DASHBOARD_SHARED].find_one({"_id": "shared"}) or {}
        current = list(shared.get("notes") or [])

        def _is_target(n: Any) -> bool:
            if not isinstance(n, dict):
                return False
            if note_id and str(n.get("id") or "") == note_id:
                return True
            if file_id and str(n.get("fileId") or "") == file_id:
                return True
            return False

        kept = [n for n in current if not _is_target(n)]
        removed = len(current) - len(kept)
        if removed:
            await db[DASHBOARD_SHARED].update_one(
                {"_id": "shared"},
                {"$set": {"notes": kept, "updatedAt": now}},
                upsert=True,
            )
        return {"ok": True, "success": True, "removed": removed}

    if action == "students.addNote":
        sid = normalize_student_id(payload.get("id") or payload.get("studentId") or "")
        note = str(payload.get("note") or "").strip()
        if not sid or not note:
            return {"ok": False, "message": "Note missing."}
        doc = await _student_doc(db, sid)
        notes = [{"date": _today(), "note": note}] + list(doc.get("mentorNotes") or [])
        await db[DASHBOARD_STUDENTS].update_one(
            {"studentId": sid},
            {"$set": {"studentId": sid, "mentorNotes": notes[:200], "updatedAt": now}},
            upsert=True,
        )
        push_service.spawn(push_service.push_to_student(
            sid,
            "📝 New mentor guidance",
            note[:180],
            link="home",
            tag=f"mentor-note-{sid}",
        ))
        return {"ok": True}

    if action == "feedback.send":
        sid = normalize_student_id(payload.get("studentId") or "")
        message = str(payload.get("message") or "").strip()
        if not sid or not message:
            return {"ok": False, "message": "Feedback missing."}
        doc = await _student_doc(db, sid)
        item = {
            "id": f"FB-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}",
            "studentId": sid,
            "date": _today(),
            "mentor": payload.get("mentor") or "Ujjwal Pathak",
            "message": message,
        }
        feedback = [item] + list(doc.get("feedback") or [])
        await db[DASHBOARD_STUDENTS].update_one(
            {"studentId": sid},
            {"$set": {"studentId": sid, "feedback": feedback[:200], "updatedAt": now}},
            upsert=True,
        )
        push_service.spawn(push_service.push_to_student(
            sid,
            f"💬 Message from {item.get('mentor') or 'your mentor'}",
            message[:180],
            link="message",
            tag=f"feedback-{sid}",
        ))
        return {"ok": True}

    if action == "feedback.read":
        fid = str(payload.get("id") or "")
        sid = normalize_student_id(payload.get("studentId") or "")
        if sid:
            doc = await _student_doc(db, sid)
            feedback = [x for x in (doc.get("feedback") or []) if str(x.get("id")) != fid]
            await db[DASHBOARD_STUDENTS].update_one(
                {"studentId": sid},
                {"$set": {"feedback": feedback, "updatedAt": now}},
                upsert=True,
            )
        return {"ok": True, "success": True}

    return {"ok": False, "message": f"Unsupported write: {action}"}


@router.post("/session-check")
async def session_check(principal=Depends(dashboard_student)):
    """Cheap "is this session still good?" for the gateway's proof upload.

    dashboard_student already re-reads the account and access state on every
    call, and its bcrypt proof is cached, so this costs one small DB read instead
    of a fresh password hash. The proof upload used to call /api/student-auth/login
    (full bcrypt, 25 s budget) before every file and failed with 503 when that
    service was busy.
    """
    return {"ok": True, "studentId": principal["studentId"]}


@router.post("/write")
async def write_dashboard_section(body: DashboardWriteBody, principal=Depends(dashboard_student)):
    action = str(body.action or "").strip()
    if action not in WRITE_ACTIONS:
        # Mentor actions need verified assignment/global policy; this student
        # endpoint must not infer it from a mentor token or an arbitrary ID.
        deny(403, "Student action denied.")
    payload = own_payload(principal, body.payload, body.studentId)
    if body.result not in (None, {}):
        deny(403, "Client result injection denied.")
    applied = await apply_dashboard_write(action, payload, None)
    if not applied.get("ok"):
        return {"ok": False, "result": {"success": False, "message": applied.get("message") or "Write failed"}}
    fallback_result: dict[str, Any] = {
        "success": True,
        "proofUrl": applied.get("proofUrl"),
        "stats": applied.get("stats"),
    }
    if applied.get("solvedQuestions") is not None:
        fallback_result["totalSolved"] = int(applied.get("totalSolved") or 0)
        fallback_result["solvedQuestions"] = applied.get("solvedQuestions") or {}
    return {"ok": True, "result": applied.get("result") or fallback_result}


async def _verified_daily_days(db):
    """Only server-written official Full-10 evidence; never client totals/review scores."""
    totals = {}; seen = set()
    async for row in db[STUDENT_MCQ_ATTEMPTS].find({'kind':'daily', 'rankingVerification.eligible': True}):
        v = row.get('rankingVerification') or {}
        if v.get('policy') != 'official-daily-full10-v1' or v.get('attempted') != 10:
            continue
        sid = normalize_student_id(row.get('studentId') or '')
        key = (sid, v.get('setId'))
        try: day = date.fromisoformat(v['day']); correct = int(v['correct'])
        except (KeyError, ValueError, TypeError): continue
        if not sid or not key[1] or key in seen or not 0 <= correct <= 10: continue
        seen.add(key)
        bucket = totals.setdefault(sid, {}).setdefault(day, [0,0])
        bucket[0] += 10; bucket[1] += correct
    return totals
