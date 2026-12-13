"""Explicit mentor workspace operations. No startup migrations or scheduled writes.
Roster membership is read from Students, not copied from client-selected IDs.
A review plan is bound to a mentor and expires. Commit never automatically retries
an uncertain transfer. Bulk transfers are per-student, NOT all-or-nothing.
"""
import re
import os
import hashlib
import hmac
import jwt
import uuid
from datetime import datetime, timedelta, timezone

import httpx
from fastapi import APIRouter, Depends, HTTPException, Header, Response
from pydantic import BaseModel, ConfigDict, Field
from pymongo.errors import DuplicateKeyError

from auth import require_mentor
from config import settings
from db import STUDENT_ACCOUNTS, STUDENT_MESSAGES, get_db
from routers.student_auth import (
    _drift_cache,
    _sheet_students_rows,
    lookup_contact_phones,
    ALLOWED_STUDENT_BATCHES,
    STUDENTS_SHEET_ID,
    STUDENTS_SHEET_ROW_LIMIT,
)

router = APIRouter(prefix="/api/mentor-workspace", tags=["mentor-workspace"])
PLANS = "mentor_workspace_plans"
ANNOUNCEMENTS = "mentor_workspace_announcements"
LOCKS = "mentor_workspace_membership_locks"
SHEET_OPS = "mentor_workspace_sheet_ops"
GROUPS = {"group1": "Group 1", "group2": "Group 2", "both": "Both"}
_NON_ENROLLMENT_BATCHES = {"workbook review", "all", "all batches", "unassigned", "fixture"}


def _col_letter(index: int) -> str:
    out, n = "", index + 1
    while n:
        n, rem = divmod(n - 1, 26)
        out = chr(65 + rem) + out
    return out


def _has_direct_sheets_credentials() -> bool:
    return bool(
        (os.environ.get("NOTES_GOOGLE_SA_JSON") or os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON") or "").strip()
    )


def _valid_destination_batches(rows: list | None = None) -> set[str]:
    valid = set(ALLOWED_STUDENT_BATCHES)
    for r in rows or []:
        b = str((r or {}).get("batch") or "").strip()
        if b and b.lower() not in _NON_ENROLLMENT_BATCHES:
            valid.add(b)
    return valid


def now():
    return datetime.now(timezone.utc).isoformat()


def group_key(value):
    text = re.sub(r"\s+", " ", str(value or "").strip().lower())
    if "both" in text or "combined" in text or re.search(r"group\s*(?:1|i)\s*(?:&|and|\+|/)\s*(?:group\s*)?(?:2|ii)\b", text):
        return "both"
    if re.fullmatch(r"(?:group\s*|g)?(?:1|i)", text):
        return "group1"
    if re.fullmatch(r"(?:group\s*|g)?(?:2|ii)", text):
        return "group2"
    return "unknown"


async def roster():
    raw = await _sheet_students_rows()
    if not raw or len(raw) >= STUDENTS_SHEET_ROW_LIMIT:
        raise HTTPException(503, "Students source empty or bounded read reached its limit. No mutation allowed.")
    header = [" ".join(str(x or "").strip().lower().split()) for x in raw[0]]
    def column(*names):
        for name in names:
            if name in header:
                return header.index(name)
        raise HTTPException(503, "Students source schema is missing a required membership column.")
    si, bi, gi = column("student id", "studentid", "id"), column("batch"), column("group", "groups")
    ni = next((header.index(n) for n in ["student name", "name"] if n in header), None)
    pi = next((header.index(n) for n in ("whatsapp number", "whatsapp", "phone number", "mobile number", "phone", "mobile") if n in header), None)
    account_rows = await get_db()[STUDENT_ACCOUNTS].find(
        {},
        {"studentId": 1, "studentName": 1, "batch": 1, "group": 1, "phone": 1, "whatsapp": 1,
         "removedAt": 1, "status": 1, "accessEnabled": 1},
    ).to_list(length=5000)
    accounts = {str(x.get("studentId") or "").strip().upper(): x for x in account_rows}
    result, seen = [], set()
    for row in raw[1:]:
        def cell(i):
            return str(row[i] or "").strip() if i is not None and i < len(row) else ""
        sid = cell(si).upper()
        if not re.fullmatch(r"UMP\d{4,}", sid) or sid == "UMP0000" or "(master)" in cell(ni).lower():
            continue
        if sid in seen:
            raise HTTPException(503, "Duplicate Student IDs in authoritative roster. Resolve before proceeding.")
        seen.add(sid)
        account = accounts.get(sid)
        if account and (account.get("removedAt") or str(account.get("status") or "").lower() == "removed"):
            continue
        batch, raw_group = cell(bi), cell(gi)
        # Contact fallback is resolved by exact Student ID, never by name.
        phone = (
            str((account or {}).get("phone") or "").strip()
            or str((account or {}).get("whatsapp") or "").strip()
            or cell(pi)
        )
        result.append({"id": sid, "studentId": sid, "name": cell(ni) or sid, "phone": phone, "batch": batch, "group": raw_group,
                       "groupKey": group_key(raw_group), "mongoReady": bool(account),
                       "membershipConsistent": bool(account and account.get("batch") == batch and group_key(account.get("group")) == group_key(raw_group)),
                       "accessEnabled": bool(account and account.get("accessEnabled") is not False)})
    missing_phone_ids = [row["studentId"] for row in result if not row["phone"]]
    contact_phones = await lookup_contact_phones(missing_phone_ids)
    for row in result:
        row["phone"] = row["phone"] or contact_phones.get(row["studentId"], "")
    return result


class Scope(BaseModel):
    model_config = ConfigDict(extra="forbid")
    batch: str = Field(min_length=1, max_length=80)
    group: str = Field(pattern=r"^(group1|group2|both)$")


class ReviewBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: str = Field(pattern=r"^(transfer|message|announcement)$")
    studentIds: list[str] = Field(default_factory=list, max_length=100)
    scopes: list[Scope] = Field(default_factory=list, max_length=24)
    destination: Scope | None = None
    text: str = Field(default="", max_length=4000)
    title: str = Field(default="", max_length=200)


class ConfirmBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm: str


def select_recipients(rows, body):
    by_id = {r["id"]: r for r in rows}
    ids = list(dict.fromkeys(body.studentIds))
    if any(sid not in by_id for sid in ids):
        raise HTTPException(409, "Recipient missing or removed from current roster. Refresh.")
    scoped = {(s.batch, s.group) for s in body.scopes}
    if body.scopes:
        unknown = scoped - {(r["batch"], r["groupKey"]) for r in rows}
        if unknown:
            raise HTTPException(409, "Selected workspace has no current members.")
        matching = [r["id"] for r in rows if (r["batch"], r["groupKey"]) in scoped]
        if ids and not set(ids).issubset(matching):
            raise HTTPException(409, "Selected student is outside the reviewed workspace.")
        if not ids:
            ids = matching
    if not ids or len(ids) > 100:
        raise HTTPException(400, "Choose between 1 and 100 unique recipients per review.")
    chosen = [by_id[sid] for sid in ids]
    if any(not r["membershipConsistent"] or r["groupKey"] == "unknown" for r in chosen):
        raise HTTPException(409, "Enrollment and app membership must agree before this operation. No auto-repair.")
    return chosen


@router.get("/roster")
async def get_roster(_mentor=Depends(require_mentor)):
    return {"students": await roster(), "source": "authoritative Students roster", "mock": False}


async def membership_bridge_ready():
    if _has_direct_sheets_credentials():
        try:
            from routers.notes_inbox import _google_token

            if _google_token():
                return True
        except Exception as exc:
            raise HTTPException(
                503,
                "Google Sheets membership bridge credentials failed verification. No transfer write attempted.",
            ) from exc
    url = str(getattr(settings, "student_admin_script_url", "") or "").strip()
    key = str(getattr(settings, "student_import_key", "") or "").strip()
    if not url or not key:
        raise HTTPException(503, "Protected membership bridge is not configured. Transfer is unavailable.")
    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
            response = await client.post(url, json={"action": "mentorMembershipCapabilities", "payload": {"adminKey": key}})
            response.raise_for_status()
            result = response.json().get("result", {})
        if result.get("membershipVersion") != 2 or not result.get("reconciliationFence"):
            raise ValueError("bridge version unavailable")
    except Exception as exc:
        raise HTTPException(503, "Protected membership bridge has not passed its read-only capability check. No transfer write attempted.") from exc


def require_communication_release(kind):
    if kind == "transfer" and os.getenv("MENTOR_WORKSPACE_TRANSFERS_ENABLED", "0") != "1":
        raise HTTPException(503, "New membership transfers are on hold until the protected Sheet bridge is verified. Nothing changed.")
    if kind in {"message", "announcement"} and os.getenv("MENTOR_WORKSPACE_COMMUNICATIONS_ENABLED", "0") != "1":
        raise HTTPException(503, "New workspace messages and announcements are on hold until compatible student readers are released. Existing inbox remains available.")


@router.post("/review")
async def review(body: ReviewBody, mentor=Depends(require_mentor)):
    require_communication_release(body.kind)
    rows = await roster()
    chosen = select_recipients(rows, body)
    if body.kind == "transfer":
        if not body.studentIds or body.scopes or len(chosen) > 30 or not body.destination:
            raise HTTPException(400, "Transfer requires 1–30 explicit students and a destination.")
        if body.destination.batch not in _valid_destination_batches(rows):
            raise HTTPException(400, "Destination batch must match enrollment labels.")
        if all(r["batch"] == body.destination.batch and r["groupKey"] == body.destination.group for r in chosen):
            raise HTTPException(400, "Destination is unchanged.")
        if await get_db()[LOCKS].find_one({"_id": {"$in": [r["id"] for r in chosen]}}):
            raise HTTPException(409, "An unresolved membership operation holds a student lock. Reconcile that operation first.")
        await membership_bridge_ready()
    elif not body.text.strip() or (body.kind == "announcement" and not body.title.strip()):
        raise HTTPException(400, "Message text and announcement title are required.")
    pid = str(uuid.uuid4())
    doc = {"_id": pid, "mentor": mentor.get("sub"), "createdAt": now(),
           "expiresAt": (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat(),
           "state": "review", "body": body.model_dump(), "recipients": chosen}
    await get_db()[PLANS].insert_one(doc)
    return {"planId": pid, "kind": body.kind, "recipients": chosen, "recipientCount": len(chosen),
            "expiresAt": doc["expiresAt"], "destination": body.destination.model_dump() if body.destination else None,
            "accessPolicy": "destination-only; preserve history and submitted work", "bulkAtomic": False}


class _PreWriteSheetRejection(Exception):
    """Raised when the protected Sheet bridge explicitly confirms NO write occurred."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


_PRE_WRITE_REJECTION_CODES = {
    "unauthorized",
    "invalid_request",
    "expected_membership_required",
    "busy",
    "operation_conflict",
    "missing_students_tab",
    "schema_mismatch",
    "missing_or_duplicate_id",
    "membership_conflict",
}


def _locate_sheet_student_row(raw: list, sid: str) -> tuple[int, int, int, int, str, str]:
    """Return (row_num_1based, id_col, batch_col, group_col, prev_batch, prev_group)."""
    if not raw or len(raw) >= STUDENTS_SHEET_ROW_LIMIT:
        raise _PreWriteSheetRejection(
            "missing_students_tab",
            "Students sheet empty or row limit reached before write. Nothing changed; lock released.",
        )
    header = [str(x or "").strip().lower() for x in raw[0]]

    def find_col(*names: str) -> int:
        for n in names:
            if n in header:
                return header.index(n)
        return -1

    id_col = find_col("student id", "studentid", "id")
    batch_col = find_col("batch")
    group_col = find_col("group", "groups")
    if id_col < 0 or batch_col < 0 or group_col < 0:
        raise _PreWriteSheetRejection(
            "schema_mismatch",
            "Students sheet header missing required membership column. Nothing changed; lock released.",
        )

    def cell(row: list, idx: int) -> str:
        return str(row[idx] or "").strip() if idx < len(row) else ""

    matches = [
        (row_num, row)
        for row_num, row in enumerate(raw[1:], start=2)
        if cell(row, id_col).upper() == sid
    ]
    if len(matches) != 1:
        raise _PreWriteSheetRejection(
            "missing_or_duplicate_id",
            f"Expected 1 row for {sid} in Students sheet, found {len(matches)}. Nothing changed; lock released.",
        )
    row_num, matched_row = matches[0]
    return (
        row_num,
        id_col,
        batch_col,
        group_col,
        cell(matched_row, batch_col),
        cell(matched_row, group_col),
    )


async def _direct_sheet_membership_transfer(sid: str, old: dict, destination: dict, operation_id: str) -> dict:
    """Authoritative Google Sheets API v4 Compare-And-Swap membership update.

    Reads the live Students tab, verifies the unique row for `sid` still matches
    `(expectedBatch, expectedGroup)`, records an idempotent operation marker in
    Mongo, writes ONLY the Batch and Group cells on that row, and verifies the
    written values via immediate readback. Avoids any dependency on stale
    Apps Script `allowedBatches` lists while preserving every safety invariant.
    """
    sid_norm = str(sid or "").strip().upper()
    target_batch = str((destination or {}).get("batch") or "").strip()
    dest_group_key = str((destination or {}).get("group") or "").strip()
    target_group = GROUPS.get(dest_group_key, "")
    expected_batch = str((old or {}).get("batch") or "").strip()
    expected_group = str((old or {}).get("group") or "").strip()
    op = str(operation_id or "").strip()

    if (
        not re.fullmatch(r"UMP\d{4,}", sid_norm)
        or sid_norm == "UMP0000"
        or not target_batch
        or target_batch.lower() in _NON_ENROLLMENT_BATCHES
        or not target_group
        or not re.fullmatch(r"[a-zA-Z0-9:-]{10,100}", op)
    ):
        raise _PreWriteSheetRejection(
            "invalid_request",
            "Invalid transfer request parameters before write. Nothing changed; lock released.",
        )
    if not expected_batch or not expected_group:
        raise _PreWriteSheetRejection(
            "expected_membership_required",
            "Expected current membership is required before write. Nothing changed; lock released.",
        )

    db = get_db()
    signature = [sid_norm, expected_batch, group_key(expected_group), target_batch, dest_group_key]
    saved = await db[SHEET_OPS].find_one({"_id": op})
    if saved:
        if saved.get("signature") != signature:
            raise _PreWriteSheetRejection(
                "operation_conflict",
                "Operation ID already bound to different transfer parameters. Nothing changed; lock released.",
            )
        if saved.get("state") == "completed" and isinstance(saved.get("result"), dict):
            return saved["result"]
        if saved.get("state") == "closed":
            raise _PreWriteSheetRejection(
                "operation_conflict",
                "Operation was fenced before write. Nothing changed; lock released.",
            )
        raise HTTPException(
            503,
            "Protected Sheet membership write uncertain. Reconcile membership before a new transfer.",
        )

    try:
        from routers.notes_inbox import _google_token

        token = _google_token()
    except Exception as exc:
        raise _PreWriteSheetRejection(
            "bridge_auth_failed",
            "Google Sheets service credentials unavailable before write. Nothing changed; lock released.",
        ) from exc

    try:
        raw = await _sheet_students_rows()
    except Exception as exc:
        raise _PreWriteSheetRejection(
            "sheet_read_failed",
            "Students sheet could not be read before write. Nothing changed; lock released.",
        ) from exc

    if target_batch not in _valid_destination_batches(
        [{"batch": str(r[header_idx] or "").strip()} for r in raw[1:] for header_idx in [next((i for i, h in enumerate(raw[0]) if str(h or "").strip().lower() == "batch"), -1)] if header_idx >= 0 and header_idx < len(r)]
    ):
        raise _PreWriteSheetRejection(
            "invalid_request",
            "Destination batch is not in allowed enrollment batches. Nothing changed; lock released.",
        )

    row_num, id_col, batch_col, group_col, prev_batch, prev_group = _locate_sheet_student_row(raw, sid_norm)
    if prev_batch != expected_batch or group_key(prev_group) != group_key(expected_group):
        raise _PreWriteSheetRejection(
            "membership_conflict",
            "Student's Sheet batch/group changed before write. Refresh and review again; lock released.",
        )

    await db[SHEET_OPS].insert_one({"_id": op, "signature": signature, "state": "running", "at": now()})

    id_cell = f"Students!{_col_letter(id_col)}{row_num}"
    batch_cell = f"Students!{_col_letter(batch_col)}{row_num}"
    group_cell = f"Students!{_col_letter(group_col)}{row_num}"
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    write_url = f"https://sheets.googleapis.com/v4/spreadsheets/{STUDENTS_SHEET_ID}/values:batchUpdate"
    read_url = f"https://sheets.googleapis.com/v4/spreadsheets/{STUDENTS_SHEET_ID}/values:batchGet"

    try:
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
            write_res = await client.post(
                write_url,
                headers=headers,
                json={
                    "valueInputOption": "RAW",
                    "data": [
                        {"range": batch_cell, "values": [[target_batch]]},
                        {"range": group_cell, "values": [[target_group]]},
                    ],
                },
            )
            if write_res.status_code in {400, 401, 403, 404}:
                await db[SHEET_OPS].delete_one({"_id": op, "state": "running"})
                raise _PreWriteSheetRejection(
                    f"http_{write_res.status_code}",
                    f"Google Sheets rejected write before applying (HTTP {write_res.status_code}). Nothing changed; lock released.",
                )
            write_res.raise_for_status()
            read_res = await client.get(
                read_url,
                headers={"Authorization": f"Bearer {token}"},
                params=[
                    ("ranges", id_cell),
                    ("ranges", batch_cell),
                    ("ranges", group_cell),
                    ("valueRenderOption", "FORMATTED_VALUE"),
                ],
            )
            read_res.raise_for_status()
            vrs = read_res.json().get("valueRanges") or []
    except _PreWriteSheetRejection:
        raise
    except Exception as exc:
        raise HTTPException(
            502,
            "Sheet outcome is unknown; do not retry. Reconcile membership before a new transfer.",
        ) from exc

    def _vr_val(idx: int) -> str:
        if idx >= len(vrs):
            return ""
        vals = vrs[idx].get("values") or []
        return str(vals[0][0] or "").strip() if vals and vals[0] else ""

    if (
        _vr_val(0).upper() != sid_norm
        or _vr_val(1) != target_batch
        or group_key(_vr_val(2)) != dest_group_key
    ):
        raise HTTPException(502, "Sheet readback mismatch; manual reconciliation required.")

    result = {
        "success": True,
        "studentId": sid_norm,
        "previousBatch": prev_batch,
        "previousGroup": prev_group,
        "batch": target_batch,
        "group": target_group,
    }
    await db[SHEET_OPS].update_one(
        {"_id": op},
        {"$set": {"state": "completed", "result": result, "completedAt": now()}},
    )
    _drift_cache["at"] = None
    _drift_cache["payload"] = None
    return result


async def sheet_membership(sid, old, destination, operation_id):
    if _has_direct_sheets_credentials():
        return await _direct_sheet_membership_transfer(sid, old, destination, operation_id)

    url = str(getattr(settings, "student_admin_script_url", "") or "").strip()
    key = str(getattr(settings, "student_import_key", "") or "").strip()
    if not url or not key:
        raise _PreWriteSheetRejection("not_configured", "Protected membership bridge is not configured. No write attempted.")
    payload = {"studentId": sid, "expectedBatch": old["batch"], "expectedGroup": old["group"],
               "batch": destination["batch"], "group": GROUPS[destination["group"]],
               "operationId": operation_id, "adminKey": key}
    try:
        async with httpx.AsyncClient(timeout=65, follow_redirects=True) as client:
            res = await client.post(url, json={"action": "mentorChangeMembership", "payload": payload})
            res.raise_for_status()
            result = res.json().get("result", {})
    except Exception as exc:
        raise HTTPException(502, "Sheet outcome is unknown; do not retry. Reconcile membership before a new transfer.") from exc
    if not result.get("success"):
        code = str(result.get("code") or "").strip()
        if code in _PRE_WRITE_REJECTION_CODES:
            raise _PreWriteSheetRejection(
                code,
                f"Sheet rejected transfer before write ({code}). Nothing changed; lock released.",
            )
        raise HTTPException(503, "Protected Sheet membership write uncertain. Reconcile membership before a new transfer.")
    if result.get("studentId") != sid or result.get("batch") != destination["batch"] or group_key(result.get("group")) != destination["group"]:
        raise HTTPException(502, "Sheet readback mismatch; manual reconciliation required.")
    return result


async def transfer_one(plan, row):
    db = get_db()
    sid = row["id"]
    # A durable exclusive lock is retained on uncertain failure, rather than
    # silently expiring and allowing an unsafe retry. Operator reconciliation required.
    try:
        await db[LOCKS].insert_one({"_id": sid, "planId": plan["_id"], "at": now()})
    except DuplicateKeyError:
        return {"studentId": sid, "state": "blocked", "message": "Another/unresolved transfer holds the membership lock."}
    stage = "before_sheet"
    try:
        dest = plan["body"]["destination"]
        account = await db[STUDENT_ACCOUNTS].find_one({"studentId": sid})
        if not account or account.get("batch") != row["batch"] or group_key(account.get("group")) != row["groupKey"]:
            await db[LOCKS].delete_one({"_id": sid, "planId": plan["_id"]})
            return {"studentId": sid, "state": "conflict"}
        stage = "sheet_attempted"
        await sheet_membership(sid, row, dest, plan["_id"] + ":" + sid)
        stage = "sheet_updated"
        update = await db[STUDENT_ACCOUNTS].update_one(
            {"studentId": sid, "batch": row["batch"], "group": account.get("group"), "membershipVersion": account.get("membershipVersion")},
            {"$set": {"batch": dest["batch"], "group": GROUPS[dest["group"]], "updatedAt": now(),
                      "membershipVersion": str(uuid.uuid4()), "membershipUpdatedBy": plan["mentor"], "membershipOperationId": plan["_id"]}})
        if not update.matched_count:
            raise RuntimeError("Mongo membership conflict after Sheet write")
        # No credentials, progress, submitted work, ranks, validity or historical
        # snapshots are touched. Existing current-membership ACLs pick up destination.
        await db[LOCKS].delete_one({"_id": sid, "planId": plan["_id"]})
        return {"studentId": sid, "state": "completed"}
    except _PreWriteSheetRejection as pre_err:
        await db[LOCKS].delete_one({"_id": sid, "planId": plan["_id"]})
        return {
            "studentId": sid,
            "state": "conflict" if pre_err.code == "membership_conflict" else "rejected",
            "code": pre_err.code,
            "message": pre_err.message,
        }
    except Exception:
        return {"studentId": sid, "state": "needs_reconciliation", "stage": stage,
                "message": "No automatic retry. Verify Students + Mongo; lock retained."}


@router.post("/send")
async def send_now(body: ReviewBody, mentor=Depends(require_mentor)):
    """One-shot message/announcement: same guards as a review, then send at once.

    The dashboard's batch/group composer used to need two taps ("Review
    recipients & changes" → "Confirm message") for a plain reply. This endpoint
    keeps every guard that mattered — roster read, recipient selection,
    membership consistency, the communications release flag, a bound plan,
    no automatic retry — and commits in the same request. Transfers are
    deliberately excluded: those may not be one-tap.
    """
    if body.kind == "transfer":
        raise HTTPException(400, "Transfers need an explicit review and confirmation.")
    plan = await review(body, mentor)
    outcome = await commit(plan["planId"], ConfirmBody(confirm="CONFIRM"), mentor)
    return {**plan, **outcome, "direct": True}


@router.post("/plans/{plan_id}/commit")
async def commit(plan_id: str, body: ConfirmBody, mentor=Depends(require_mentor)):
    db = get_db()
    plan = await db[PLANS].find_one({"_id": plan_id, "mentor": mentor.get("sub")})
    if not plan:
        raise HTTPException(404, "Review plan not found.")
    if body.confirm != "CONFIRM":
        raise HTTPException(400, "Explicit confirmation required.")
    if plan["state"] != "review":
        return {"state": plan["state"], "outcomes": plan.get("outcomes", []), "retryAllowed": False}
    require_communication_release(plan["body"]["kind"])
    if plan["expiresAt"] < now():
        raise HTTPException(409, "Review expired. Prepare a new review.")
    fresh = {r["id"]: r for r in await roster()}
    reviewed_body = ReviewBody(**plan["body"])
    if reviewed_body.scopes and not reviewed_body.studentIds:
        current_ids = {r["id"] for r in select_recipients(list(fresh.values()), reviewed_body)}
        if current_ids != {r["id"] for r in plan["recipients"]}:
            raise HTTPException(409, "Group membership changed since review. Review recipient count again.")
    for old in plan["recipients"]:
        current = fresh.get(old["id"])
        if not current or not current["membershipConsistent"] or (current["batch"], current["groupKey"]) != (old["batch"], old["groupKey"]):
            raise HTTPException(409, "Membership changed since review. Nothing committed; review again.")
    claimed = await db[PLANS].update_one({"_id": plan_id, "state": "review"}, {"$set": {"state": "running", "startedAt": now()}})
    if not claimed.modified_count:
        raise HTTPException(409, "Operation already claimed. Read status; do not retry.")
    outcomes = []
    try:
        kind = plan["body"]["kind"]
        if kind == "announcement":
            item = {"_id": plan_id, "id": "WS-" + plan_id, "title": plan["body"]["title"].strip(),
                    "body": plan["body"]["text"].strip(), "message": plan["body"]["text"].strip(),
                    "date": now(), "author": "Mentor", "pinned": False,
                    "workspaceTargets": [s for s in plan["body"]["scopes"]],
                    "recipientIds": [r["id"] for r in plan["recipients"]], "audience": "Workspace recipients"}
            await db[ANNOUNCEMENTS].insert_one(item)
        for row in plan["recipients"]:
            if kind == "transfer":
                outcome = await transfer_one(plan, row)
            elif kind == "message":
                message = {"id": "ws-" + plan_id, "from": "mentor", "text": plan["body"]["text"].strip(), "at": plan["createdAt"]}
                await db[STUDENT_MESSAGES].update_one({"studentId": row["id"]},
                    {"$addToSet": {"messages": message}, "$set": {"studentName": row["name"], "batch": row["batch"], "updatedAt": now()}}, upsert=True)
                outcome = {"studentId": row["id"], "state": "completed"}
            else:
                outcome = {"studentId": row["id"], "state": "completed"}
            outcomes.append(outcome)
            await db[PLANS].update_one({"_id": plan_id}, {"$set": {"outcomes": outcomes}})
            if outcome["state"] not in {"completed", "blocked", "conflict", "rejected"}:
                break  # uncertain writes stop the bulk; never blindly retry remaining
        state = "completed" if len(outcomes) == len(plan["recipients"]) and all(x["state"] == "completed" for x in outcomes) else "partial"
        await db[PLANS].update_one({"_id": plan_id}, {"$set": {"state": state, "outcomes": outcomes, "finishedAt": now()}})
        has_locks = bool(await db[LOCKS].find_one({"planId": plan_id})) if kind == "transfer" else False
        # Inbox persists even if push is unavailable. No WhatsApp calls.
        if kind in {"message", "announcement"}:
            import push as push_service
            async def notify():
                for row in plan["recipients"]:
                    try:
                        await push_service.push_to_student(row["id"], "New mentor message" if kind == "message" else "New announcement",
                                                           "Open the app to read it.", link="home", tag="ws-" + plan_id)
                    except Exception:
                        pass
            push_service.spawn(notify())
        return {"state": state, "kind": kind, "outcomes": outcomes, "hasActiveLocks": has_locks, "retryAllowed": False}
    except Exception as exc:
        await db[PLANS].update_one({"_id": plan_id}, {"$set": {"state": "needs_reconciliation", "outcomes": outcomes}})
        raise HTTPException(502, "Operation interrupted. Read plan status; do not automatically resend.") from exc


@router.get("/plans/{plan_id}")
async def status(plan_id: str, mentor=Depends(require_mentor)):
    db = get_db()
    row = await db[PLANS].find_one({"_id": plan_id, "mentor": mentor.get("sub")}, {"_id": 0})
    if not row:
        raise HTTPException(404, "Plan not found.")
    kind = (row.get("body") or {}).get("kind")
    has_locks = bool(await db[LOCKS].find_one({"planId": plan_id})) if kind == "transfer" else False
    return {**row, "kind": kind, "hasActiveLocks": has_locks}


async def announcements_for_student(db, student_id):
    account = await db[STUDENT_ACCOUNTS].find_one({"studentId": student_id})
    if not account:
        return []
    result = []
    async for item in db[ANNOUNCEMENTS].find({}, {"_id": 0}):
        targets = item.get("workspaceTargets") or []
        allowed = any(s["batch"] == account.get("batch") and s["group"] == group_key(account.get("group")) for s in targets) if targets else student_id in item.get("recipientIds", [])
        if allowed and student_id in item.get("recipientIds", []):
            # Internal recipient lists/review metadata never reach student apps.
            result.append({k: item[k] for k in ("id", "title", "body", "message", "date", "author", "pinned", "audience") if k in item})
    return result


@router.get("/announcements")
async def list_announcements(_mentor=Depends(require_mentor)):
    from routers.student_dashboard import _visible_announcements
    db = get_db()
    rows = [x async for x in db[ANNOUNCEMENTS].find({}, {"_id": 0})]
    return {"announcements": await _visible_announcements(db, rows)}


@router.post("/announcements/{announcement_id}/pin")
async def pin_announcement(announcement_id: str, _mentor=Depends(require_mentor)):
    from routers.student_dashboard import _visible_announcements
    db = get_db()
    doc = await db[ANNOUNCEMENTS].find_one({"id": announcement_id})
    if not doc or not await _visible_announcements(db, [doc]):
        raise HTTPException(404, "Announcement not found.")
    changed = await db[ANNOUNCEMENTS].update_one({"_id":doc["_id"], "pinned":doc.get("pinned")}, {"$set":{"pinned":not bool(doc.get("pinned"))}})
    if not changed.matched_count:
        raise HTTPException(409, "Announcement changed; refresh before pinning again.")
    return {"ok":True, "id":announcement_id, "pinned":not bool(doc.get("pinned"))}


async def _direct_sheet_membership_fence(plan: dict, row: dict) -> dict:
    sid = str(row["id"]).strip().upper()
    op = f"{plan['_id']}:{sid}"
    dest = plan["body"]["destination"]
    signature = [sid, str(row.get("batch") or "").strip(), group_key(row.get("group")), str(dest["batch"]).strip(), str(dest["group"]).strip()]

    db = get_db()
    saved = await db[SHEET_OPS].find_one({"_id": op})
    if saved and saved.get("signature") != signature:
        raise HTTPException(503, "Operation conflict while fencing Sheet operation; locks retained.")
    if not saved:
        await db[SHEET_OPS].insert_one({"_id": op, "signature": signature, "state": "closed", "closedAt": now()})
    elif saved.get("state") != "completed":
        await db[SHEET_OPS].update_one({"_id": op}, {"$set": {"state": "closed", "closedAt": now()}})

    # Best-effort fence any pre-upgrade Apps Script receipt if configured.
    key = str(getattr(settings, "student_import_key", "") or "").strip()
    url = str(getattr(settings, "student_admin_script_url", "") or "").strip()
    if key and url:
        payload = {
            "adminKey": key,
            "studentId": sid,
            "operationId": op,
            "expectedBatch": row["batch"],
            "expectedGroup": row["group"],
            "batch": dest["batch"],
            "group": GROUPS[dest["group"]],
        }
        try:
            async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
                reply = await client.post(url, json={"action": "mentorMembershipFence", "payload": payload})
                if reply.status_code < 400:
                    r_json = reply.json().get("result", {})
                    if r_json.get("code") in {"busy", "operation_conflict"}:
                        raise HTTPException(503, "Apps Script lock busy during fence; locks retained.")
        except HTTPException:
            raise
        except Exception:
            pass

    try:
        raw = await _sheet_students_rows()
        _, _, _, _, current_batch, current_group = _locate_sheet_student_row(raw, sid)
    except Exception as exc:
        raise HTTPException(503, "Could not verify authoritative Students sheet during fence; locks retained.") from exc

    return {
        "success": True,
        "operationClosed": True,
        "studentId": sid,
        "batch": current_batch,
        "group": current_group,
    }


async def fence_membership(plan, row):
    if _has_direct_sheets_credentials():
        return await _direct_sheet_membership_fence(plan, row)

    key = str(getattr(settings, "student_import_key", "") or "").strip()
    url = str(getattr(settings, "student_admin_script_url", "") or "").strip()
    if not key or not url:
        raise HTTPException(503, "Protected reconciliation fence unavailable; locks retained.")
    dest = plan["body"]["destination"]
    payload = {"adminKey": key, "studentId": row["id"], "operationId": plan["_id"] + ":" + row["id"],
               "expectedBatch": row["batch"], "expectedGroup": row["group"], "batch": dest["batch"], "group": GROUPS[dest["group"]]}
    try:
        async with httpx.AsyncClient(timeout=65, follow_redirects=True) as client:
            reply = await client.post(url, json={"action": "mentorMembershipFence", "payload": payload})
            reply.raise_for_status()
            result = reply.json().get("result", {})
        if not result.get("success") or not result.get("operationClosed") or result.get("studentId") != row["id"]:
            raise ValueError("Unverified fence")
        return result
    except Exception as exc:
        raise HTTPException(503, "Could not close the old Sheet operation. Membership locks retained; no automatic retry.") from exc


@router.post("/plans/{plan_id}/reconcile")
async def reconcile(plan_id: str, body: ConfirmBody, mentor=Depends(require_mentor)):
    """Explicit readback-only reconciliation. Never changes Sheet/account membership.
    Release a transfer lock only if both stores demonstrably agree on original
    or requested membership. A mixed state remains locked for operator review.
    """
    if body.confirm != "RECONCILE":
        raise HTTPException(400, "Explicit reconciliation confirmation required.")
    db = get_db()
    plan = await db[PLANS].find_one({"_id": plan_id, "mentor": mentor.get("sub")})
    if not plan or plan["body"]["kind"] != "transfer":
        raise HTTPException(404, "Transfer plan not found.")
    if plan["state"] not in {"partial", "needs_reconciliation", "reconciled"}:
        raise HTTPException(409, "Only terminal interrupted transfers may be reconciled; a running request must finish first.")
    fenced = {r['id']: await fence_membership(plan, r) for r in plan['recipients']}
    # Fence a delayed Mongo CAS too. This changes recovery metadata only,
    # never batch/group, so an old in-flight write cannot apply after unlock.
    for old in plan['recipients']:
        account = await db[STUDENT_ACCOUNTS].find_one({'studentId': old['id']})
        if not account:
            raise HTTPException(409, "Missing account; membership locks retained.")
        changed = await db[STUDENT_ACCOUNTS].update_one(
            {'studentId':old['id'], 'batch':account.get('batch'), 'group':account.get('group'), 'membershipVersion':account.get('membershipVersion')},
            {'$set': {'membershipVersion':str(uuid.uuid4()), 'membershipFencePlanId':plan_id}})
        if not changed.matched_count:
            raise HTTPException(409, "Concurrent membership change; locks retained. Recheck status.")
    rows = {r['id']: r for r in await roster()}
    outcomes = []
    dest = plan['body']['destination']
    for old in plan['recipients']:
        r = rows.get(old['id'])
        same = (r['batch'], r['groupKey']) if r and r['membershipConsistent'] else None
        fence = fenced[old['id']]
        if same != (fence['batch'], group_key(fence['group'])):
            same = None
        if same == (dest['batch'], dest['group']):
            state = 'completed'
        elif same == (old['batch'], old['groupKey']):
            state = 'not_applied'
        else:
            state = 'needs_reconciliation'
        if state != 'needs_reconciliation':
            await db[LOCKS].delete_one({'_id': old['id'], 'planId': plan_id})
        outcomes.append({'studentId': old['id'], 'state': state})
    state = 'reconciled' if all(r['state'] != 'needs_reconciliation' for r in outcomes) else 'needs_reconciliation'
    await db[PLANS].update_one({'_id': plan_id}, {'$set': {'state': state, 'outcomes': outcomes, 'reconciledAt': now()}})
    has_locks = bool(await db[LOCKS].find_one({'planId': plan_id}))
    return {'state': state, 'kind': 'transfer', 'outcomes': outcomes, 'hasActiveLocks': has_locks, 'retryAllowed': False}


@router.post("/plans/{plan_id}/resolve")
async def resolve_mixed_transfer(plan_id: str, body: ConfirmBody, mentor=Depends(require_mentor)):
    """Explicit mentor resolution when Sheet completed before a network timeout left Mongo behind
    (or when both stores already match an expected endpoint). Fences the Sheet operation first,
    aligns Mongo account membership strictly to the verified Sheet row (destination or original),
    and releases the student membership lock cleanly.
    """
    if body.confirm != "RESOLVE":
        raise HTTPException(400, "Explicit resolution confirmation required.")
    db = get_db()
    plan = await db[PLANS].find_one({"_id": plan_id, "mentor": mentor.get("sub")})
    if not plan or plan["body"]["kind"] != "transfer":
        raise HTTPException(404, "Transfer plan not found.")
    if plan["state"] not in {"partial", "needs_reconciliation", "reconciled"}:
        raise HTTPException(409, "Only terminal interrupted transfers may be resolved.")

    fenced = {r["id"]: await fence_membership(plan, r) for r in plan["recipients"]}
    dest = plan["body"]["destination"]
    outcomes = []
    for old in plan["recipients"]:
        sid = old["id"]
        fence = fenced[sid]
        sheet_pair = (str(fence.get("batch") or "").strip(), group_key(fence.get("group")))
        account = await db[STUDENT_ACCOUNTS].find_one({"studentId": sid})
        if not account:
            outcomes.append({"studentId": sid, "state": "needs_reconciliation", "message": "Missing Mongo account."})
            continue
        if sheet_pair == (dest["batch"], dest["group"]):
            await db[STUDENT_ACCOUNTS].update_one(
                {"studentId": sid},
                {
                    "$set": {
                        "batch": dest["batch"],
                        "group": GROUPS[dest["group"]],
                        "updatedAt": now(),
                        "membershipVersion": str(uuid.uuid4()),
                        "membershipUpdatedBy": plan["mentor"],
                        "membershipOperationId": plan_id,
                    }
                },
            )
            await db[LOCKS].delete_one({"_id": sid})
            outcomes.append({"studentId": sid, "state": "completed", "message": "Synced app membership to destination Sheet row."})
        elif sheet_pair == (old["batch"], old["groupKey"]):
            await db[STUDENT_ACCOUNTS].update_one(
                {"studentId": sid},
                {
                    "$set": {
                        "batch": old["batch"],
                        "group": GROUPS.get(old["groupKey"], old["group"]),
                        "updatedAt": now(),
                        "membershipVersion": str(uuid.uuid4()),
                        "membershipFencePlanId": plan_id,
                    }
                },
            )
            await db[LOCKS].delete_one({"_id": sid})
            outcomes.append({"studentId": sid, "state": "not_applied", "message": "Sheet stayed on original membership; lock released."})
        else:
            outcomes.append({"studentId": sid, "state": "needs_reconciliation", "message": f"Sheet has unexpected ({fence.get('batch')} / {fence.get('group')})."})

    all_resolved = all(r["state"] != "needs_reconciliation" for r in outcomes)
    final_state = (
        "completed"
        if all_resolved and all(r["state"] == "completed" for r in outcomes)
        else ("reconciled" if all_resolved else "needs_reconciliation")
    )
    await db[PLANS].update_one({"_id": plan_id}, {"$set": {"state": final_state, "outcomes": outcomes, "resolvedAt": now()}})
    has_locks = bool(await db[LOCKS].find_one({"planId": plan_id}))
    return {"state": final_state, "kind": "transfer", "outcomes": outcomes, "hasActiveLocks": has_locks, "retryAllowed": False}


class StudentSessionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    studentId: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=200)


def credential_binding(account):
    # Signed proof is revoked immediately by password reset. No raw password
    # or password hash is placed in the token, response or application log.
    value = str(account.get("passwordHash") or account.get("password") or "")
    return hmac.new(settings.jwt_secret.encode(), value.encode(), hashlib.sha256).hexdigest()


def student_access_ok(account):
    from routers.student_auth import _attempt_access_allowed
    return bool(account and not account.get("removedAt") and str(account.get("status") or "").lower() != "removed"
                and account.get("accessEnabled") is not False
                and (account.get("master") or _attempt_access_allowed(str(account.get("attempt") or ""), str(account.get("batch") or ""))))


@router.post("/student/session")
async def student_session(body: StudentSessionBody, response: Response):
    response.headers["Cache-Control"] = "no-store"
    from routers.student_auth import normalize_student_id, _password_ok
    sid = normalize_student_id(body.studentId)
    account = await get_db()[STUDENT_ACCOUNTS].find_one({"studentId": sid})
    if not student_access_ok(account):
        raise HTTPException(401, "Student session could not be verified.")
    bucket = datetime.now(timezone.utc).strftime("%Y%m%d%H%M")
    limits = get_db()["workspace_session_limits"]
    # One bounded counter per real account, not one document per request/minute.
    matched = await limits.update_one({"_id": sid, "bucket": bucket}, {"$inc": {"attempts": 1}})
    if not matched.matched_count:
        try:
            await limits.update_one({"_id": sid, "bucket": {"$ne": bucket}}, {"$set": {"bucket": bucket, "attempts": 1}}, upsert=True)
        except DuplicateKeyError:
            await limits.update_one({"_id": sid, "bucket": bucket}, {"$inc": {"attempts": 1}})
    limit = await limits.find_one({"_id": sid})
    if limit.get("attempts", 0) > 20:
        raise HTTPException(429, "Too many session checks. Wait one minute before trying again.")
    if not student_access_ok(account) or not _password_ok(body.password, account):
        raise HTTPException(401, "Student session could not be verified.")
    token = jwt.encode({"sub": sid, "role": "student_workspace", "binding": credential_binding(account),
                        "exp": datetime.now(timezone.utc) + timedelta(minutes=15)}, settings.jwt_secret, algorithm="HS256")
    return {"studentId": sid, "token": token, "expiresIn": 900}


async def workspace_student(x_workspace_token: str = Header(default="")):
    try:
        proof = jwt.decode(x_workspace_token, settings.jwt_secret, algorithms=["HS256"])
    except Exception as exc:
        raise HTTPException(401, "Private inbox session required.") from exc
    if proof.get("role") != "student_workspace":
        raise HTTPException(403, "Private student session required.")
    account = await get_db()[STUDENT_ACCOUNTS].find_one({"studentId": proof.get("sub")})
    if not student_access_ok(account) or not hmac.compare_digest(str(proof.get("binding") or ""), credential_binding(account)):
        raise HTTPException(401, "Student session changed. Sign in again.")
    return account


@router.get("/student/messages")
async def student_private_messages(response: Response, account=Depends(workspace_student)):
    response.headers["Cache-Control"] = "no-store"
    row = await get_db()[STUDENT_MESSAGES].find_one({"studentId": account["studentId"]}) or {}
    return {"studentId": account["studentId"], "messages": row.get("messages", [])}


@router.get("/student/announcements")
async def student_private_announcements(response: Response, account=Depends(workspace_student)):
    response.headers["Cache-Control"] = "no-store"
    from routers.student_dashboard import _visible_announcements
    rows = await announcements_for_student(get_db(), account["studentId"])
    return {"studentId": account["studentId"], "announcements": await _visible_announcements(get_db(), rows)}
