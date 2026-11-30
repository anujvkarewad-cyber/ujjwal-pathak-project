"""Tests for Batch-wise & Group-wise Student Access Block & History Report + PDF."""
import asyncio
from datetime import datetime, timedelta, timezone

import pymupdf as fitz

from db import STUDENT_ACCESS_EVENTS, STUDENT_ACCOUNTS, get_db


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
