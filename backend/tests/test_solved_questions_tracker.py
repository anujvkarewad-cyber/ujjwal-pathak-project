import asyncio
from datetime import datetime, timedelta

from db import (
    DASHBOARD_STUDENTS,
    SOLVED_QUESTION_CHAPTERS,
    STUDENT_ACCOUNTS,
    STUDENT_SOLVED_SHEETS,
    get_db,
)
from routers import attendance as attendance_lib
from routers import student_dashboard
from routers.student_auth import StudentImportItem, upsert_student_account
from routers.student_dashboard import (
    IST,
    SOLVED_QUESTION_SUBJECTS,
    _normalize_solved_questions,
    _resolve_mentor_proof_url,
)


def _seed_cohort():
    async def _run():
        db = get_db()
        for row in (
            {
                "studentId": "UMP1001",
                "studentName": "Aarav G1",
                "password": "Pass@1001",
                "attempt": "Jan 2027",
                "batch": "Last 25 days planner batch",
                "group": "Group 1",
                "joinedOn": "2026-10-01",
            },
            {
                "studentId": "UMP1002",
                "studentName": "Bhavya G2",
                "password": "Pass@1002",
                "attempt": "Jan 2027",
                "batch": "Last 25 days planner batch",
                "group": "Group 2",
                "joinedOn": "2026-10-01",
            },
            {
                "studentId": "UMP1003",
                "studentName": "Charu Both",
                "password": "Pass@1003",
                "attempt": "Jan 2027",
                "batch": "Last 25 days planner batch",
                "group": "Both Groups",
                "joinedOn": "2026-10-01",
            },
            {
                "studentId": "UMP1004",
                "studentName": "Dev Leave",
                "password": "Pass@1004",
                "attempt": "Jan 2027",
                "batch": "Last 25 days planner batch",
                "group": "Group 1",
                "joinedOn": "2026-10-01",
            },
        ):
            await upsert_student_account(StudentImportItem(**row))
        await db[STUDENT_ACCOUNTS].insert_one(
            {
                "studentId": "UMP1005",
                "studentName": "Blocked Student",
                "attempt": "Jan 2027",
                "batch": "Last 25 days planner batch",
                "group": "Group 1",
                "accessEnabled": False,
            }
        )

    asyncio.run(_run())


def test_canonical_eight_subjects_keep_dt_and_gst_separate():
    assert SOLVED_QUESTION_SUBJECTS == (
        "Accounts",
        "Law",
        "DT",
        "GST",
        "Costing",
        "Audit",
        "FM",
        "SM",
    )
    normalized = _normalize_solved_questions(
        [
            {"subject": "Direct Tax", "count": 14, "sheetName": "PGBP Sheet 2", "proofUrl": "/api/proof-file?fileId=abc123XYZ"},
            {"subject": "GST", "count": 9, "sheetName": "ITC Sheet 1"},
            {"subject": "Accounts", "count": 6},
            {"subject": "Revision", "count": 99},
        ]
    )
    assert list(normalized.keys()) == ["Accounts", "DT", "GST"]
    assert normalized["DT"]["count"] == 14
    assert normalized["DT"]["sheetName"] == "PGBP Sheet 2"
    assert normalized["GST"]["count"] == 9
    assert _resolve_mentor_proof_url("/api/proof-file?fileId=abc123XYZ") == "https://drive.google.com/file/d/abc123XYZ/view"


def test_solved_sheets_are_strictly_separate_from_daily_study_tracker(client, mentor_headers, monkeypatch):
    _seed_cohort()
    monkeypatch.setattr(student_dashboard, "_fetch_tracker_submissions_sync", lambda: [])
    monkeypatch.setattr(student_dashboard, "_fetch_tracker_roster_sync", lambda: [])
    today = datetime.now(IST).date().isoformat()

    h_1001 = {"X-Student-Id": "UMP1001", "X-Session-Password": "Pass@1001"}
    h_1002 = {"X-Student-Id": "UMP1002", "X-Session-Password": "Pass@1002"}

    # UMP1002 submits ONLY Daily Study Tracker (hours) -> must NOT count as Solved Sheets submission!
    tracker_res = client.post(
        "/api/student-dashboard/write",
        headers=h_1002,
        json={
            "action": "addStudyLog",
            "payload": {
                "studentId": "UMP1002",
                "date": today,
                "hours": 5.5,
                "subjects": "Costing, Audit",
                "targetCompleted": "Yes",
            },
        },
    )
    assert tracker_res.status_code == 200, tracker_res.text

    # UMP1001 submits ONLY Solved Sheets (DT=10, GST=8) -> must NOT add rows to Daily Study Tracker!
    res1 = client.post(
        "/api/student-dashboard/write",
        headers=h_1001,
        json={
            "action": "addSolvedQuestions",
            "payload": {
                "studentId": "UMP1001",
                "date": today,
                "solvedQuestions": [
                    {"subject": "DT", "count": 10, "sheetName": "DT Sheet 1", "proofUrl": "/api/proof-file?fileId=sheetFileOne123"},
                    {"subject": "GST", "count": 8, "sheetName": "GST Sheet 1"},
                ],
            },
        },
    )
    assert res1.status_code == 200, res1.text
    assert res1.json()["result"]["totalSolved"] == 18

    # Update DT=15 same day (must merge cleanly, keeping GST=8 -> total 23)
    res2 = client.post(
        "/api/student-dashboard/write",
        headers=h_1001,
        json={
            "action": "addSolvedQuestions",
            "payload": {
                "studentId": "UMP1001",
                "date": today,
                "solvedQuestions": [
                    {"subject": "DT", "count": 15, "sheetName": "DT Sheet 1+2", "proofUrl": "/api/proof-file?fileId=dtSpecific789"},
                ],
            },
        },
    )
    assert res2.status_code == 200, res2.text
    assert res2.json()["result"]["totalSolved"] == 23

    # Verify UMP1001 studyLog (Daily Tracker) is still EMPTY!
    tracker_read = client.post(
        "/api/student-dashboard/get",
        headers=h_1001,
        json={"action": "getStudyLog", "payload": {"studentId": "UMP1001"}},
    )
    assert tracker_read.status_code == 200
    assert tracker_read.json()["result"] == []

    # Verify UMP1001 getSolvedQuestions returns the dedicated Solved Sheets summary
    sq_read = client.post(
        "/api/student-dashboard/get",
        headers=h_1001,
        json={"action": "getSolvedQuestions", "payload": {"studentId": "UMP1001"}},
    )
    assert sq_read.status_code == 200
    sq_summary = sq_read.json()["result"]
    assert sq_summary["totalQuestions"] == 23
    assert sq_summary["bySubject"]["DT"] == 15
    assert sq_summary["bySubject"]["GST"] == 8
    assert sq_summary["todaySubmitted"] is True
    assert set(sq_summary["todaySubjects"]) == {"DT", "GST"}

    # Leave for UMP1004 today
    asyncio.run(
        attendance_lib.request_leave(get_db(), "UMP1004", today, today, "Family function", "student")
    )

    # Mentor solved-questions-report (All Subjects)
    rep = client.get(
        f"/api/student-dashboard/solved-questions-report?from={today}&to={today}",
        headers=mentor_headers,
    )
    assert rep.status_code == 200, rep.text
    report = rep.json()
    assert report["sources"]["separateFromTracker"] is True
    assert report["summary"]["expectedCount"] == 4  # UMP1005 is access-off
    assert report["summary"]["submittedCount"] == 1  # ONLY UMP1001 (UMP1002 only submitted Daily Tracker!)
    assert report["summary"]["submittedSolvedCount"] == 1
    assert report["summary"]["excusedCount"] == 1  # UMP1004 on leave
    assert report["summary"]["notSubmittedCount"] == 2  # UMP1002 & UMP1003 missed Solved Sheets
    assert report["summary"]["totalQuestionsSolved"] == 23

    by_id = {item["studentId"]: item for item in report["items"]}
    assert by_id["UMP1001"]["status"] == "submitted"
    assert by_id["UMP1001"]["bySubject"]["DT"] == 15
    assert by_id["UMP1001"]["bySubject"]["GST"] == 8
    assert by_id["UMP1001"]["latestMentorProofUrl"] == "https://drive.google.com/file/d/dtSpecific789/view"
    assert by_id["UMP1002"]["status"] == "not_submitted"
    assert by_id["UMP1003"]["status"] == "not_submitted"
    assert by_id["UMP1004"]["status"] == "leave"

    # Subject-specific filter: DT -> excludes Group 2-only UMP1002
    dt_rep = client.get(
        f"/api/student-dashboard/solved-questions-report?from={today}&to={today}&subject=DT",
        headers=mentor_headers,
    )
    assert dt_rep.status_code == 200, dt_rep.text
    dt_ids = {item["studentId"]: item["status"] for item in dt_rep.json()["items"]}
    assert "UMP1002" not in dt_ids
    assert dt_ids["UMP1001"] == "submitted"
    assert dt_ids["UMP1003"] == "not_submitted"
    assert dt_ids["UMP1004"] == "leave"

    # Student deletes GST from today -> DT remains
    del_res = client.post(
        "/api/student-dashboard/write",
        headers=h_1001,
        json={
            "action": "deleteSolvedQuestions",
            "payload": {"studentId": "UMP1001", "date": today, "subject": "GST"},
        },
    )
    assert del_res.status_code == 200
    assert del_res.json()["result"]["summary"]["totalQuestions"] == 15


def test_multi_day_aggregation_and_mentor_reminder(client, mentor_headers, monkeypatch):
    _seed_cohort()
    monkeypatch.setattr(student_dashboard, "_fetch_tracker_submissions_sync", lambda: [])
    monkeypatch.setattr(student_dashboard, "_fetch_tracker_roster_sync", lambda: [])
    today = datetime.now(IST).date()
    yesterday = today - timedelta(days=1)

    async def _seed_two_days():
        db = get_db()
        await db[STUDENT_SOLVED_SHEETS].insert_many(
            [
                {
                    "studentId": "UMP1003",
                    "date": today.isoformat(),
                    "subjects": {"DT": {"count": 12}, "Costing": {"count": 7}},
                    "totalSolved": 19,
                },
                {
                    "studentId": "UMP1003",
                    "date": yesterday.isoformat(),
                    "subjects": {"DT": {"count": 8}, "Audit": {"count": 5}},
                    "totalSolved": 13,
                },
            ]
        )

    asyncio.run(_seed_two_days())

    rep = client.get(
        f"/api/student-dashboard/solved-questions-report?from={yesterday.isoformat()}&to={today.isoformat()}",
        headers=mentor_headers,
    )
    assert rep.status_code == 200, rep.text
    by_id = {item["studentId"]: item for item in rep.json()["items"]}
    assert by_id["UMP1003"]["bySubject"]["DT"] == 20
    assert by_id["UMP1003"]["bySubject"]["Costing"] == 7
    assert by_id["UMP1003"]["bySubject"]["Audit"] == 5
    assert by_id["UMP1003"]["totalSolved"] == 32

    rem = client.post(
        "/api/student-dashboard/solved-questions-remind",
        headers=mentor_headers,
        json={
            "studentIds": ["UMP1001", "UMP1002", "UMP1005"],
            "date": today.isoformat(),
            "subject": "DT",
        },
    )
    assert rem.status_code == 200, rem.text
    rem_body = rem.json()
    assert rem_body["ok"] is True
    assert rem_body["remindedCount"] == 2
    assert set(rem_body["studentIds"]) == {"UMP1001", "UMP1002"}

    fb_res = client.post(
        "/api/student-dashboard/get",
        headers={"X-Student-Id": "UMP1001", "X-Session-Password": "Pass@1001"},
        json={"action": "getStudentFeedback", "payload": {"studentId": "UMP1001"}},
    )
    assert fb_res.status_code == 200
    feedback_items = fb_res.json()["result"]
    assert len(feedback_items) == 1
    assert "DT" in feedback_items[0]["message"]


def test_mentor_chapter_creation_and_per_chapter_submission_tracking(client, mentor_headers, monkeypatch):
    _seed_cohort()
    monkeypatch.setattr(student_dashboard, "_fetch_tracker_submissions_sync", lambda: [])
    monkeypatch.setattr(student_dashboard, "_fetch_tracker_roster_sync", lambda: [])
    today = datetime.now(IST).date()

    # 1. Mentor creates two DT chapters and one GST chapter (DT & GST strictly separate)
    res_dt1 = client.post(
        "/api/student-dashboard/solved-question-chapters",
        headers=mentor_headers,
        json={
            "subject": "DT",
            "chapterName": "Ch 4: Income under Head PGBP",
            "batch": "All Batches",
            "group": "Group 1",
            "targetQuestions": 25,
            "dueDate": today.isoformat(),
        },
    )
    assert res_dt1.status_code == 200, res_dt1.text
    dt_ch1 = res_dt1.json()["chapter"]
    assert dt_ch1["subject"] == "DT"
    assert dt_ch1["chapterId"].startswith("SQCH-")

    res_dt2 = client.post(
        "/api/student-dashboard/solved-question-chapters",
        headers=mentor_headers,
        json={
            "subject": "DT",
            "chapterName": "Ch 5: Capital Gains",
            "batch": "All Batches",
            "group": "Group 1",
            "targetQuestions": 20,
        },
    )
    assert res_dt2.status_code == 200, res_dt2.text
    dt_ch2 = res_dt2.json()["chapter"]

    res_gst = client.post(
        "/api/student-dashboard/solved-question-chapters",
        headers=mentor_headers,
        json={
            "subject": "GST",
            "chapterName": "Ch 6: Input Tax Credit",
            "batch": "All Batches",
            "group": "Group 1",
            "targetQuestions": 18,
        },
    )
    assert res_gst.status_code == 200, res_gst.text
    gst_ch = res_gst.json()["chapter"]
    assert gst_ch["subject"] == "GST"

    # 2. Student UMP1001 (Group 1) fetches getSolvedQuestions and sees all 3 Group 1 chapters pending
    s1_headers = {"X-Student-Id": "UMP1001", "X-Session-Password": "Pass@1001"}
    sq_get = client.post(
        "/api/student-dashboard/get",
        headers=s1_headers,
        json={"action": "getSolvedQuestions", "payload": {"studentId": "UMP1001"}},
    )
    assert sq_get.status_code == 200
    assigned = sq_get.json()["result"]["assignedChapters"]
    assert len(assigned) == 3
    assert all(ch["submitted"] is False for ch in assigned)

    # Group 2 student UMP1002 does NOT get Group 1 DT/GST chapters assigned
    s2_headers = {"X-Student-Id": "UMP1002", "X-Session-Password": "Pass@1002"}
    sq_get_g2 = client.post(
        "/api/student-dashboard/get",
        headers=s2_headers,
        json={"action": "getSolvedQuestions", "payload": {"studentId": "UMP1002"}},
    )
    assert sq_get_g2.status_code == 200
    assert sq_get_g2.json()["result"]["assignedChapters"] == []

    # 3. Student UMP1001 submits BOTH DT Ch 4 and DT Ch 5 on the same day without overwriting
    sub1 = client.post(
        "/api/student-dashboard/write",
        headers=s1_headers,
        json={
            "action": "addSolvedQuestions",
            "payload": {
                "studentId": "UMP1001",
                "date": today.isoformat(),
                "chapterId": dt_ch1["chapterId"],
                "count": 26,
                "proofUrl": "https://drive.google.com/file/d/pgbp-sheet/view",
            },
        },
    )
    assert sub1.status_code == 200, sub1.text

    sub2 = client.post(
        "/api/student-dashboard/write",
        headers=s1_headers,
        json={
            "action": "addSolvedQuestions",
            "payload": {
                "studentId": "UMP1001",
                "date": today.isoformat(),
                "chapterId": dt_ch2["chapterId"],
                "count": 19,
                "proofUrl": "https://drive.google.com/file/d/cg-sheet/view",
            },
        },
    )
    assert sub2.status_code == 200, sub2.text
    s1_summary = sub2.json()["result"]["summary"]
    assert s1_summary["bySubject"]["DT"] == 45
    assert s1_summary["chaptersCompleted"] == 2
    assert s1_summary["chaptersPending"] == 1

    # 4. Mentor queries solved-questions-report for DT Ch 4 -> sees UMP1001 submitted & UMP1003 not_submitted
    rep_ch1 = client.get(
        f"/api/student-dashboard/solved-questions-report?from={today.isoformat()}&to={today.isoformat()}&chapterId={dt_ch1['chapterId']}",
        headers=mentor_headers,
    )
    assert rep_ch1.status_code == 200, rep_ch1.text
    data_ch1 = rep_ch1.json()
    assert data_ch1["selectedChapter"]["chapterId"] == dt_ch1["chapterId"]
    assert data_ch1["summary"]["expectedCount"] == 3  # UMP1001 + UMP1004 (Group 1) + UMP1003 (Both Groups)
    assert data_ch1["summary"]["submittedCount"] == 1
    assert data_ch1["summary"]["notSubmittedCount"] == 2
    by_sid = {r["studentId"]: r for r in data_ch1["items"]}
    assert by_sid["UMP1001"]["status"] == "submitted"
    assert by_sid["UMP1001"]["totalSolved"] == 26
    assert by_sid["UMP1003"]["status"] == "not_submitted"
    assert by_sid["UMP1004"]["status"] == "not_submitted"

    # Student-wise PDF data: every applicable chapter keeps its exact name and status.
    rep_all = client.get(
        f"/api/student-dashboard/solved-questions-report?from={today.isoformat()}&to={today.isoformat()}",
        headers=mentor_headers,
    )
    assert rep_all.status_code == 200, rep_all.text
    all_by_sid = {row["studentId"]: row for row in rep_all.json()["items"]}
    ump1001_records = {row["chapterId"]: row for row in all_by_sid["UMP1001"]["chapterRecords"]}
    assert ump1001_records[dt_ch1["chapterId"]]["status"] == "submitted"
    assert ump1001_records[dt_ch1["chapterId"]]["chapterName"] == "Ch 4: Income under Head PGBP"
    assert ump1001_records[dt_ch1["chapterId"]]["questionsSolved"] == 26
    assert ump1001_records[dt_ch2["chapterId"]]["status"] == "submitted"
    assert ump1001_records[gst_ch["chapterId"]]["status"] == "pending"
    assert all_by_sid["UMP1002"]["chapterRecords"] == []
    assert {row["status"] for row in all_by_sid["UMP1003"]["chapterRecords"]} == {"pending"}
    assert {row["chapterName"] for row in all_by_sid["UMP1003"]["chapterRecords"]} == {
        "Ch 4: Income under Head PGBP",
        "Ch 5: Capital Gains",
        "Ch 6: Input Tax Credit",
    }

    # 5. Mentor deletes GST chapter
    del_res = client.delete(
        f"/api/student-dashboard/solved-question-chapters/{gst_ch['chapterId']}",
        headers=mentor_headers,
    )
    assert del_res.status_code == 200
    list_res = client.get("/api/student-dashboard/solved-question-chapters", headers=mentor_headers)
    assert len(list_res.json()["chapters"]) == 2


def test_mentor_chapter_creation_is_strictly_scoped_to_target_batch_and_group(
    client, mentor_headers, monkeypatch
):
    """Chapters created inside a specific batch/group workspace must NOT leak into other batches or groups."""

    async def _seed_multi_batch():
        for row in (
            {
                "studentId": "UMP2001",
                "studentName": "BRB1 G1",
                "password": "Pass@2001",
                "attempt": "Jan 2027",
                "batch": "Before Result Batch 1",
                "group": "Group 1",
                "joinedOn": "2026-10-01",
            },
            {
                "studentId": "UMP2002",
                "studentName": "BRB1 G2",
                "password": "Pass@2002",
                "attempt": "Jan 2027",
                "batch": "Before Result Batch 1",
                "group": "Group 2",
                "joinedOn": "2026-10-01",
            },
            {
                "studentId": "UMP2003",
                "studentName": "BRB1 Both",
                "password": "Pass@2003",
                "attempt": "Jan 2027",
                "batch": "Before Result Batch 1",
                "group": "Both Groups",
                "joinedOn": "2026-10-01",
            },
            {
                "studentId": "UMP2004",
                "studentName": "ARB1 G1",
                "password": "Pass@2004",
                "attempt": "Jan 2027",
                "batch": "After Result Batch 1",
                "group": "Group 1",
                "joinedOn": "2026-10-01",
            },
        ):
            await upsert_student_account(StudentImportItem(**row))

    asyncio.run(_seed_multi_batch())
    monkeypatch.setattr(student_dashboard, "_fetch_tracker_submissions_sync", lambda: [])
    monkeypatch.setattr(student_dashboard, "_fetch_tracker_roster_sync", lambda: [])
    today = datetime.now(IST).date().isoformat()

    # Mentor creates DT chapter inside Before Result Batch 1 -> Group 1
    c_g1 = client.post(
        "/api/student-dashboard/solved-question-chapters",
        headers=mentor_headers,
        json={
            "subject": "DT",
            "chapterName": "Ch 5 — Capital Gains (BRB1 G1)",
            "batch": "Before Result Batch 1",
            "group": "Group 1",
            "exclusiveGroup": True,
            "targetQuestions": 25,
        },
    )
    assert c_g1.status_code == 200, c_g1.text
    ch_g1 = c_g1.json()["chapter"]
    assert ch_g1["exclusiveGroup"] is True

    # Mentor creates DT chapter inside Before Result Batch 1 -> Both Groups
    c_both = client.post(
        "/api/student-dashboard/solved-question-chapters",
        headers=mentor_headers,
        json={
            "subject": "DT",
            "chapterName": "Ch 5 — Capital Gains (BRB1 Both)",
            "batch": "Before Result Batch 1",
            "group": "Both Groups",
            "exclusiveGroup": True,
            "targetQuestions": 30,
        },
    )
    assert c_both.status_code == 200, c_both.text
    ch_both = c_both.json()["chapter"]
    assert ch_both["chapterId"] != ch_g1["chapterId"]

    # 1. Mentor workspace report for BRB1 Group 1 ONLY sees ch_g1
    rep_brb1_g1 = client.get(
        f"/api/student-dashboard/solved-questions-report?from={today}&to={today}&batch=Before+Result+Batch+1&group=Group+1",
        headers=mentor_headers,
    ).json()
    assert [c["chapterId"] for c in rep_brb1_g1["chapters"]] == [ch_g1["chapterId"]]
    assert rep_brb1_g1["chapters"][0]["expectedCount"] == 1  # UMP2001 only

    # 2. Mentor workspace report for BRB1 Both Groups ONLY sees ch_both
    rep_brb1_both = client.get(
        f"/api/student-dashboard/solved-questions-report?from={today}&to={today}&batch=Before+Result+Batch+1&group=Both+Groups",
        headers=mentor_headers,
    ).json()
    assert [c["chapterId"] for c in rep_brb1_both["chapters"]] == [ch_both["chapterId"]]
    assert rep_brb1_both["chapters"][0]["expectedCount"] == 1  # UMP2003 only

    # 3. Mentor workspace report for After Result Batch 1 Group 1 sees ZERO chapters
    rep_arb1_g1 = client.get(
        f"/api/student-dashboard/solved-questions-report?from={today}&to={today}&batch=After+Result+Batch+1&group=Group+1",
        headers=mentor_headers,
    ).json()
    assert rep_arb1_g1["chapters"] == []

    # 4. Student endpoints strictly enforce batch + exclusive group cohort
    def _student_chapters(sid: str, pwd: str):
        res = client.post(
            "/api/student-dashboard/get",
            headers={"X-Student-Id": sid, "X-Session-Password": pwd},
            json={"action": "getSolvedQuestions", "payload": {"studentId": sid}},
        )
        assert res.status_code == 200, res.text
        return [c["chapterId"] for c in res.json()["result"]["assignedChapters"]]

    assert _student_chapters("UMP2001", "Pass@2001") == [ch_g1["chapterId"]]
    assert _student_chapters("UMP2002", "Pass@2002") == []
    assert _student_chapters("UMP2003", "Pass@2003") == [ch_both["chapterId"]]
    assert _student_chapters("UMP2004", "Pass@2004") == []


def test_after_result_group1_report_counts_all_23_assigned_solved_chapters(
    client, mentor_headers, monkeypatch
):
    """The student denominator and Qs totals must match the 23-chapter workspace."""
    today = datetime.now(IST).date().isoformat()

    async def _seed_23_chapters():
        db = get_db()
        for index, (sid, group) in enumerate((
            ("UMP3001", "Group 1"),
            ("UMP3002", "Group 1"),
            ("UMP3003", "Group 2"),
            ("UMP3004", "Both Groups"),
        ), start=1):
            await upsert_student_account(StudentImportItem(
                studentId=sid,
                studentName=f"Chapter Student {index}",
                password=f"Pass@{index}",
                attempt="Jan 2027",
                batch="After Result Batch 1",
                group=group,
                joinedOn="2026-10-01",
            ))
        chapters = [
            {
                "chapterId": f"SQCH-ARB1-G1-{index:02d}",
                "subject": SOLVED_QUESTION_SUBJECTS[(index - 1) % len(SOLVED_QUESTION_SUBJECTS)],
                "chapterName": f"Solved Chapter {index:02d}",
                "batch": "After Result Batch 1",
                "batches": ["After Result Batch 1"],
                "group": "Group 1",
                "groups": ["Group 1"],
                "exclusiveGroup": True,
                "targetQuestions": 10,
                "createdAt": f"2026-12-10T10:00:{index:02d}Z",
            }
            for index in range(1, 24)
        ]
        chapters.extend([
            {
                "chapterId": "SQCH-OTHER-BATCH",
                "subject": "DT",
                "chapterName": "Other batch chapter",
                "batch": "Before Result Batch 1",
                "group": "Group 1",
                "exclusiveGroup": True,
            },
            {
                "chapterId": "SQCH-OTHER-GROUP",
                "subject": "DT",
                "chapterName": "Group 2 chapter",
                "batch": "After Result Batch 1",
                "group": "Group 2",
                "exclusiveGroup": True,
            },
            {
                "chapterId": "SQCH-BOTH-GROUP",
                "subject": "DT",
                "chapterName": "Both Groups chapter",
                "batch": "After Result Batch 1",
                "group": "Both",
                "exclusiveGroup": True,
            },
        ])
        await db[SOLVED_QUESTION_CHAPTERS].insert_many(chapters)
        for chapter_index, chapter in enumerate(chapters[:12]):
            solved_count = 500 if chapter_index in {0, 8} else 5
            await db[STUDENT_SOLVED_SHEETS].insert_one({
                "studentId": "UMP3001",
                "date": today,
                "subjects": {
                    chapter["subject"]: {
                        "count": solved_count,
                        "chapterId": chapter["chapterId"],
                        "sheetName": chapter["chapterName"],
                    },
                },
                "chapterSubmissions": [{
                    "chapterId": chapter["chapterId"],
                    "subject": chapter["subject"],
                    "chapterName": chapter["chapterName"],
                    "count": solved_count,
                    "submittedAt": f"{today}T12:00:00Z",
                }],
                "totalSolved": solved_count,
                "updatedAt": f"{today}T12:00:00Z",
            })
        await db["student_exemptions"].insert_one({
            "studentId": "UMP3002",
            "subjects": ["DT"],
            "updatedAt": f"{today}T12:00:00Z",
        })

    asyncio.run(_seed_23_chapters())
    monkeypatch.setattr(student_dashboard, "_fetch_tracker_submissions_sync", lambda: [])
    monkeypatch.setattr(student_dashboard, "_fetch_tracker_roster_sync", lambda: [])

    response = client.get(
        "/api/student-dashboard/solved-questions-report"
        f"?from={today}&to={today}&batch=After+Result+Batch+1&group=Group+1",
        headers=mentor_headers,
    )
    assert response.status_code == 200, response.text
    report = response.json()
    assert len(report["chapters"]) == 23
    assert {row["studentId"] for row in report["items"]} == {"UMP3001", "UMP3002"}

    submitted = next(row for row in report["items"] if row["studentId"] == "UMP3001")
    assert len(submitted["chapterRecords"]) == 23
    assert sum(record["submitted"] for record in submitted["chapterRecords"]) == 12
    assert sum(record["status"] == "pending" for record in submitted["chapterRecords"]) == 11
    assert submitted["totalSolved"] == 1050
    assert sum(submitted["bySubject"].values()) == 1050
    assert submitted["bySubject"]["Accounts"] == 1000  # no legacy 500-per-subject cap
    assert len(submitted["sheets"]) == 12
    assert set(submitted["applicableSubjects"]) == set(SOLVED_QUESTION_SUBJECTS)
    assert {record["questionsSolved"] for record in submitted["chapterRecords"] if record["submitted"]} == {5, 500}

    exempt = next(row for row in report["items"] if row["studentId"] == "UMP3002")
    assert len(exempt["chapterRecords"]) == 23
    assert sum(record["exempt"] for record in exempt["chapterRecords"]) == 3
    assert all(
        record["status"] == "exempt"
        for record in exempt["chapterRecords"]
        if record["subject"] == "DT"
    )
    assert exempt["exemptSubjects"] == ["DT"]
    assert report["summary"]["totalQuestionsSolved"] == 1050
    assert report["summary"]["submittedCount"] == 1
    assert report["summary"]["notSubmittedCount"] == 1


def test_multi_cohort_publish_and_answer_key_visible_before_submission(client, mentor_headers, monkeypatch):
    import base64

    async def _seed_students():
        for row in (
            {
                "studentId": "UMP3001",
                "studentName": "BRB1 G1 Submitter",
                "password": "Pass@3001",
                "attempt": "Jan 2027",
                "batch": "Before Result Batch 1",
                "group": "Group 1",
                "joinedOn": "2026-10-01",
            },
            {
                "studentId": "UMP3002",
                "studentName": "ARB1 Both Pending",
                "password": "Pass@3002",
                "attempt": "Jan 2027",
                "batch": "After Result Batch",
                "group": "Both Groups",
                "joinedOn": "2026-10-01",
            },
            {
                "studentId": "UMP3003",
                "studentName": "Super30 G1 OutOfScope",
                "password": "Pass@3003",
                "attempt": "Jan 2027",
                "batch": "Super 30",
                "group": "Group 1",
                "joinedOn": "2026-10-01",
            },
            {
                "studentId": "UMP3004",
                "studentName": "BRB1 G2 OutOfScope",
                "password": "Pass@3004",
                "attempt": "Jan 2027",
                "batch": "Before Result Batch 1",
                "group": "Group 2",
                "joinedOn": "2026-10-01",
            },
        ):
            await upsert_student_account(StudentImportItem(**row))

    asyncio.run(_seed_students())
    monkeypatch.setattr(student_dashboard, "_fetch_tracker_submissions_sync", lambda: [])
    monkeypatch.setattr(student_dashboard, "_fetch_tracker_roster_sync", lambda: [])
    today = datetime.now(IST).date().isoformat()

    qp_bytes = b"%PDF-1.4\n% Question Paper for GST ITC\n%%EOF"
    ak_bytes = b"%PDF-1.4\n% Confidential Answer Key for GST ITC\n%%EOF"

    # 1. Mentor creates ONE chapter targeting 2 batches x 2 groups with Question Paper + Answer Key
    create_res = client.post(
        "/api/student-dashboard/solved-question-chapters",
        headers=mentor_headers,
        json={
            "subject": "GST",
            "chapterName": "Ch 7 — ITC Master Practice Sheet",
            "batches": ["Before Result Batch 1", "After Result Batch"],
            "groups": ["Group 1", "Both Groups"],
            "exclusiveGroup": True,
            "targetQuestions": 20,
            "dueDate": today,
            "questionPaperFile": {
                "fileName": "gst-itc-questions.pdf",
                "mimeType": "application/pdf",
                "base64": base64.b64encode(qp_bytes).decode("ascii"),
            },
            "answerKeyFile": {
                "fileName": "gst-itc-solutions.pdf",
                "mimeType": "application/pdf",
                "base64": base64.b64encode(ak_bytes).decode("ascii"),
            },
            "answerKeyText": "Check Rule 42/43 reversal working note on page 3.",
            "requireProofForAnswer": True,
        },
    )
    assert create_res.status_code == 200, create_res.text
    ch = create_res.json()["chapter"]
    cid = ch["chapterId"]
    assert ch["batches"] == ["Before Result Batch 1", "After Result Batch"]
    assert ch["groups"] == ["Group 1", "Both"]
    assert ch["hasQuestionPaper"] is True
    assert ch["hasAnswerKey"] is True
    assert ch["requireProofForAnswer"] is True

    # Mentor can immediately preview both Question Paper and Answer Key
    m_qp = client.get(f"/api/student-dashboard/solved-chapter-files/{cid}/question", headers=mentor_headers)
    assert m_qp.status_code == 200
    assert m_qp.content == qp_bytes
    m_ak = client.get(f"/api/student-dashboard/solved-chapter-files/{cid}/answer", headers=mentor_headers)
    assert m_ak.status_code == 200
    assert m_ak.content == ak_bytes

    # Multi-cohort report shows chapter inside BOTH targeted batch+group scopes, and hides from Super 30
    rep_brb = client.get(
        f"/api/student-dashboard/solved-questions-report?from={today}&to={today}&batch=Before+Result+Batch+1&group=Group+1",
        headers=mentor_headers,
    ).json()
    assert any(c["chapterId"] == cid for c in rep_brb["chapters"])

    rep_arb = client.get(
        f"/api/student-dashboard/solved-questions-report?from={today}&to={today}&batch=After+Result+Batch&group=Both+Groups",
        headers=mentor_headers,
    ).json()
    assert any(c["chapterId"] == cid for c in rep_arb["chapters"])

    rep_s30 = client.get(
        f"/api/student-dashboard/solved-questions-report?from={today}&to={today}&batch=Super+30&group=Group+1",
        headers=mentor_headers,
    ).json()
    assert rep_s30["chapters"] == []

    s1_headers = {"X-Student-Id": "UMP3001", "X-Session-Password": "Pass@3001"}
    s2_headers = {"X-Student-Id": "UMP3002", "X-Session-Password": "Pass@3002"}
    s3_headers = {"X-Student-Id": "UMP3003", "X-Session-Password": "Pass@3003"}
    s4_headers = {"X-Student-Id": "UMP3004", "X-Session-Password": "Pass@3004"}

    # Out-of-scope students do not see the chapter and get 403 on both files.
    for hdrs, sid in ((s3_headers, "UMP3003"), (s4_headers, "UMP3004")):
        r = client.post(
            "/api/student-dashboard/get",
            headers=hdrs,
            json={"action": "getSolvedQuestions", "payload": {"studentId": sid}},
        )
        assert r.status_code == 200
        assert r.json()["result"]["assignedChapters"] == []
        assert client.get(f"/api/student-dashboard/solved-chapter-files/{cid}/question", headers=hdrs).status_code == 403
        assert client.get(f"/api/student-dashboard/solved-chapter-files/{cid}/answer", headers=hdrs).status_code == 403

    # 2. Targeted student UMP3001 BEFORE submission:
    #    - Can view/download Question Paper and Answer Key
    #    - Answer metadata is visible without a solved-work submission
    pre_get = client.post(
        "/api/student-dashboard/get",
        headers=s1_headers,
        json={"action": "getSolvedQuestions", "payload": {"studentId": "UMP3001"}},
    )
    assert pre_get.status_code == 200
    pre_ch = pre_get.json()["result"]["assignedChapters"][0]
    assert pre_ch["chapterId"] == cid
    assert pre_ch["submitted"] is False
    assert pre_ch["hasQuestionPaper"] is True
    assert pre_ch["questionPaperUrl"].endswith(f"/solved-chapter-files/{cid}/question")
    assert pre_ch["hasAnswerKey"] is True
    assert pre_ch["answerUnlocked"] is True
    assert pre_ch["answerKeyUrl"].endswith(f"/solved-chapter-files/{cid}/answer")
    assert pre_ch["answerKeyText"] == "Check Rule 42/43 reversal working note on page 3."

    s1_qp = client.get(f"/api/student-dashboard/solved-chapter-files/{cid}/question", headers=s1_headers)
    assert s1_qp.status_code == 200
    assert s1_qp.content == qp_bytes

    s1_ak_visible = client.get(f"/api/student-dashboard/solved-chapter-files/{cid}/answer", headers=s1_headers)
    assert s1_ak_visible.status_code == 200
    assert s1_ak_visible.content == ak_bytes

    # 3. Attempting to submit WITHOUT proofUrl when requireProofForAnswer=True is rejected for tracking;
    #    the already-visible Answer Key remains accessible.
    no_proof = client.post(
        "/api/student-dashboard/write",
        headers=s1_headers,
        json={
            "action": "addSolvedQuestions",
            "payload": {
                "studentId": "UMP3001",
                "date": today,
                "chapterId": cid,
                "count": 20,
                "proofUrl": "",
            },
        },
    )
    assert no_proof.status_code == 200
    no_proof_body = no_proof.json()
    assert no_proof_body["ok"] is False
    assert no_proof_body["result"]["success"] is False
    assert "upload" in no_proof_body["result"]["message"].lower()
    assert client.get(f"/api/student-dashboard/solved-chapter-files/{cid}/answer", headers=s1_headers).status_code == 200

    # 4. Student UMP3001 submits solved questions WITH proofUrl -> submission tracking updates; the key stays visible!
    sub_ok = client.post(
        "/api/student-dashboard/write",
        headers=s1_headers,
        json={
            "action": "addSolvedQuestions",
            "payload": {
                "studentId": "UMP3001",
                "date": today,
                "chapterId": cid,
                "count": 20,
                "proofUrl": "https://drive.google.com/file/d/ump3001-itc-proof/view",
            },
        },
    )
    assert sub_ok.status_code == 200, sub_ok.text
    post_ch = sub_ok.json()["result"]["summary"]["assignedChapters"][0]
    assert post_ch["submitted"] is True
    assert post_ch["answerUnlocked"] is True
    assert post_ch["answerKeyUrl"].endswith(f"/solved-chapter-files/{cid}/answer")
    assert post_ch["answerKeyText"] == "Check Rule 42/43 reversal working note on page 3."

    # Backward compatibility: older chapter docs can lose the direct fileId
    # references while attachment records remain keyed by chapterId + role.
    async def _remove_legacy_file_refs():
        await get_db()[SOLVED_QUESTION_CHAPTERS].update_one(
            {"chapterId": cid},
            {"$unset": {"questionPaperFileId": "", "answerKeyFileId": ""}},
        )

    asyncio.run(_remove_legacy_file_refs())
    legacy_summary = client.post(
        "/api/student-dashboard/get",
        headers=s1_headers,
        json={"action": "getSolvedQuestions", "payload": {"studentId": "UMP3001"}},
    ).json()["result"]["assignedChapters"][0]
    assert legacy_summary["hasQuestionPaper"] is True
    assert legacy_summary["answerUnlocked"] is True
    assert legacy_summary["questionPaperFileName"] == "gst-itc-questions.pdf"
    assert legacy_summary["answerKeyFileName"] == "gst-itc-solutions.pdf"
    legacy_qp = client.get(f"/api/student-dashboard/solved-chapter-files/{cid}/question", headers=s1_headers)
    assert legacy_qp.status_code == 200
    assert legacy_qp.content == qp_bytes

    s1_ak_unlocked = client.get(f"/api/student-dashboard/solved-chapter-files/{cid}/answer", headers=s1_headers)
    assert s1_ak_unlocked.status_code == 200
    assert s1_ak_unlocked.content == ak_bytes

    # Another assigned student can open the same key before submitting too.
    s2_pre_get = client.post(
        "/api/student-dashboard/get",
        headers=s2_headers,
        json={"action": "getSolvedQuestions", "payload": {"studentId": "UMP3002"}},
    )
    s2_pre_ch = s2_pre_get.json()["result"]["assignedChapters"][0]
    assert s2_pre_ch["submitted"] is False
    assert s2_pre_ch["answerUnlocked"] is True
    assert s2_pre_ch["answerKeyText"] == "Check Rule 42/43 reversal working note on page 3."
    s2_ak_visible = client.get(f"/api/student-dashboard/solved-chapter-files/{cid}/answer", headers=s2_headers)
    assert s2_ak_visible.status_code == 200
    assert s2_ak_visible.content == ak_bytes

    # 5. Mentor PATCH expands chapter to include Super 30 as well
    patch_res = client.patch(
        f"/api/student-dashboard/solved-question-chapters/{cid}",
        headers=mentor_headers,
        json={
            "batches": ["Before Result Batch 1", "After Result Batch", "Super 30"],
        },
    )
    assert patch_res.status_code == 200, patch_res.text
    assert "Super 30" in patch_res.json()["chapter"]["batches"]
    s3_after_patch = client.post(
        "/api/student-dashboard/get",
        headers=s3_headers,
        json={"action": "getSolvedQuestions", "payload": {"studentId": "UMP3003"}},
    )
    assert [c["chapterId"] for c in s3_after_patch.json()["result"]["assignedChapters"]] == [cid]





def test_solved_submissions_surface_in_tracker_day_and_dashboard_activity(
    client, mentor_headers, monkeypatch
):
    """Solved Sheets writes must show up in the mentor day grid + home feed.

    Regression: addSolvedQuestions only writes student_solved_sheets, but the
    Daily Tracker Solved column and Recent Activity used to read studyLog
    alone — so every app submission was invisible outside the Solved page.
    """
    _seed_cohort()
    monkeypatch.setattr(student_dashboard, "_fetch_tracker_submissions_sync", lambda: [])
    monkeypatch.setattr(student_dashboard, "_fetch_tracker_roster_sync", lambda: [])
    today = datetime.now(IST).date().isoformat()

    res = client.post(
        "/api/student-dashboard/write",
        headers={"X-Student-Id": "UMP1001", "X-Session-Password": "Pass@1001"},
        json={
            "action": "addSolvedQuestions",
            "payload": {
                "studentId": "UMP1001",
                "date": today,
                "solvedQuestions": [{"subject": "DT", "count": 12, "sheetName": "DT Sheet"}],
            },
        },
    )
    assert res.status_code == 200, res.text
    assert res.json()["result"]["totalSolved"] == 12

    # Daily Tracker day grid: solved chips visible, tracker status untouched.
    day = client.get(
        "/api/student-dashboard/tracker-day",
        params={"dayIndex": 13},
        headers=mentor_headers,
    )
    assert day.status_code == 200, day.text
    row = next(r for r in day.json()["list"] if r["id"] == "UMP1001")
    assert row["entry"]["solvedQuestions"]["DT"]["count"] == 12
    assert row["entry"]["totalSolved"] == 12
    # Solved submission alone is NOT a tracker log submission.
    assert row["entry"]["status"] == "missed"

    # Home dashboard Recent Activity shows the solved submission event.
    kpis = client.get("/api/student-dashboard/dashboard/kpis", headers=mentor_headers)
    assert kpis.status_code == 200, kpis.text
    events = [
        a for a in kpis.json().get("recentActivity", [])
        if a.get("studentId") == "UMP1001"
    ]
    assert events, "solved submission missing from dashboard recentActivity"
    assert any("solved questions" in a.get("action", "") for a in events)
    assert any("DT: 12" in a.get("action", "") for a in events)
