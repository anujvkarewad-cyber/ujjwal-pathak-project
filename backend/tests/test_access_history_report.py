"""Tests for Batch-wise & Group-wise Student Access Block & History Report + PDF."""
import asyncio
from datetime import datetime, timedelta, timezone

import pymupdf as fitz

from db import DASHBOARD_STUDENTS, STUDENT_ACCESS_EVENTS, STUDENT_ACCOUNTS, get_db


def _run(coro):
    return asyncio.run(coro)


def test_access_history_json_and_pdf_report(client, mentor_headers):
    db = get_db()
    now = datetime(2026, 11, 30, 4, 0, tzinfo=timezone.utc)
    sids = ["AHR0101", "AHR0102", "AHR0103", "AHR0104", "AHR0105"]

    async def seed():
        await db[STUDENT_ACCOUNTS].delete_many({"studentId": {"$in": sids}})
        await db[STUDENT_ACCESS_EVENTS].delete_many({"studentId": {"$in": sids}})

        await db[STUDENT_ACCOUNTS].insert_many([
            {
                # Currently OFF AND blocked twice earlier (Repeat)
                "studentId": "AHR0101",
                "studentName": "Repeat Blocked Student",
                "batch": "Before Result Batch 1",
                "group": "1",
                "accessEnabled": False,
                "accessReason": "Daily tracker not submitted",
                "accessUpdatedAt": (now - timedelta(hours=2)).isoformat(),
            },
            {
                # Currently OFF for the first time
                "studentId": "AHR0102",
                "studentName": "First Time Blocked Student",
                "batch": "Before Result Batch 1",
                "group": "Group 1",
                "accessEnabled": False,
                "accessReason": "Daily tracker not submitted",
                "accessUpdatedAt": (now - timedelta(hours=1)).isoformat(),
            },
            {
                # Currently ON, but was blocked for 3 days earlier
                "studentId": "AHR0103",
                "studentName": "Restored Earlier Student",
                "batch": "After Result Batch 1",
                "group": "2",
                "accessEnabled": True,
                "accessReason": "",
                "accessUpdatedAt": (now - timedelta(days=2)).isoformat(),
            },
            {
                # Legacy block prior to Oct 15 restored after logging began
                "studentId": "AHR0104",
                "studentName": "Legacy Restored Student",
                "batch": "After Result Batch 1",
                "group": "Both",
                "accessEnabled": True,
                "accessReason": "",
                "accessUpdatedAt": (now - timedelta(days=20)).isoformat(),
            },
            {
                # Clean student never blocked
                "studentId": "AHR0105",
                "studentName": "Never Blocked Student",
                "batch": "Before Result Batch 1",
                "group": "Group 1",
                "accessEnabled": True,
            },
        ])

        await db[STUDENT_ACCESS_EVENTS].insert_many([
            # AHR0101: 2 past blocks + 1 open block = 3x
            {"studentId": "AHR0101", "enabled": False, "at": (now - timedelta(days=15)).isoformat(), "reason": "Missed tracker"},
            {"studentId": "AHR0101", "enabled": True, "at": (now - timedelta(days=12)).isoformat(), "reason": ""},
            {"studentId": "AHR0101", "enabled": False, "at": (now - timedelta(days=6)).isoformat(), "reason": "Test skipped"},
            {"studentId": "AHR0101", "enabled": True, "at": (now - timedelta(days=4)).isoformat(), "reason": ""},
            {"studentId": "AHR0101", "enabled": False, "at": (now - timedelta(hours=2)).isoformat(), "reason": "Daily tracker not submitted"},
            # AHR0102: 1st time open block
            {"studentId": "AHR0102", "enabled": False, "at": (now - timedelta(hours=1)).isoformat(), "reason": "Daily tracker not submitted"},
            # AHR0103: 1 closed block (3 days)
            {"studentId": "AHR0103", "enabled": False, "at": (now - timedelta(days=5)).isoformat(), "reason": "No study log"},
            {"studentId": "AHR0103", "enabled": True, "at": (now - timedelta(days=2)).isoformat(), "reason": ""},
            # AHR0104: leading ON event only
            {"studentId": "AHR0104", "enabled": True, "at": (now - timedelta(days=20)).isoformat(), "reason": ""},
        ])

    _run(seed())
    try:
        unauth = client.get("/api/student-dashboard/students/access-history")
        assert unauth.status_code in (401, 403)

        res = client.get("/api/student-dashboard/students/access-history", headers=mentor_headers)
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["ok"] is True

        curr_by_id = {r["studentId"]: r for r in body["currentlyOffStudents"]}
        prev_by_id = {r["studentId"]: r for r in body["previouslyOffStudents"]}

        assert "AHR0105" not in curr_by_id and "AHR0105" not in prev_by_id

        r101 = curr_by_id["AHR0101"]
        assert r101["batch"] == "Before Result Batch 1"
        assert r101["group"] == "Group 1"
        assert r101["wasBlockedBefore"] is True
        assert r101["previousBlocksCount"] == 2
        assert r101["timesBlocked"] == 3
        assert len(r101["intervals"]) == 3
        assert r101["intervals"][-1]["active"] is True

        r102 = curr_by_id["AHR0102"]
        assert r102["group"] == "Group 1"
        assert r102["wasBlockedBefore"] is False
        assert r102["timesBlocked"] == 1

        r103 = prev_by_id["AHR0103"]
        assert r103["group"] == "Group 2"
        assert r103["currentlyOff"] is False
        assert r103["timesBlocked"] == 1
        assert r103["totalDaysBlocked"] == 3.0

        r104 = prev_by_id["AHR0104"]
        assert r104["group"] == "Both Groups"
        assert r104["timesBlocked"] == 1
        assert r104["intervals"][0]["legacyStart"] is True

        # Enriched /students/access-off backward-compatible endpoint
        off_res = client.get("/api/student-dashboard/students/access-off", headers=mentor_headers)
        assert off_res.status_code == 200
        off_map = {s["studentId"]: s for s in off_res.json()["students"]}
        assert off_map["AHR0101"]["wasBlockedBefore"] is True
        assert off_map["AHR0101"]["timesBlocked"] == 3

        # PDF generation endpoint
        pdf_res = client.get(
            "/api/student-dashboard/students/access-history.pdf?scope=all",
            headers=mentor_headers,
        )
        assert pdf_res.status_code == 200
        assert pdf_res.headers["content-type"].startswith("application/pdf")
        assert pdf_res.content.startswith(b"%PDF-")

        doc = fitz.open(stream=pdf_res.content, filetype="pdf")
        full_text = "\n".join(page.get_text() for page in doc)
        doc.close()
        assert "AHR0101" in full_text
        assert "Repeat Blocked Student" in full_text
        assert "Pehle Band: YES (2x)" in full_text
        assert "AHR0102" in full_text
        assert "Pehle Band: NO (1st Time)" in full_text
        assert "AHR0103" in full_text
        assert "Before Result Batch 1" in full_text
        assert "After Result Batch 1" in full_text
    finally:
        async def cleanup():
            await db[STUDENT_ACCOUNTS].delete_many({"studentId": {"$in": sids}})
            await db[STUDENT_ACCESS_EVENTS].delete_many({"studentId": {"$in": sids}})
        _run(cleanup())


def test_access_range_and_join_date_bound_submission_strip(client, mentor_headers):
    """from/to range + join-date bounding for strip and not-submitted counts.

    Regression: the history report probed non-existent tracker-start helpers,
    so every student got a full 20-day strip even if they joined days ago,
    and there was no way to ask 'how many days did they not submit in X→Y'.
    """
    from datetime import date as date_cls

    from routers.access_history_report import IST

    db = get_db()
    now = datetime.now(timezone.utc)
    today = now.astimezone(IST).date()
    joined = today - timedelta(days=5)          # tracker start = joined + 1
    start = joined + timedelta(days=1)
    submitted_day = today - timedelta(days=2)   # >= start, inside default range
    sid = "AHR0106"

    async def seed():
        await db[STUDENT_ACCOUNTS].delete_many({"studentId": sid})
        await db[STUDENT_ACCESS_EVENTS].delete_many({"studentId": sid})
        await db[DASHBOARD_STUDENTS].delete_many({"studentId": sid})
        await db[STUDENT_ACCOUNTS].insert_one({
            "studentId": sid,
            "studentName": "Range Join Student",
            "batch": "Before Result Batch 1",
            "group": "Group 1",
            "joinedOn": joined.isoformat(),
            "accessEnabled": False,
            "accessReason": "Daily tracker not submitted",
            "accessUpdatedAt": (now - timedelta(hours=1)).isoformat(),
        })
        await db[STUDENT_ACCESS_EVENTS].insert_one({
            "studentId": sid,
            "enabled": False,
            "at": (now - timedelta(hours=1)).isoformat(),
            "reason": "Daily tracker not submitted",
        })
        await db[DASHBOARD_STUDENTS].insert_one({
            "studentId": sid,
            "studyLog": [{"date": submitted_day.isoformat(), "hours": 3}],
        })

    _run(seed())

    # Default window = last 20 days, but the strip must start at tracker start.
    res = client.get("/api/student-dashboard/students/access-history", headers=mentor_headers)
    assert res.status_code == 200, res.text
    rec = next(
        (r for r in res.json()["currentlyOffStudents"] if r["studentId"] == sid),
        None,
    )
    assert rec is not None, "seeded student missing from history report"
    strip_dates = [d["date"] for d in rec["recentTrackerDays"]]
    expected_dates = [
        (start + timedelta(days=i)).isoformat()
        for i in range((today - start).days + 1)
    ]
    assert strip_dates == expected_dates, (
        "strip must only cover tracker start → today (join-bounded), not 20 days"
    )
    assert rec["expectedDays"] == len(expected_dates)
    assert rec["submittedDays"] == 1
    assert rec["notSubmittedDays"] == rec["expectedDays"] - 1

    # Explicit mentor-chosen range, still bounded by the join date.
    rng_from = today - timedelta(days=9)
    res2 = client.get(
        "/api/student-dashboard/students/access-history",
        params={"from": rng_from.isoformat(), "to": today.isoformat()},
        headers=mentor_headers,
    )
    assert res2.status_code == 200, res2.text
    rec2 = next(
        (r for r in res2.json()["currentlyOffStudents"] if r["studentId"] == sid), None
    )
    assert rec2["rangeFrom"] == rng_from.isoformat()
    assert rec2["rangeTo"] == today.isoformat()
    assert rec2["expectedDays"] == (today - start).days + 1  # join-bounded, not10
    assert rec2["notSubmittedDays"] == rec2["expectedDays"] - rec2["submittedDays"]

    # The access-off fallback endpoint exposes the same range fields.
    off = client.get(
        "/api/student-dashboard/students/access-off",
        params={"from": rng_from.isoformat(), "to": today.isoformat()},
        headers=mentor_headers,
    )
    assert off.status_code == 200, off.text
    off_rec = next(
        (s for s in off.json()["students"] if s["studentId"] == sid), None
    )
    assert off_rec is not None
    assert off_rec["expectedDays"] == rec2["expectedDays"]
    assert off_rec["notSubmittedDays"] == rec2["notSubmittedDays"]
    assert len(off_rec["recentTrackerDays"]) == rec2["expectedDays"]

    # Invalid ranges are rejected, not silently clamped.
    bad = client.get(
        "/api/student-dashboard/students/access-history",
        params={"from": today.isoformat(), "to": (today - timedelta(days=3)).isoformat()},
        headers=mentor_headers,
    )
    assert bad.status_code == 400
    too_wide = client.get(
        "/api/student-dashboard/students/access-history",
        params={"from": (today - timedelta(days=120)).isoformat(), "to": today.isoformat()},
        headers=mentor_headers,
    )
    assert too_wide.status_code == 400


def test_access_strip_shows_leave_and_absent_and_excuses_them(client, mentor_headers):
    """Strip dots distinguish leave/absent; both are excused from not-submitted."""
    from routers import attendance as attendance_lib
    from routers.access_history_report import IST

    db = get_db()
    now = datetime.now(timezone.utc)
    today = now.astimezone(IST).date()
    joined = today - timedelta(days=5)
    start = joined + timedelta(days=1)          # tracker start = joined + 1
    submitted_day = today - timedelta(days=2)
    leave_day = today - timedelta(days=3)
    absent_day = today - timedelta(days=1)
    sid = "AHR0107"

    async def seed():
        await db[STUDENT_ACCOUNTS].delete_many({"studentId": sid})
        await db[STUDENT_ACCESS_EVENTS].delete_many({"studentId": sid})
        await db[DASHBOARD_STUDENTS].delete_many({"studentId": sid})
        await db[STUDENT_ACCOUNTS].insert_one({
            "studentId": sid,
            "studentName": "Leave Absent Student",
            "batch": "Before Result Batch 1",
            "group": "Group 1",
            "joinedOn": joined.isoformat(),
            "accessEnabled": False,
            "accessReason": "Daily tracker not submitted",
            "accessUpdatedAt": (now - timedelta(hours=1)).isoformat(),
        })
        await db[STUDENT_ACCESS_EVENTS].insert_one({
            "studentId": sid,
            "enabled": False,
            "at": (now - timedelta(hours=1)).isoformat(),
            "reason": "Daily tracker not submitted",
        })
        await db[DASHBOARD_STUDENTS].insert_one({
            "studentId": sid,
            "studyLog": [{"date": submitted_day.isoformat(), "hours": 3}],
        })

    _run(seed())
    _run(attendance_lib.request_leave(db, sid, leave_day, leave_day, "Family function"))
    _run(attendance_lib.mark_absent(db, sid, absent_day, "No show"))

    res = client.get("/api/student-dashboard/students/access-history", headers=mentor_headers)
    assert res.status_code == 200, res.text
    rec = next(
        (r for r in res.json()["currentlyOffStudents"] if r["studentId"] == sid), None
    )
    assert rec is not None

    by_date = {d["date"]: d for d in rec["recentTrackerDays"]}
    assert by_date[submitted_day.isoformat()]["status"] == "submitted"
    assert by_date[leave_day.isoformat()]["status"] == "leave"
    assert by_date[leave_day.isoformat()]["submitted"] is False
    assert by_date[absent_day.isoformat()]["status"] == "absent"

    assert rec["leaveDays"] == 1
    assert rec["absentDays"] == 1
    assert rec["submittedDays"] == 1
    assert rec["expectedDays"] == (today - start).days + 1
    # Leave + absent are excused: only the remaining days count as not submitted.
    assert rec["notSubmittedDays"] == rec["expectedDays"] - 1 - 1 - 1

    off = client.get("/api/student-dashboard/students/access-off", headers=mentor_headers)
    assert off.status_code == 200, off.text
    off_rec = next((s for s in off.json()["students"] if s["studentId"] == sid), None)
    assert off_rec is not None
    assert off_rec["leaveDays"] == 1
    assert off_rec["absentDays"] == 1
    assert off_rec["notSubmittedDays"] == rec["notSubmittedDays"]


def test_access_snapshot_log_records_who_was_off(client, mentor_headers):
    """Daily 'who was OFF' note: manual capture, auto-refresh on toggle, range GET."""
    from db import ACCESS_SNAPSHOTS
    from routers.access_history_report import IST

    db = get_db()
    now = datetime.now(timezone.utc)
    today = now.astimezone(IST).date()
    sid = "AHR0108"

    async def seed():
        await db[STUDENT_ACCOUNTS].delete_many({"studentId": sid})
        await db[STUDENT_ACCESS_EVENTS].delete_many({"studentId": sid})
        await db[ACCESS_SNAPSHOTS].delete_many({})
        await db[STUDENT_ACCOUNTS].insert_one({
            "studentId": sid,
            "studentName": "Snapshot Student",
            "batch": "Before Result Batch 1",
            "group": "Group 1",
            "accessEnabled": False,
            "accessReason": "Daily tracker not submitted",
            "accessUpdatedAt": (now - timedelta(hours=1)).isoformat(),
        })

    _run(seed())

    # Manual capture notes the current OFF roster for today.
    cap = client.post(
        "/api/student-dashboard/students/access-snapshots", headers=mentor_headers
    )
    assert cap.status_code == 200, cap.text
    snap = cap.json()["snapshot"]
    assert snap["date"] == today.isoformat()
    assert snap["count"] == len(snap["students"]) >= 1
    note_entry = next(s for s in snap["students"] if s["studentId"] == sid)
    assert note_entry["name"] == "Snapshot Student"
    assert note_entry["reason"] == "Daily tracker not submitted"

    # Turning the student ON auto-refreshes today's note (they drop off it).
    on = client.post(
        f"/api/student-dashboard/students/{sid}/access",
        headers=mentor_headers,
        json={"enabled": True, "reason": ""},
    )
    assert on.status_code == 200, on.text
    assert on.json()["accessChanged"] is True

    lst = client.get(
        "/api/student-dashboard/students/access-snapshots",
        params={"from": today.isoformat(), "to": today.isoformat()},
        headers=mentor_headers,
    )
    assert lst.status_code == 200, lst.text
    rows = lst.json()["snapshots"]
    assert len(rows) == 1, "one note per day — toggle must update, not duplicate"
    assert rows[0]["date"] == today.isoformat()
    assert rows[0]["capturedAt"]
    assert all(s["studentId"] != sid for s in rows[0]["students"]), (
        "restored student must drop off today's OFF note"
    )

    # Unauthenticated access is rejected.
    assert client.get("/api/student-dashboard/students/access-snapshots").status_code in (401, 403)


def test_bulk_on_all_restores_every_off_student(client, mentor_headers):
    """'ON ALL' button: every OFF student flips ON together, today's snapshot
    keeps the pre-flip OFF list, and repeat calls are a no-op."""
    from db import ACCESS_SNAPSHOTS
    from routers.access_history_report import IST

    db = get_db()
    now = datetime.now(timezone.utc)
    today = now.astimezone(IST).date()
    sids = ["AHR0111", "AHR0112"]

    async def seed():
        await db[STUDENT_ACCOUNTS].delete_many({"studentId": {"$in": sids}})
        await db[STUDENT_ACCESS_EVENTS].delete_many({"studentId": {"$in": sids}})
        await db[ACCESS_SNAPSHOTS].delete_many({})
        await db[STUDENT_ACCOUNTS].insert_many([
            {
                "studentId": "AHR0111",
                "studentName": "Bulk Restore One",
                "batch": "Before Result Batch 1",
                "group": "Group 1",
                "accessEnabled": False,
                "accessReason": "Daily tracker not submitted",
                "accessUpdatedAt": (now - timedelta(hours=5)).isoformat(),
            },
            {
                "studentId": "AHR0112",
                "studentName": "Bulk Restore Two",
                "batch": "Before Result Batch 2",
                "group": "Group 2",
                "accessEnabled": False,
                "accessReason": "Performance dip",
                "accessUpdatedAt": (now - timedelta(hours=3)).isoformat(),
            },
        ])

    _run(seed())

    # One click restores everyone currently OFF.
    resp = client.post(
        "/api/student-dashboard/students/access-on-all", headers=mentor_headers
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["ok"] is True
    assert data["enabled"] == 2
    assert set(data["studentIds"]) == set(sids)
    assert data["snapshotDate"] == today.isoformat()

    async def verify():
        # Everyone ON, reasons cleared.
        async for acc in db[STUDENT_ACCOUNTS].find({"studentId": {"$in": sids}}):
            assert acc.get("accessEnabled") is True, acc["studentId"]
            assert acc.get("accessReason") == ""
        # Today's note was captured BEFORE the flip — it still lists who was off.
        snap = await db[ACCESS_SNAPSHOTS].find_one({"date": today.isoformat()})
        assert snap and snap["count"] == 2, "pre-flip OFF list must be preserved"
        assert {s["studentId"] for s in snap["students"]} == set(sids)
        # Lockout timeline got one ON event per student.
        events = await db[STUDENT_ACCESS_EVENTS].find(
            {"studentId": {"$in": sids}, "enabled": True}
        ).to_list(length=10)
        assert {e["studentId"] for e in events} == set(sids)

    _run(verify())

    # Repeat click = no-op, and it must NOT wipe the preserved note.
    again = client.post(
        "/api/student-dashboard/students/access-on-all", headers=mentor_headers
    )
    assert again.status_code == 200, again.text
    assert again.json()["enabled"] == 0
    snap2 = _run(db[ACCESS_SNAPSHOTS].find_one({"date": today.isoformat()}))
    assert snap2 and snap2["count"] == 2

    # Unauthenticated access is rejected.
    assert (
        client.post("/api/student-dashboard/students/access-on-all").status_code
        in (401, 403)
    )

    async def cleanup():
        await db[STUDENT_ACCOUNTS].delete_many({"studentId": {"$in": sids}})
        await db[STUDENT_ACCESS_EVENTS].delete_many({"studentId": {"$in": sids}})

    _run(cleanup())
