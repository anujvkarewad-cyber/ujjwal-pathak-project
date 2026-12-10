"""Mentor Student Profile activity: tracker evidence, tests and solved chapters."""
import asyncio
from datetime import datetime, timedelta

import pytest

from db import (
    ANALYTICS_TEST_HISTORY,
    DASHBOARD_STUDENTS,
    MENTOR_TESTS,
    SOLVED_QUESTION_CHAPTERS,
    STUDENT_ACCOUNTS,
    STUDENT_SOLVED_SHEETS,
    get_db,
)
from routers import student_auth, student_dashboard, test_history
from routers.student_dashboard import IST


def _today():
    return datetime.now(IST).date()


def _seed_profile():
    today = _today()

    async def _run():
        db = get_db()
        await db[STUDENT_ACCOUNTS].insert_many([
            {
                "studentId": "UMP9001",
                "studentName": "Profile Student",
                "batch": "Fixture Batch",
                "group": "Group 1",
                "attempt": "Jan 2027",
                "joinedOn": (today - timedelta(days=40)).isoformat(),
                "accessEnabled": True,
            },
            {
                "studentId": "UMP9002",
                "studentName": "Other Student",
                "batch": "Fixture Batch",
                "group": "Group 1",
                "attempt": "Jan 2027",
                "joinedOn": (today - timedelta(days=40)).isoformat(),
                "accessEnabled": True,
            },
        ])
        await db[DASHBOARD_STUDENTS].insert_one({
            "studentId": "UMP9001",
            "studyLog": [
                {
                    "date": today.isoformat(),
                    "topic": "DT, GST",
                    "hours": 5.5,
                    "proof": "/api/proof-file?fileId=trackerFile123",
                    "submittedAt": f"{today.isoformat()}T10:30:00+05:30",
                    "tomorrowTarget": "Revision",
                },
                {
                    "date": (today - timedelta(days=5)).isoformat(),
                    "topic": "Accounts",
                    "hours": 2,
                },
            ],
        })
        await db[STUDENT_SOLVED_SHEETS].insert_many([
            {
                "studentId": "UMP9001",
                "date": today.isoformat(),
                "subjects": {},
                "chapterSubmissions": [
                    {
                        "subject": "DT",
                        "chapterId": "SQCH-DONE",
                        "chapterName": "PGBP",
                        "count": 12,
                        "proofUrl": "/api/proof-file?fileId=solvedFile123",
                    }
                ],
                "updatedAt": f"{today.isoformat()}T11:00:00+05:30",
            },
            {
                "studentId": "UMP9001",
                "date": (today - timedelta(days=1)).isoformat(),
                "subjects": {"GST": {"count": 8, "sheetName": "ITC Sheet"}},
            },
            {
                "studentId": "UMP9001",
                "date": (today - timedelta(days=5)).isoformat(),
                "subjects": {"Accounts": {"count": 6, "sheetName": "AS Sheet"}},
            },
            {
                "studentId": "UMP9002",
                "date": today.isoformat(),
                "subjects": {"DT": {"count": 99, "sheetName": "Other student proof"}},
            },
        ])
        await db[SOLVED_QUESTION_CHAPTERS].insert_many([
            {
                "chapterId": "SQCH-DONE",
                "subject": "DT",
                "chapterName": "PGBP",
                "batch": "All Batches",
                "group": "Group 1",
                "targetQuestions": 25,
                "dueDate": today.isoformat(),
                "requireProofForAnswer": True,
                "answerKeyText": "PRIVATE ANSWER KEY",
            },
            {
                "chapterId": "SQCH-PENDING",
                "subject": "GST",
                "chapterName": "Input Tax Credit",
                "batch": "All Batches",
                "group": "Group 1",
                "targetQuestions": 20,
                "dueDate": (today - timedelta(days=1)).isoformat(),
                "requireProofForAnswer": True,
            },
            {
                "chapterId": "SQCH-OTHER-GROUP",
                "subject": "Audit",
                "chapterName": "Group 2 only",
                "batch": "All Batches",
                "group": "Group 2",
                "targetQuestions": 10,
            },
        ])
        await db[MENTOR_TESTS].insert_many([
            {
                "testId": "TST-GIVEN",
                "title": "DT MCQ",
                "kind": "mcq-test",
                "subject": "DT",
                "test_date": today.isoformat(),
                "batch": "All Batches",
                "group": "",
                "published": True,
            },
            {
                "testId": "TST-PENDING",
                "title": "GST Paper",
                "kind": "paper-test",
                "subject": "GST",
                "test_date": today.isoformat(),
                "batch": "All Batches",
                "group": "",
                "published": True,
            },
        ])
        await db[ANALYTICS_TEST_HISTORY].insert_many([
            {
                "entryId": "attempt-1",
                "studentId": "UMP9001",
                "studentName": "Profile Student",
                "testId": "TST-GIVEN",
                "kind": "mcq-test",
                "title": "DT MCQ",
                "subject": "DT",
                "at": f"{today.isoformat()}T09:00:00+05:30",
                "score": 18,
                "total": 20,
                "scorePct": 90,
            },
            {
                "entryId": "attempt-other",
                "studentId": "UMP9002",
                "studentName": "Other Student",
                "testId": "TST-GIVEN",
                "kind": "mcq-test",
                "title": "DT MCQ",
                "at": f"{today.isoformat()}T09:00:00+05:30",
                "score": 10,
                "total": 20,
                "scorePct": 50,
            },
        ])

    asyncio.run(_run())


@pytest.fixture()
def profile_seed(monkeypatch):
    _seed_profile()
    today = _today()
    header = ["Student ID", "Student Name", "Email", "CA Level", "Group", "Attempt", "Batch", "Passwords", "Password Changed"]
    rows = [header] + [
        [sid, name, f"{sid.lower()}@example.test", "Inter", "Group 1", "Jan 2027", "Fixture Batch", "", ""]
        for sid, name in [("UMP9001", "Profile Student"), ("UMP9002", "Other Student")]
    ]

    async def fake_sheet_rows():
        return rows

    monkeypatch.setattr(student_auth, "_sheet_students_rows", fake_sheet_rows)
    test_history._scope_cache.update(at=None, rows={}, ok=False)
    monkeypatch.setattr(
        student_dashboard,
        "_fetch_tracker_submissions_sync",
        lambda: [
            {
                "studentId": "UMP9001",
                "date": today - timedelta(days=2),
                "hours": 3,
                "subjects": "Law",
                "proofUrl": "https://drive.google.com/file/d/legacyProof123/view",
                "submissionTime": f"{(today - timedelta(days=2)).isoformat()} 18:00:00",
                "source": "form",
            },
            {
                "studentId": "UMP9002",
                "date": today - timedelta(days=2),
                "hours": 9,
                "subjects": "Other",
                "source": "form",
            },
        ],
    )
    return today


def test_activity_returns_only_this_students_tests_and_solved_chapters(client, mentor_headers, profile_seed):
    res = client.get("/api/student-dashboard/students/UMP9001/activity", headers=mentor_headers)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["studentId"] == "UMP9001"

    assert [row["testId"] for row in body["tests"]["given"]] == ["TST-GIVEN"]
    assert body["tests"]["given"][0]["scorePct"] == 90
    assert [row["testId"] for row in body["tests"]["pending"]] == ["TST-PENDING"]
    assert body["tests"]["audienceUnknown"] == []
    assert body["tests"]["scopeSource"] == "sheet"

    chapters = {row["chapterId"]: row for row in body["solved"]["assignedChapters"]}
    assert set(chapters) == {"SQCH-DONE", "SQCH-PENDING"}
    assert chapters["SQCH-DONE"]["submitted"] is True
    assert chapters["SQCH-DONE"]["mentorProofUrl"] == "https://drive.google.com/file/d/solvedFile123/view"
    assert chapters["SQCH-PENDING"]["submitted"] is False
    assert body["solved"]["chaptersCompleted"] == 1
    assert body["solved"]["chaptersPending"] == 1
    assert body["solved"]["totalQuestions"] == 26
    assert "PRIVATE ANSWER KEY" not in res.text
    assert "Other Student" not in res.text
    assert "Other student proof" not in res.text


def test_tracker_history_merges_app_and_form_proof_and_paginates(client, mentor_headers, profile_seed):
    today = profile_seed
    res = client.get(
        "/api/student-dashboard/students/UMP9001/history/tracker",
        headers=mentor_headers,
        params={"limit": 3},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert [row["date"] for row in body["items"]] == [
        today.isoformat(),
        (today - timedelta(days=1)).isoformat(),
        (today - timedelta(days=2)).isoformat(),
    ]
    assert body["items"][0]["status"] == "present"
    assert body["items"][0]["mentorProofUrl"] == "https://drive.google.com/file/d/trackerFile123/view"
    assert body["items"][0]["hours"] == 5.5
    assert body["items"][1]["status"] == "missed"
    assert body["items"][2]["status"] == "present"
    assert body["items"][2]["subjects"] == "Law"
    assert body["summary"] == {"submitted": 2, "missed": 1, "leave": 0, "absent": 0, "notExpected": 0}
    assert body["hasMore"] is True
    assert body["nextBefore"] == (today - timedelta(days=3)).isoformat()
    assert body["sources"]["formReadOk"] is True
    assert "Other Student" not in res.text

    older = client.get(
        "/api/student-dashboard/students/UMP9001/history/tracker",
        headers=mentor_headers,
        params={"limit": 2, "before": body["nextBefore"]},
    )
    assert older.status_code == 200, older.text
    assert [row["date"] for row in older.json()["items"]] == [
        (today - timedelta(days=4)).isoformat(),
        (today - timedelta(days=5)).isoformat(),
    ]


def test_solved_history_is_newest_first_and_keeps_proof_links(client, mentor_headers, profile_seed):
    today = profile_seed
    res = client.get(
        "/api/student-dashboard/students/UMP9001/history/solved",
        headers=mentor_headers,
        params={"limit": 2},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert [row["date"] for row in body["items"]] == [
        today.isoformat(),
        (today - timedelta(days=1)).isoformat(),
    ]
    assert body["items"][0]["totalSolved"] == 12
    assert body["items"][0]["items"][0]["mentorProofUrl"] == "https://drive.google.com/file/d/solvedFile123/view"
    assert body["items"][1]["totalSolved"] == 8
    assert body["hasMore"] is True
    assert body["nextBefore"] == (today - timedelta(days=2)).isoformat()
    assert "Other student proof" not in res.text


def test_profile_activity_requires_mentor_and_valid_student(client, mentor_headers):
    assert client.get("/api/student-dashboard/students/UMP9001/activity").status_code in (401, 403)
    assert client.get("/api/student-dashboard/students/UMP9999/activity", headers=mentor_headers).status_code == 404
    assert client.get("/api/student-dashboard/students/UMP9999/history/tracker", headers=mentor_headers).status_code == 404
    assert client.get(
        "/api/student-dashboard/students/UMP9001/history/tracker",
        headers=mentor_headers,
        params={"before": "not-a-date"},
    ).status_code == 400
