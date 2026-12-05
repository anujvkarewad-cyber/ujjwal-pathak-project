"""Student App Access Block & History Report (JSON + PDF + Tracker Sheet Snapshot).

Answers the mentor's exact operational questions across all cohorts:
  1. Whose app access is currently OFF (Batch-wise & Group-wise)?
  2. For each student, was their access ever turned OFF before (Repeat vs 1st Time)?
  3. How many times was their access turned OFF (`timesBlocked`)?
  4. Exact dates/times of every OFF -> ON period, how many days/hours each block
     lasted, total days blocked, and the reason recorded for each block.
  5. Complete Batch-wise & Group-wise record of previously blocked students whose
     access is now restored (ON).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import requests

from db import DASHBOARD_STUDENTS, STUDENT_ACCESS_EVENTS, STUDENT_ACCOUNTS

try:
    import pymupdf as fitz  # PyMuPDF >= 1.24 preferred import
except ImportError:  # pragma: no cover
    import fitz  # type: ignore

logger = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))

CANONICAL_BATCH_ORDER = [
    "Before Result Batch 1",
    "Before Result Batch 2",
    "After Result Batch 1",
    "After Result Batch 1 With Classes",
    "After Result Batch 2",
    "Last 25 days planner batch",
    "Super 30",
    "Workbook Review",
]

CANONICAL_GROUP_ORDER = [
    "Group 1",
    "Group 2",
    "Both Groups",
]

ACCESS_HISTORY_SHEET_TAB = "AccessHistoryLog"


def _canonical_batch(raw: Any) -> str:
    txt = " ".join(str(raw or "").strip().split())
    if not txt:
        return "Unassigned Batch"
    low = txt.lower()
    for b in CANONICAL_BATCH_ORDER:
        if b.lower() == low:
            return b
    return txt


def _canonical_group(raw: Any) -> str:
    txt = " ".join(str(raw or "").strip().split())
    if not txt:
        return "Unassigned Group"
    low = txt.lower()
    if low in {"1", "g1", "grp 1", "group 1", "group-1", "grp1"}:
        return "Group 1"
    if low in {"2", "g2", "grp 2", "group 2", "group-2", "grp2"}:
        return "Group 2"
    if low in {
        "both",
        "both groups",
        "group 1 & 2",
        "group 1 and 2",
        "1 & 2",
        "g1 & g2",
        "all groups",
    }:
        return "Both Groups"
    return txt


def _batch_sort_key(batch: str) -> Tuple[int, str]:
    for idx, b in enumerate(CANONICAL_BATCH_ORDER):
        if b.lower() == batch.lower():
            return (idx, batch.lower())
    if batch == "Unassigned Batch":
        return (999, "zzzz")
    return (100, batch.lower())


def _group_sort_key(group: str) -> Tuple[int, str]:
    for idx, g in enumerate(CANONICAL_GROUP_ORDER):
        if g.lower() == group.lower():
            return (idx, group.lower())
    if group == "Unassigned Group":
        return (999, "zzzz")
    return (100, group.lower())


def parse_access_ts(value: Any) -> Optional[datetime]:
    """Parse ISO UTC timestamps or legacy IST sheet timestamps into timezone-aware UTC."""
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)
    text = str(value or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    has_explicit_tz = "+" in text[10:] or "-" in text[10:]
    is_space_stamp = " " in text and "T" not in text and not has_explicit_tz
    for candidate in (text, text[:19], text[:16]):
        try:
            dt = datetime.fromisoformat(candidate)
            if dt.tzinfo is None:
                # Space-separated "YYYY-MM-DD HH:MM" stamps from sheet mirrors are IST;
                # naive ISO "YYYY-MM-DDTHH:MM:SS" stamps in Mongo are UTC.
                dt = dt.replace(tzinfo=IST if is_space_stamp else timezone.utc)
            return dt.astimezone(timezone.utc)
        except ValueError:
            continue
    try:
        dt = datetime.fromisoformat(text[:10]).replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def fmt_ist(dt_utc: Optional[datetime]) -> str:
    if dt_utc is None:
        return "Before 15 Oct 2026"
    ist_dt = dt_utc.astimezone(IST)
    return ist_dt.strftime("%d %b %Y, %I:%M %p")


def fmt_ist_short(dt_utc: Optional[datetime]) -> str:
    if dt_utc is None:
        return "Pre-15 Oct"
    ist_dt = dt_utc.astimezone(IST)
    return ist_dt.strftime("%d %b %y %I:%M %p")


def fmt_duration_minutes(minutes: Optional[int]) -> str:
    if minutes is None:
        return "Pre-log"
    mins = max(0, int(minutes))
    if mins < 1:
        return "< 1m"
    days, rem = divmod(mins, 1440)
    hours, rem_mins = divmod(rem, 60)
    if days > 0 and hours > 0:
        return f"{days}d {hours}h"
    if days > 0:
        return f"{days}d"
    if hours > 0 and rem_mins > 0:
        return f"{hours}h {rem_mins}m"
    if hours > 0:
        return f"{hours}h"
    return f"{rem_mins}m"


def build_student_intervals(
    events: List[Dict[str, Any]],
    account: Dict[str, Any],
    now_utc: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    """Reconstruct complete chronological lockout intervals for a single student."""
    now = now_utc or datetime.now(timezone.utc)
    parsed_events: List[Tuple[datetime, Dict[str, Any]]] = []
    for ev in events or []:
        ts = parse_access_ts(ev.get("at"))
        if ts is not None:
            parsed_events.append((ts, ev))
    parsed_events.sort(key=lambda pair: pair[0])

    raw_intervals: List[Dict[str, Any]] = []
    open_block: Optional[Dict[str, Any]] = None

    for ts, ev in parsed_events:
        enabled = bool(ev.get("enabled"))
        reason = str(ev.get("reason") or "").strip()
        actor = str(ev.get("by") or "mentor").strip()
        if not enabled:
            if open_block is None:
                open_block = {
                    "offAtUtc": ts,
                    "reason": reason,
                    "by": actor,
                }
            elif reason and not open_block.get("reason"):
                open_block["reason"] = reason
        else:
            if open_block is not None:
                raw_intervals.append({
                    "offAtUtc": open_block["offAtUtc"],
                    "onAtUtc": ts,
                    "active": False,
                    "legacyStart": False,
                    "reason": open_block.get("reason") or "",
                    "by": open_block.get("by") or "mentor",
                    "restoredBy": actor,
                })
                open_block = None
            elif not raw_intervals:
                # First recorded toggle was ON -> student was OFF before Oct 15 logging began
                raw_intervals.append({
                    "offAtUtc": None,
                    "onAtUtc": ts,
                    "active": False,
                    "legacyStart": True,
                    "reason": reason or "Blocked prior to 15 Oct 2026",
                    "by": "mentor",
                    "restoredBy": actor,
                })

    currently_off = account.get("accessEnabled") is False
    acc_reason = str(account.get("accessReason") or "").strip()
    acc_by = str(account.get("accessUpdatedBy") or "mentor").strip()
    acc_updated_utc = parse_access_ts(account.get("accessUpdatedAt"))

    if open_block is not None:
        if currently_off:
            raw_intervals.append({
                "offAtUtc": open_block["offAtUtc"],
                "onAtUtc": None,
                "active": True,
                "legacyStart": False,
                "reason": open_block.get("reason") or acc_reason or "Access turned OFF",
                "by": open_block.get("by") or acc_by,
                "restoredBy": "",
            })
        else:
            end_ts = acc_updated_utc
            if end_ts is None or end_ts < open_block["offAtUtc"]:
                end_ts = now
            raw_intervals.append({
                "offAtUtc": open_block["offAtUtc"],
                "onAtUtc": end_ts,
                "active": False,
                "legacyStart": False,
                "reason": open_block.get("reason") or acc_reason,
                "by": open_block.get("by") or acc_by,
                "restoredBy": acc_by,
            })
    else:
        if currently_off:
            raw_intervals.append({
                "offAtUtc": acc_updated_utc,
                "onAtUtc": None,
                "active": True,
                "legacyStart": acc_updated_utc is None,
                "reason": acc_reason or "Access turned OFF",
                "by": acc_by,
                "restoredBy": "",
            })
        elif not raw_intervals and acc_updated_utc is not None:
            # Toggled ON before event logging started
            raw_intervals.append({
                "offAtUtc": None,
                "onAtUtc": acc_updated_utc,
                "active": False,
                "legacyStart": True,
                "reason": "Blocked & restored prior to 15 Oct 2026",
                "by": acc_by,
                "restoredBy": acc_by,
            })

    formatted: List[Dict[str, Any]] = []
    for idx, item in enumerate(raw_intervals, start=1):
        off_utc: Optional[datetime] = item["offAtUtc"]
        on_utc: Optional[datetime] = item["onAtUtc"]
        active = bool(item["active"])
        end_ref = now if active else on_utc
        if off_utc is not None and end_ref is not None:
            mins = max(0, int((end_ref - off_utc).total_seconds() // 60))
            days_float = round(mins / 1440.0, 2)
        else:
            mins = None
            days_float = None

        formatted.append({
            "index": idx,
            "active": active,
            "legacyStart": bool(item.get("legacyStart")),
            "offAt": off_utc.isoformat() if off_utc else "",
            "offAtIst": fmt_ist(off_utc) if off_utc else "Before 15 Oct 2026",
            "offAtShort": fmt_ist_short(off_utc) if off_utc else "Pre-15 Oct",
            "onAt": on_utc.isoformat() if on_utc else "",
            "onAtIst": "STILL OFF" if active else fmt_ist(on_utc),
            "onAtShort": "STILL OFF" if active else fmt_ist_short(on_utc),
            "durationMinutes": mins,
            "durationDays": days_float,
            "durationLabel": fmt_duration_minutes(mins),
            "reason": item.get("reason") or "—",
            "by": item.get("by") or "mentor",
        })
    return formatted


def _is_excluded_account(sid: str, acc: Dict[str, Any]) -> bool:
    if not sid:
        return True
    if acc.get("master") is True:
        return True
    if acc.get("removedAt") or str(acc.get("status") or "").strip().lower() == "removed":
        return True
    if sid in {"UMP0000", "UMP9900"}:
        return True
    name_low = str(acc.get("studentName") or "").strip().lower()
    if "demo student" in name_low or "tutorial" in name_low:
        return True
    return False


def _parse_tracker_day_str(value: Any) -> Optional[date]:
    s = str(value or "").strip()
    if not s:
        return None
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        try:
            return date.fromisoformat(s[:10])
        except ValueError:
            pass
    for fmt in ("%d/%m/%Y", "%d-%m-%Y", "%Y/%m/%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(s[:10], fmt).date()
        except ValueError:
            continue
    return None


def _last_tracker_fields(
    last_date: Optional[date],
    today_ist: date,
) -> Dict[str, Any]:
    if last_date is None:
        return {
            "lastTrackerDate": "",
            "lastTrackerLabel": "Never",
            "daysSinceLastTracker": None,
            "daysSinceLastTrackerLabel": "Never",
        }
    days = max(0, (today_ist - last_date).days)
    if days == 0:
        days_label = "Today (0d)"
    else:
        days_label = f"{days}d ago"
    return {
        "lastTrackerDate": last_date.isoformat(),
        "lastTrackerLabel": last_date.strftime("%d %b %y"),
        "daysSinceLastTracker": days,
        "daysSinceLastTrackerLabel": days_label,
    }


def _student_record_from_intervals(
    sid: str,
    acc: Dict[str, Any],
    intervals: List[Dict[str, Any]],
    stats: Dict[str, Any],
    last_tracker_date: Optional[date] = None,
    today_ist: Optional[date] = None,
    submitted_dates: Optional[set] = None,
    tracker_start_date: Optional[date] = None,
    range_start: Optional[date] = None,
    range_end: Optional[date] = None,
    attendance_by_day: Optional[Dict[Any, Any]] = None,
) -> Dict[str, Any]:
    currently_off = acc.get("accessEnabled") is False
    closed_intervals = [iv for iv in intervals if not iv["active"]]
    active_interval = next((iv for iv in intervals if iv["active"]), None)

    prev_mins = sum(int(iv["durationMinutes"] or 0) for iv in closed_intervals)
    curr_mins = int(active_interval["durationMinutes"] or 0) if active_interval else 0
    total_mins = prev_mins + curr_mins

    times_blocked = len(intervals)
    prev_count = len(closed_intervals)
    was_blocked_before = prev_count >= 1

    latest_iv = active_interval or (intervals[-1] if intervals else None)
    last_reason = (
        (active_interval.get("reason") if active_interval else "")
        or str(acc.get("accessReason") or "").strip()
        or (latest_iv.get("reason") if latest_iv else "")
        or "—"
    )

    ref_today_ist = today_ist or datetime.now(IST).date()
    start_d = (
        tracker_start_date
        or _parse_tracker_day_str(acc.get("trackerStartDate"))
        or _parse_tracker_day_str(acc.get("joiningDate"))
        or _parse_tracker_day_str(acc.get("joinedOn"))
    )
    # A submission recorded before the student's tracker start (re-joined or
    # bulk-imported accounts) is stale — never show it as "last tracker".
    if start_d and last_tracker_date and last_tracker_date < start_d:
        last_tracker_date = None
    tracker_meta = _last_tracker_fields(last_tracker_date, ref_today_ist)
    sub_set = submitted_dates or set()
    # Submission window: mentor-chosen range, else the classic last-20-days
    # strip. Days before the student's tracker start (join date / batch start
    # / override) are excluded so a 1 Dec joiner is never shown 20 red days.
    win_end = range_end or ref_today_ist
    win_start = range_start or (win_end - timedelta(days=19))
    if win_start > win_end:
        win_start, win_end = win_end, win_start
    recent_tracker_days = []
    cursor_d = win_start
    while cursor_d <= win_end:
        if not (start_d and cursor_d < start_d):
            # A submitted log always wins; otherwise leave/absent (mentor-
            # excused) are shown as themselves, never as a raw "missed" X.
            att_kind = str((attendance_by_day or {}).get(cursor_d) or "")
            if cursor_d in sub_set:
                status = "submitted"
            elif att_kind in ("leave", "absent"):
                status = att_kind
            else:
                status = "missed"
            recent_tracker_days.append({
                "date": cursor_d.isoformat(),
                "day": str(cursor_d.day),
                "dow": cursor_d.strftime("%a"),
                "submitted": status == "submitted",
                "status": status,
            })
        cursor_d += timedelta(days=1)
    expected_days = len(recent_tracker_days)
    submitted_days = sum(1 for dd in recent_tracker_days if dd["submitted"])
    leave_days = sum(1 for dd in recent_tracker_days if dd.get("status") == "leave")
    absent_days = sum(1 for dd in recent_tracker_days if dd.get("status") == "absent")
    # Leave/absent days are excused — they are not "didn't submit" days.
    not_submitted_days = max(0, expected_days - submitted_days - leave_days - absent_days)

    return {
        "id": sid,
        "studentId": sid,
        "name": " ".join(str(acc.get("studentName") or sid).strip().split()) or sid,
        "batch": _canonical_batch(acc.get("batch")),
        "group": _canonical_group(acc.get("group")),
        "attempt": str(acc.get("attempt") or "").strip(),
        "currentlyOff": currently_off,
        "statusLabel": "OFF" if currently_off else "ON (Restored)",
        "wasBlockedBefore": was_blocked_before,
        "previousBlocksCount": prev_count,
        "timesBlocked": times_blocked,
        "currentBlockMinutes": curr_mins,
        "currentBlockDays": round(curr_mins / 1440.0, 2),
        "currentBlockLabel": fmt_duration_minutes(curr_mins) if currently_off else "—",
        "previousDaysBlocked": round(prev_mins / 1440.0, 2),
        "previousDurationLabel": fmt_duration_minutes(prev_mins) if prev_count > 0 else "0m",
        "totalMinutesBlocked": total_mins,
        "totalDaysBlocked": round(total_mins / 1440.0, 2),
        "totalDurationLabel": fmt_duration_minutes(total_mins),
        "accessReason": str(acc.get("accessReason") or "").strip() or (last_reason if currently_off else ""),
        "lastReason": last_reason,
        "accessUpdatedAt": str(acc.get("accessUpdatedAt") or "").strip()
        or (latest_iv.get("offAt") if currently_off and latest_iv else (latest_iv.get("onAt") if latest_iv else "")),
        "blockedSinceIst": active_interval["offAtIst"] if active_interval else "—",
        "lastRestoredIst": closed_intervals[-1]["onAtIst"] if closed_intervals else "—",
        "attendance": float((stats or {}).get("attendance") or 0),
        "studyHours": float((stats or {}).get("averageHours") or 0),
        **tracker_meta,
        "recentTrackerDays": recent_tracker_days,
        "rangeFrom": win_start.isoformat(),
        "rangeTo": win_end.isoformat(),
        "expectedDays": expected_days,
        "submittedDays": submitted_days,
        "leaveDays": leave_days,
        "absentDays": absent_days,
        "notSubmittedDays": not_submitted_days,
        "intervals": intervals,
    }


def assemble_report_from_records(
    records: List[Dict[str, Any]],
    now_utc: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Sort student history records Batch-wise & Group-wise and compute summary matrices."""
    now = now_utc or datetime.now(timezone.utc)

    def _row_sort_key(r: Dict[str, Any]):
        return (
            _batch_sort_key(r["batch"]),
            _group_sort_key(r["group"]),
            -int(r.get("timesBlocked") or 0),
            -float(r.get("totalMinutesBlocked") or 0),
            r["studentId"],
        )

    ever_blocked = [r for r in records if int(r.get("timesBlocked") or 0) > 0 or r.get("currentlyOff")]
    ever_blocked.sort(key=_row_sort_key)

    currently_off = [r for r in ever_blocked if r.get("currentlyOff")]
    previously_off = [r for r in ever_blocked if not r.get("currentlyOff")]

    # Build Batch x Group breakdown
    cohort_map: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for r in ever_blocked:
        key = (r["batch"], r["group"])
        bucket = cohort_map.get(key)
        if bucket is None:
            bucket = {
                "batch": r["batch"],
                "group": r["group"],
                "currentlyOffCount": 0,
                "currentlyOffRepeatCount": 0,
                "currentlyOffFirstTimeCount": 0,
                "previouslyBlockedNowOnCount": 0,
                "totalEverBlockedCount": 0,
                "totalBlockIncidents": 0,
                "totalDaysBlocked": 0.0,
            }
            cohort_map[key] = bucket
        bucket["totalEverBlockedCount"] += 1
        bucket["totalBlockIncidents"] += int(r.get("timesBlocked") or 0)
        bucket["totalDaysBlocked"] = round(
            bucket["totalDaysBlocked"] + float(r.get("totalDaysBlocked") or 0.0), 2
        )
        if r.get("currentlyOff"):
            bucket["currentlyOffCount"] += 1
            if r.get("wasBlockedBefore"):
                bucket["currentlyOffRepeatCount"] += 1
            else:
                bucket["currentlyOffFirstTimeCount"] += 1
        else:
            bucket["previouslyBlockedNowOnCount"] += 1

    batch_group_breakdown = sorted(
        cohort_map.values(),
        key=lambda b: (_batch_sort_key(b["batch"]), _group_sort_key(b["group"])),
    )

    repeat_currently_off = sum(1 for r in currently_off if r.get("wasBlockedBefore"))
    first_time_currently_off = len(currently_off) - repeat_currently_off
    total_incidents = sum(int(r.get("timesBlocked") or 0) for r in ever_blocked)
    total_days_all = round(sum(float(r.get("totalDaysBlocked") or 0.0) for r in ever_blocked), 2)

    batches_present = sorted(
        {r["batch"] for r in ever_blocked},
        key=_batch_sort_key,
    )
    groups_present = sorted(
        {r["group"] for r in ever_blocked},
        key=_group_sort_key,
    )

    return {
        "ok": True,
        "generatedAt": now.isoformat(),
        "generatedAtIst": fmt_ist(now) + " IST",
        "summary": {
            "currentlyOffCount": len(currently_off),
            "currentlyOffRepeatCount": repeat_currently_off,
            "currentlyOffFirstTimeCount": first_time_currently_off,
            "previouslyBlockedNowOnCount": len(previously_off),
            "totalEverBlockedCount": len(ever_blocked),
            "totalBlockIncidents": total_incidents,
            "totalDaysBlockedAll": total_days_all,
        },
        "batches": batches_present,
        "groups": groups_present,
        "batchGroupBreakdown": batch_group_breakdown,
        "currentlyOffStudents": currently_off,
        "previouslyOffStudents": previously_off,
        "allEverBlockedStudents": ever_blocked,
    }


async def build_access_history_report(
    db,
    now_utc: Optional[datetime] = None,
    range_start: Optional[date] = None,
    range_end: Optional[date] = None,
) -> Dict[str, Any]:
    """Query MongoDB (`student_accounts` + `student_access_events`) and build full access report."""
    now = now_utc or datetime.now(timezone.utc)

    accounts = await db[STUDENT_ACCOUNTS].find(
        {},
        {
            "_id": 0,
            "studentId": 1,
            "studentName": 1,
            "batch": 1,
            "group": 1,
            "attempt": 1,
            "joiningDate": 1,
            "trackerStartDate": 1,
            "joinedOn": 1,
            "accessEnabled": 1,
            "accessReason": 1,
            "accessUpdatedAt": 1,
            "accessUpdatedBy": 1,
            "status": 1,
            "removedAt": 1,
            "master": 1,
        },
    ).to_list(length=10000)

    events_cursor = db[STUDENT_ACCESS_EVENTS].find(
        {},
        {"_id": 0, "studentId": 1, "enabled": 1, "at": 1, "reason": 1, "by": 1},
    )
    all_events = await events_cursor.to_list(length=50000)

    events_by_sid: Dict[str, List[Dict[str, Any]]] = {}
    for ev in all_events:
        sid = str(ev.get("studentId") or "").strip().upper()
        if sid:
            events_by_sid.setdefault(sid, []).append(ev)

    today_ist = now.astimezone(IST).date()
    submitted_dates_by_sid: Dict[str, set] = {}
    stats_by_id: Dict[str, Dict[str, Any]] = {}
    async for doc in db[DASHBOARD_STUDENTS].find({}, {"_id": 0, "studentId": 1, "stats": 1, "studyLog": 1}):
        sid = str(doc.get("studentId") or "").strip().upper()
        if not sid:
            continue
        stats_by_id[sid] = doc.get("stats") or {}
        for row in doc.get("studyLog") or []:
            if not isinstance(row, dict):
                continue
            d = _parse_tracker_day_str(row.get("date"))
            if d and d <= today_ist:
                submitted_dates_by_sid.setdefault(sid, set()).add(d)

    # Also merge Google Sheet tracker form submissions (best-effort)
    try:
        from routers import student_dashboard as sd_mod
        if hasattr(sd_mod, "_fetch_tracker_form_rows"):
            form_rows = await sd_mod._fetch_tracker_form_rows()
            for row in form_rows or []:
                sid = str(row.get("studentId") or "").strip().upper()
                d = row.get("date")
                if isinstance(d, str):
                    d = _parse_tracker_day_str(d)
                if sid and d and d <= today_ist:
                    submitted_dates_by_sid.setdefault(sid, set()).add(d)
    except Exception:
        pass

    tracker_cfg = None
    sd_mod = None
    try:
        from routers import student_dashboard as _sd_mod
        sd_mod = _sd_mod
        # NOTE: both lookups below used to probe non-existent function names
        # (`_get_tracker_start_config` / `_effective_student_tracker_start`),
        # so eff_start silently stayed None and every student got the full
        # 20-day strip regardless of their joining date. Call the real APIs.
        tracker_cfg = await sd_mod._tracker_start_config(db, create_if_missing=False)
    except Exception:
        tracker_cfg = None

    # Leave/absent marks for the strip window (defaults match the last-20-day
    # strip): excused days must render as L/A, not as a missed red X.
    att_kind_by_sid: Dict[str, Dict[Any, Any]] = {}
    try:
        from routers import attendance as _att_mod
        att_from = range_start or (today_ist - timedelta(days=19))
        att_to = range_end or today_ist
        att_index = await _att_mod.attendance_index(db, att_from, att_to)
        for (a_sid, a_day), a_val in att_index.items():
            a_key = str(a_sid or "").strip().upper()
            a_kind = str((a_val or {}).get("kind") or "")
            if a_key and a_day and a_kind:
                att_kind_by_sid.setdefault(a_key, {})[a_day] = a_kind
    except Exception:
        att_kind_by_sid = {}

    records: List[Dict[str, Any]] = []
    seen_sids = set()
    for acc in accounts:
        sid = str(acc.get("studentId") or "").strip().upper()
        if _is_excluded_account(sid, acc):
            continue
        seen_sids.add(sid)
        evs = events_by_sid.get(sid, [])
        if not evs and acc.get("accessEnabled") is not False and not str(acc.get("accessUpdatedAt") or "").strip():
            continue
        intervals = build_student_intervals(evs, acc, now_utc=now)
        if not intervals and acc.get("accessEnabled") is not False:
            continue
        sub_dates = submitted_dates_by_sid.get(sid, set())
        last_d = max(sub_dates) if sub_dates else None
        eff_start = None
        if sd_mod and tracker_cfg:
            try:
                eff_start, _ = sd_mod._effective_tracker_start(acc, tracker_cfg)
            except Exception:
                eff_start = None
        records.append(
            _student_record_from_intervals(
                sid,
                acc,
                intervals,
                stats_by_id.get(sid, {}),
                last_tracker_date=last_d,
                today_ist=today_ist,
                submitted_dates=sub_dates,
                tracker_start_date=eff_start,
                range_start=range_start,
                range_end=range_end,
                attendance_by_day=att_kind_by_sid.get(sid, {}),
            )
        )

    return assemble_report_from_records(records, now_utc=now)


# ---------------------------------------------------------------------------
# PDF Rendering (PyMuPDF / fitz — crisp vector A4 Landscape multi-page PDF)
# ---------------------------------------------------------------------------

def _pdf_safe_text(value: Any) -> str:
    """Normalize Unicode punctuation to clean Latin-1/ASCII so Base14 Helvetica never drops glyphs."""
    s = str(value or "")
    replacements = {
        "\u2192": "->",
        "\u2190": "<-",
        "\u2014": "-",
        "\u2013": "-",
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2022": "*",
        "\u00b7": "|",
        "\u2026": "...",
        "\u00a0": " ",
    }
    for k, v in replacements.items():
        s = s.replace(k, v)
    return s.encode("latin-1", "replace").decode("latin-1")


def _wrap_pdf_lines(text: str, fontname: str, fontsize: float, max_width: float) -> List[str]:
    clean = _pdf_safe_text(text)
    paragraphs = clean.split("\n")
    out: List[str] = []
    for para in paragraphs:
        words = para.split()
        if not words:
            out.append("")
            continue
        current = ""
        for word in words:
            candidate = word if not current else f"{current} {word}"
            if fitz.get_text_length(candidate, fontname=fontname, fontsize=fontsize) <= max_width:
                current = candidate
            else:
                if current:
                    out.append(current)
                # Break extra-long uninterrupted tokens safely
                if fitz.get_text_length(word, fontname=fontname, fontsize=fontsize) <= max_width:
                    current = word
                else:
                    chunk = ""
                    for ch in word:
                        if fitz.get_text_length(chunk + ch, fontname=fontname, fontsize=fontsize) <= max_width:
                            chunk += ch
                        else:
                            if chunk:
                                out.append(chunk)
                            chunk = ch
                    current = chunk
        if current:
            out.append(current)
    return out or [""]


def render_access_history_pdf(
    report: Dict[str, Any],
    *,
    scope: str = "all",
    batch_filter: str = "",
    group_filter: str = "",
) -> bytes:
    """Render a clean, multi-page A4 Landscape PDF organized Batch-wise & Group-wise."""
    doc = fitz.open()
    page_w, page_h = 841.89, 595.28  # A4 Landscape
    margin_x = 28.0
    top_y = 28.0
    bottom_limit = page_h - 30.0
    usable_w = page_w - 2 * margin_x  # 785.89 pt

    # Palette (RGB 0..1)
    c_navy = (0.09, 0.18, 0.38)
    c_blue = (0.15, 0.39, 0.92)
    c_slate_dark = (0.12, 0.16, 0.23)
    c_slate = (0.35, 0.41, 0.49)
    c_border = (0.82, 0.85, 0.90)
    c_bg_alt = (0.975, 0.98, 0.99)
    c_bg_repeat = (1.0, 0.965, 0.93)
    c_rose = (0.82, 0.14, 0.24)
    c_rose_bg = (0.995, 0.94, 0.95)
    c_amber = (0.72, 0.33, 0.04)
    c_emerald = (0.04, 0.48, 0.32)
    c_emerald_bg = (0.93, 0.985, 0.96)
    c_group_bg = (0.93, 0.955, 0.995)
    c_header_bg = (0.94, 0.955, 0.975)
    c_white = (1.0, 1.0, 1.0)

    def _filter_rows(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        out = rows
        if batch_filter and batch_filter.lower() not in {"all", "all batches"}:
            out = [r for r in out if r.get("batch", "").lower() == batch_filter.strip().lower()]
        if group_filter and group_filter.lower() not in {"all", "all groups"}:
            out = [r for r in out if r.get("group", "").lower() == group_filter.strip().lower()]
        return out

    curr_off_rows = _filter_rows(list(report.get("currentlyOffStudents") or []))
    prev_off_rows = _filter_rows(list(report.get("previouslyOffStudents") or []))
    breakdown_rows = _filter_rows(list(report.get("batchGroupBreakdown") or []))

    norm_scope = (scope or "all").strip().lower()
    include_curr = norm_scope in {"all", "currently_off", "off"}
    include_prev = norm_scope in {"all", "previously_off", "past", "history"}

    page = doc.new_page(width=page_w, height=page_h)
    y = top_y

    def _new_page(section_banner: str = "") -> Tuple[Any, float]:
        nonlocal page
        page = doc.new_page(width=page_w, height=page_h)
        ny = top_y
        if section_banner:
            page.draw_rect(fitz.Rect(margin_x, ny, margin_x + usable_w, ny + 20), color=c_navy, fill=c_navy)
            page.insert_text(
                (margin_x + 10, ny + 13.5),
                _pdf_safe_text(section_banner),
                fontname="hebo",
                fontsize=9.5,
                color=c_white,
            )
            ny += 25
        return page, ny

    # --- Top Title Banner ---
    page.draw_rect(fitz.Rect(margin_x, y, margin_x + usable_w, y + 46), color=c_navy, fill=c_navy)
    page.insert_text(
        (margin_x + 14, y + 20),
        "UJJWAL PATHAK MENTORSHIP - STUDENT ACCESS BLOCK & HISTORY REPORT",
        fontname="hebo",
        fontsize=13.5,
        color=c_white,
    )
    subtitle_parts = [
        f"Generated: {report.get('generatedAtIst') or ''}",
        "Organized Batch-wise & Group-wise",
    ]
    if batch_filter:
        subtitle_parts.append(f"Batch: {batch_filter}")
    if group_filter:
        subtitle_parts.append(f"Group: {group_filter}")
    page.insert_text(
        (margin_x + 14, y + 36),
        _pdf_safe_text("  |  ".join(subtitle_parts)),
        fontname="helv",
        fontsize=8.8,
        color=(0.82, 0.88, 0.98),
    )
    y += 54

    # --- KPI Summary Strip ---
    repeat_curr = sum(1 for r in curr_off_rows if r.get("wasBlockedBefore"))
    first_curr = len(curr_off_rows) - repeat_curr
    ever_count = (len(curr_off_rows) if include_curr else 0) + (len(prev_off_rows) if include_prev else 0)
    total_inc = sum(
        int(r.get("timesBlocked") or 0)
        for r in ((curr_off_rows if include_curr else []) + (prev_off_rows if include_prev else []))
    )

    kpis = [
        ("CURRENTLY ACCESS OFF", str(len(curr_off_rows)), "Active blocked right now", c_rose, c_rose_bg),
        ("PEHLE BHI BAND THA (REPEAT)", str(repeat_curr), "Currently OFF + blocked earlier", c_amber, c_bg_repeat),
        ("1ST TIME OFF (CURRENT)", str(first_curr), "Blocked for the first time", c_blue, c_group_bg),
        ("PREVIOUSLY OFF (NOW ON)", str(len(prev_off_rows)), "Blocked earlier, now restored", c_emerald, c_emerald_bg),
        ("TOTAL BLOCK INCIDENTS", f"{total_inc} ({ever_count} std)", "Total OFF toggles recorded", c_slate_dark, c_bg_alt),
    ]
    gap = 8.0
    card_w = (usable_w - gap * (len(kpis) - 1)) / len(kpis)
    card_h = 46.0
    for idx, (lbl, val, sub, fg, bg) in enumerate(kpis):
        cx = margin_x + idx * (card_w + gap)
        rect = fitz.Rect(cx, y, cx + card_w, y + card_h)
        page.draw_rect(rect, color=c_border, fill=bg, width=0.6)
        page.insert_text((cx + 8, y + 12), lbl, fontname="hebo", fontsize=7.0, color=c_slate)
        page.insert_text((cx + 8, y + 29), _pdf_safe_text(val), fontname="hebo", fontsize=14.0, color=fg)
        page.insert_text((cx + 8, y + 40), _pdf_safe_text(sub), fontname="helv", fontsize=7.2, color=c_slate)
    y += card_h + 12

    # --- Batch x Group Summary Matrix ---
    if breakdown_rows:
        page.insert_text(
            (margin_x, y + 10),
            "BATCH-WISE & GROUP-WISE SUMMARY",
            fontname="hebo",
            fontsize=10.0,
            color=c_navy,
        )
        y += 15
        sum_cols = [
            ("Batch", 210.0),
            ("Group", 92.0),
            ("Currently OFF", 88.0),
            ("Repeat OFF (Pehle Bhi Band)", 128.0),
            ("1st Time OFF", 82.0),
            ("Earlier OFF (Now ON)", 92.0),
            ("Total Ever Blocked", usable_w - 692.0),
        ]
        # Header
        page.draw_rect(fitz.Rect(margin_x, y, margin_x + usable_w, y + 18), color=c_border, fill=c_header_bg, width=0.5)
        sx = margin_x
        for h_title, cw in sum_cols:
            page.insert_text((sx + 6, y + 12), h_title, fontname="hebo", fontsize=7.6, color=c_slate_dark)
            sx += cw
        y += 18

        for r_idx, brow in enumerate(breakdown_rows):
            if y + 16 > bottom_limit:
                page, y = _new_page("BATCH-WISE & GROUP-WISE SUMMARY (CONT.)")
            bg = c_white if r_idx % 2 == 0 else c_bg_alt
            page.draw_rect(fitz.Rect(margin_x, y, margin_x + usable_w, y + 16), color=c_border, fill=bg, width=0.4)
            vals = [
                (brow["batch"], "hebo", c_slate_dark),
                (brow["group"], "helv", c_slate_dark),
                (str(brow["currentlyOffCount"]), "hebo", c_rose if brow["currentlyOffCount"] else c_slate),
                (str(brow["currentlyOffRepeatCount"]), "hebo", c_amber if brow["currentlyOffRepeatCount"] else c_slate),
                (str(brow["currentlyOffFirstTimeCount"]), "helv", c_slate_dark),
                (str(brow["previouslyBlockedNowOnCount"]), "helv", c_emerald if brow["previouslyBlockedNowOnCount"] else c_slate),
                (f"{brow['totalEverBlockedCount']} ({brow['totalBlockIncidents']}x)", "hebo", c_slate_dark),
            ]
            sx = margin_x
            for (_, cw), (txt, fn, col) in zip(sum_cols, vals):
                page.insert_text((sx + 6, y + 11.2), _pdf_safe_text(txt), fontname=fn, fontsize=7.8, color=col)
                sx += cw
            y += 16
        y += 14

    # --- Student Detail Table Renderer (Batch-wise -> Group-wise) ---
    detail_cols = [
        ("#", 24.0),
        ("Student ID & Name", 132.0),
        ("Status & Earlier Block?", 122.0),
        ("Times & Days Blocked", 92.0),
        ("Current / Last Reason", 122.0),
        ("Complete Block Timeline (Kab Band -> Kab Khula -> Kitne Din -> Reason)", usable_w - 492.0),
    ]

    def _draw_detail_table_header(cur_page: Any, cur_y: float) -> float:
        cur_page.draw_rect(
            fitz.Rect(margin_x, cur_y, margin_x + usable_w, cur_y + 19),
            color=c_border,
            fill=c_header_bg,
            width=0.6,
        )
        cx = margin_x
        for title, cw in detail_cols:
            cur_page.insert_text(
                (cx + 5, cur_y + 12.5),
                _pdf_safe_text(title),
                fontname="hebo",
                fontsize=7.3,
                color=c_slate_dark,
            )
            cx += cw
        return cur_y + 19

    def _render_section(
        section_title: str,
        section_subtitle: str,
        rows: List[Dict[str, Any]],
        empty_msg: str,
        accent_color: Tuple[float, float, float],
    ) -> None:
        nonlocal page, y
        if y + 75 > bottom_limit:
            page, y = _new_page()

        # Section Banner
        page.draw_rect(fitz.Rect(margin_x, y, margin_x + usable_w, y + 26), color=accent_color, fill=accent_color)
        page.insert_text(
            (margin_x + 10, y + 12),
            _pdf_safe_text(section_title),
            fontname="hebo",
            fontsize=10.2,
            color=c_white,
        )
        page.insert_text(
            (margin_x + 10, y + 22),
            _pdf_safe_text(section_subtitle),
            fontname="helv",
            fontsize=7.6,
            color=(0.93, 0.96, 1.0),
        )
        y += 30

        if not rows:
            page.draw_rect(fitz.Rect(margin_x, y, margin_x + usable_w, y + 24), color=c_border, fill=c_bg_alt, width=0.5)
            page.insert_text((margin_x + 10, y + 15), _pdf_safe_text(empty_msg), fontname="helv", fontsize=8.5, color=c_slate)
            y += 32
            return

        # Group rows by Batch -> Group
        by_batch: Dict[str, Dict[str, List[Dict[str, Any]]]] = {}
        for r in rows:
            by_batch.setdefault(r["batch"], {}).setdefault(r["group"], []).append(r)

        sorted_batches = sorted(by_batch.keys(), key=_batch_sort_key)
        serial = 0

        for batch_name in sorted_batches:
            groups_dict = by_batch[batch_name]
            batch_total = sum(len(v) for v in groups_dict.values())
            batch_repeats = sum(
                1
                for v in groups_dict.values()
                for s in v
                if (s.get("wasBlockedBefore") if s.get("currentlyOff") else int(s.get("timesBlocked") or 0) > 1)
            )

            if y + 58 > bottom_limit:
                page, y = _new_page(f"{section_title} (CONT.)")

            # Batch Header Bar
            page.draw_rect(fitz.Rect(margin_x, y, margin_x + usable_w, y + 20), color=c_navy, fill=c_navy)
            batch_hdr = (
                f"BATCH: {batch_name}   |   Students: {batch_total}"
                + (f"   |   Multiple Blocks (Repeat): {batch_repeats}" if batch_repeats else "")
            )
            page.insert_text((margin_x + 8, y + 13.5), _pdf_safe_text(batch_hdr), fontname="hebo", fontsize=8.8, color=c_white)
            y += 20

            sorted_groups = sorted(groups_dict.keys(), key=_group_sort_key)
            for group_name in sorted_groups:
                g_rows = groups_dict[group_name]
                g_repeats = sum(
                    1
                    for s in g_rows
                    if (s.get("wasBlockedBefore") if s.get("currentlyOff") else int(s.get("timesBlocked") or 0) > 1)
                )

                if y + 48 > bottom_limit:
                    page, y = _new_page(f"{section_title} - {batch_name}")

                # Group Subheader Bar
                page.draw_rect(fitz.Rect(margin_x, y, margin_x + usable_w, y + 17), color=c_border, fill=c_group_bg, width=0.5)
                grp_hdr = (
                    f"{batch_name}  ->  {group_name}   ({len(g_rows)} student{'s' if len(g_rows) != 1 else ''}"
                    + (f", {g_repeats} repeat (>1x)" if g_repeats else "")
                    + ")"
                )
                page.insert_text((margin_x + 8, y + 11.8), _pdf_safe_text(grp_hdr), fontname="hebo", fontsize=8.0, color=c_navy)
                y += 17
                y = _draw_detail_table_header(page, y)

                for idx_in_grp, s in enumerate(g_rows):
                    serial += 1
                    is_off = bool(s.get("currentlyOff"))
                    was_before = bool(s.get("wasBlockedBefore"))
                    times = int(s.get("timesBlocked") or 0)
                    prev_cnt = int(s.get("previousBlocksCount") or 0)

                    # Prepare multi-line content per column
                    c1_lines = [str(serial)]
                    c2_lines = [s["studentId"]] + _wrap_pdf_lines(s["name"], "helv", 7.6, detail_cols[1][1] - 10)

                    if is_off:
                        status_top = "ACCESS OFF"
                        earlier_line = (
                            f"Pehle Band: YES ({prev_cnt}x)"
                            if was_before
                            else "Pehle Band: NO (1st Time)"
                        )
                    else:
                        status_top = "NOW ON (Restored)"
                        earlier_line = f"Pehle Band: YES ({times}x)"
                    c3_lines = [status_top, earlier_line]

                    c4_lines = [
                        f"{times} time{'s' if times != 1 else ''} blocked",
                        f"Total: {s['totalDaysBlocked']}d ({s['totalDurationLabel']})",
                    ]
                    if is_off and was_before:
                        c4_lines.append(f"Past: {s['previousDurationLabel']} | Now: {s['currentBlockLabel']}")
                    elif is_off:
                        c4_lines.append(f"Current: {s['currentBlockLabel']}")

                    reason_txt = s.get("accessReason") or s.get("lastReason") or "-"
                    c5_lines = _wrap_pdf_lines(reason_txt, "helv", 7.4, detail_cols[4][1] - 10)
                    last_trk_lbl = s.get("lastTrackerLabel") or "Never"
                    days_ago_lbl = s.get("daysSinceLastTrackerLabel") or "Never"
                    trk_line = (
                        "Last Tracker: Never"
                        if last_trk_lbl == "Never"
                        else f"Last Tracker: {last_trk_lbl} ({days_ago_lbl})"
                    )
                    c5_lines.extend(_wrap_pdf_lines(trk_line, "helv", 6.9, detail_cols[4][1] - 10))

                    timeline_raw_lines: List[str] = []
                    for iv in s.get("intervals") or []:
                        tag = f"#{iv['index']}: {iv['offAtShort']} -> {iv['onAtShort']} [{iv['durationLabel']}]"
                        iv_reason = str(iv.get("reason") or "").strip()
                        if iv_reason and iv_reason != "-":
                            tag += f" ({iv_reason})"
                        timeline_raw_lines.extend(
                            _wrap_pdf_lines(tag, "helv", 7.2, detail_cols[5][1] - 10)
                        )
                    if not timeline_raw_lines:
                        timeline_raw_lines = ["-"]

                    recent_days = s.get("recentTrackerDays") or []
                    strip_extra_h = 22.0 if recent_days else 0.0
                    all_col_lines = [c1_lines, c2_lines, c3_lines, c4_lines, c5_lines, timeline_raw_lines]
                    line_h = 9.8
                    max_lines = max(len(cl) for cl in all_col_lines)
                    c2_needed_h = len(c2_lines) * line_h + strip_extra_h + 7.0
                    row_h = max(22.0, max_lines * line_h + 7.0, c2_needed_h)

                    if y + row_h > bottom_limit:
                        page, y = _new_page(f"{section_title} - {batch_name} ({group_name})")
                        y = _draw_detail_table_header(page, y)

                    row_bg = (
                        c_bg_repeat
                        if (is_off and was_before)
                        else (c_white if idx_in_grp % 2 == 0 else c_bg_alt)
                    )
                    page.draw_rect(
                        fitz.Rect(margin_x, y, margin_x + usable_w, y + row_h),
                        color=c_border,
                        fill=row_bg,
                        width=0.45,
                    )

                    # Vertical column dividers + text
                    cx = margin_x
                    for col_i, (_, cw) in enumerate(detail_cols):
                        if col_i > 0:
                            page.draw_line((cx, y), (cx, y + row_h), color=c_border, width=0.35)
                        lines = all_col_lines[col_i]
                        for l_i, line_str in enumerate(lines):
                            ty = y + 10.5 + l_i * line_h
                            fn = "helv"
                            fg = c_slate_dark
                            fsize = 7.4
                            if col_i == 0:
                                fn = "hebo"
                                fg = c_slate
                            elif col_i == 1 and l_i == 0:
                                fn = "hebo"
                                fg = c_navy
                                fsize = 7.8
                            elif col_i == 2:
                                if l_i == 0:
                                    fn = "hebo"
                                    fg = c_rose if is_off else c_emerald
                                elif l_i == 1:
                                    fn = "hebo" if was_before else "helv"
                                    fg = c_amber if (is_off and was_before) else (c_navy if was_before else c_slate)
                            elif col_i == 3 and l_i == 0:
                                fn = "hebo"
                                fg = c_amber if times > 1 else c_slate_dark
                            elif col_i == 5:
                                fsize = 7.2
                                if "STILL OFF" in line_str:
                                    fn = "hebo"
                                    fg = c_rose
                            page.insert_text(
                                (cx + 5, ty),
                                _pdf_safe_text(line_str),
                                fontname=fn,
                                fontsize=fsize,
                                color=fg,
                            )
                        if col_i == 1 and recent_days:
                            strip_y0 = y + 6.0 + len(lines) * line_h
                            box_sz = 8.4
                            box_gap = 1.0
                            for d_idx, d_item in enumerate(recent_days[:20]):
                                r_idx = d_idx // 10
                                c_idx = d_idx % 10
                                bx = cx + 5 + c_idx * (box_sz + box_gap)
                                by = strip_y0 + r_idx * (box_sz + 1.5)
                                is_sub = bool(d_item.get("submitted"))
                                b_fill = (0.86, 0.97, 0.90) if is_sub else (0.99, 0.89, 0.90)
                                b_fg = (0.04, 0.45, 0.25) if is_sub else (0.78, 0.12, 0.22)
                                page.draw_rect(
                                    fitz.Rect(bx, by, bx + box_sz, by + box_sz),
                                    color=b_fg,
                                    fill=b_fill,
                                    width=0.3,
                                )
                                day_txt = str(d_item.get("day") or "")
                                page.insert_text(
                                    (bx + (1.2 if len(day_txt) > 1 else 2.5), by + 6.3),
                                    day_txt,
                                    fontname="hebo",
                                    fontsize=5.2,
                                    color=b_fg,
                                )
                        cx += cw

                    y += row_h
                y += 8
            y += 6

    if include_curr:
        _render_section(
            f"PART 1 - CURRENTLY ACCESS OFF STUDENTS ({len(curr_off_rows)}) - BATCH-WISE & GROUP-WISE",
            "Students whose app login is currently OFF, showing whether they were blocked earlier, total block count, days off, and full timeline.",
            curr_off_rows,
            "No students currently have Access OFF for the selected filter.",
            c_rose,
        )

    if include_prev:
        y += 6
        _render_section(
            f"PART 2 - PREVIOUSLY BLOCKED STUDENTS WHOSE ACCESS IS NOW ON ({len(prev_off_rows)}) - BATCH-WISE & GROUP-WISE",
            "Students whose access is currently ON, but whose access was turned OFF in the past (full historical dates, counts & durations).",
            prev_off_rows,
            "No previously-blocked (now ON) students found for the selected filter.",
            c_emerald,
        )

    # --- Add page footers ("Page X of Y") ---
    total_pages = len(doc)
    for idx in range(total_pages):
        p = doc[idx]
        p.draw_line((margin_x, page_h - 22), (margin_x + usable_w, page_h - 22), color=c_border, width=0.5)
        p.insert_text(
            (margin_x, page_h - 11),
            "Ujjwal Pathak Mentorship Program  |  Student Access Block & History Audit (Batch-wise & Group-wise)",
            fontname="helv",
            fontsize=7.3,
            color=c_slate,
        )
        page_lbl = f"Page {idx + 1} of {total_pages}"
        lbl_w = fitz.get_text_length(page_lbl, fontname="hebo", fontsize=7.5)
        p.insert_text(
            (margin_x + usable_w - lbl_w, page_h - 11),
            page_lbl,
            fontname="hebo",
            fontsize=7.5,
            color=c_navy,
        )

    pdf_bytes = doc.tobytes(garbage=3, deflate=True)
    doc.close()
    return pdf_bytes


# ---------------------------------------------------------------------------
# Best-effort Tracker Google Sheet Snapshot ("AccessHistoryLog" tab)
# ---------------------------------------------------------------------------

def _sync_report_to_sheet_blocking(report: Dict[str, Any], sheet_id: str, token: str) -> bool:
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    base_url = f"https://sheets.googleapis.com/v4/spreadsheets/{sheet_id}"
    meta = requests.get(f"{base_url}?fields=sheets.properties.title", headers=headers, timeout=15)
    if meta.status_code >= 400:
        return False
    titles = {
        str(((s or {}).get("properties") or {}).get("title") or "")
        for s in (meta.json().get("sheets") or [])
    }
    if ACCESS_HISTORY_SHEET_TAB not in titles:
        add_resp = requests.post(
            f"{base_url}:batchUpdate",
            headers=headers,
            data=json.dumps({
                "requests": [{"addSheet": {"properties": {"title": ACCESS_HISTORY_SHEET_TAB}}}]
            }),
            timeout=15,
        )
        if add_resp.status_code >= 400:
            return False

    encoded_tab = urllib.parse.quote(f"{ACCESS_HISTORY_SHEET_TAB}!A1:P5000", safe="!:")
    requests.post(f"{base_url}/values/{encoded_tab}:clear", headers=headers, data="{}", timeout=15)

    rows: List[List[str]] = [[
        "Section",
        "Batch",
        "Group",
        "Student ID",
        "Student Name",
        "Current Status",
        "Blocked Earlier?",
        "Previous Blocks Count",
        "Total Times Blocked",
        "Current Block Duration",
        "Total Days Blocked",
        "Total Duration Label",
        "Current / Last Reason",
        "Blocked Since (IST)",
        "Last Restored (IST)",
        "Intervals JSON",
    ]]

    for r in report.get("allEverBlockedStudents") or []:
        rows.append([
            "CURRENTLY_OFF" if r.get("currentlyOff") else "PREVIOUSLY_OFF_NOW_ON",
            str(r.get("batch") or ""),
            str(r.get("group") or ""),
            str(r.get("studentId") or ""),
            str(r.get("name") or ""),
            str(r.get("statusLabel") or ""),
            "YES" if r.get("wasBlockedBefore") else "NO",
            str(r.get("previousBlocksCount") or 0),
            str(r.get("timesBlocked") or 0),
            str(r.get("currentBlockLabel") or ""),
            str(r.get("totalDaysBlocked") or 0),
            str(r.get("totalDurationLabel") or ""),
            str(r.get("accessReason") or r.get("lastReason") or ""),
            str(r.get("blockedSinceIst") or ""),
            str(r.get("lastRestoredIst") or ""),
            json.dumps(r.get("intervals") or [], ensure_ascii=False),
        ])

    put_range = urllib.parse.quote(f"{ACCESS_HISTORY_SHEET_TAB}!A1", safe="!:")
    put_resp = requests.put(
        f"{base_url}/values/{put_range}?valueInputOption=RAW",
        headers=headers,
        data=json.dumps({"majorDimension": "ROWS", "values": rows}),
        timeout=20,
    )
    return put_resp.status_code < 400


async def sync_access_history_to_tracker_sheet(
    db,
    report: Optional[Dict[str, Any]] = None,
) -> bool:
    """Best-effort mirror of the access-history table to `AccessHistoryLog` in Tracker Sheet."""
    if os.environ.get("DB_NAME") in {"test_db", "pytest"}:
        return False
    sheet_id = os.environ.get(
        "TRACKER_SHEET_ID",
        "1oYYodP_XcbJOjrP5c4PirQDCnl54NFyPUbf7lwM1Ycc",
    ).strip()
    if not sheet_id:
        return False
    try:
        from routers.notes_inbox import _google_token

        token = await asyncio.to_thread(_google_token)
    except Exception:
        return False
    try:
        data = report or await build_access_history_report(db)
        return await asyncio.to_thread(_sync_report_to_sheet_blocking, data, sheet_id, token)
    except Exception as exc:  # noqa: BLE001
        logger.warning("access history sheet snapshot skipped: %s", exc)
        return False
