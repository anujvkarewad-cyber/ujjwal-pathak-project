"""Subject-wise submission exemptions: student popup record, mentor matrix,
and the solved-questions remind filter."""
import asyncio

from datetime import datetime, timedelta

from db import STUDENT_EXEMPTIONS, get_db
from exemptions_store import (
    EXEMPTION_SUBJECTS,
    canonical_subject,
    normalize_subjects,
    save_exemption,
)
from routers import student_dashboard
from routers.student_auth import StudentImportItem, upsert_student_account
from routers.student_dashboard import IST


def seed_student_auth(client, mentor_headers, student_id="UMP0001", password="exempt-pass"):
    result = client.post(
        "/api/student-auth/import",
        headers=mentor_headers,
        json={
            "students": [
                {
                    "studentId": student_id,
                    "password": password,
                    "attempt": "Jan 2027",
                    "batch": "Fixture",
                }
            ]
        },
    )
    assert result.status_code == 200, result.text
    return {"X-Student-Id": student_id, "X-Session-Password": password}


def test_subject_lists_can_never_drift():
    """exemptions_store and the solved-questions pipeline must agree."""
    assert EXEMPTION_SUBJECTS == student_dashboard.SOLVED_QUESTION_SUBJECTS


def test_canonicalization_accepts_aliases_and_rejects_junk():
    assert canonical_subject("direct tax") == "DT"
    assert canonical_subject("Financial Management") == "FM"
    assert canonical_subject("Bogus") == ""
    assert normalize_subjects(["dt", "DT", "audit", "nope"]) == ["DT", "Audit"]


def test_student_saves_exemption_and_popup_never_shows_again(client, mentor_headers):
    actor = seed_student_auth(client, mentor_headers, student_id="UMP7701")

    first = client.get("/api/student-dashboard/exemptions/me", headers=actor)
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["seen"] is False, "popup must show before the first save"
    assert body["subjects"] == []
    assert body["allSubjects"] == list(EXEMPTION_SUBJECTS)

    saved = client.post(
        "/api/student-dashboard/exemptions/me",
        headers=actor,
        json={"subjects": ["dt", "Audit", "Bogus"]},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["subjects"] == ["DT", "Audit"]

    again = client.get("/api/student-dashboard/exemptions/me", headers=actor)
    assert again.json()["seen"] is True
    assert again.json()["subjects"] == ["DT", "Audit"]


def test_no_exemption_choice_saves_empty_but_marks_seen(client, mentor_headers):
    """The bottom action 'No exemption' = empty list, popup gone for good."""
    actor = seed_student_auth(client, mentor_headers, student_id="UMP7702")
    saved = client.post(
        "/api/student-dashboard/exemptions/me",
        headers=actor,
        json={"subjects": []},
    )
    assert saved.status_code == 200
    assert saved.json()["subjects"] == []
    assert saved.json()["seen"] is True

    again = client.get("/api/student-dashboard/exemptions/me", headers=actor)
    assert again.json()["seen"] is True
    assert again.json()["subjects"] == []


def test_exemptions_endpoints_enforce_auth(client, mentor_headers):
    assert client.get("/api/student-dashboard/exemptions/me").status_code == 401
    assert client.get("/api/student-dashboard/exemptions").status_code in (401, 403)
    assert (
        client.put(
            "/api/student-dashboard/exemptions/UMP7703", json={"subjects": []}
        ).status_code
        in (401, 403)
    )


def test_mentor_matrix_lists_students_and_excludes_masters(client, mentor_headers):
    actor = seed_student_auth(client, mentor_headers, student_id="UMP7704")
    client.post(
        "/api/student-dashboard/exemptions/me",
        headers=actor,
        json={"subjects": ["GST"]},
    )
    # seed a master account that must never appear
    run = asyncio.run

    async def seed_master():
        from db import STUDENT_ACCOUNTS

        await get_db()[STUDENT_ACCOUNTS].update_one(
            {"studentId": "UMP9999"},
            {"$set": {"studentId": "UMP9999", "studentName": "Master", "master": True}},
            upsert=True,
        )

    run(seed_master())

    res = client.get("/api/student-dashboard/exemptions", headers=mentor_headers)
    assert res.status_code == 200, res.text
    payload = res.json()
    assert payload["subjects"] == list(EXEMPTION_SUBJECTS)
    rows = {i["studentId"]: i for i in payload["items"]}
    assert rows["UMP7704"]["subjects"] == ["GST"]
    assert "UMP9999" not in rows

    # mentor override replaces the student's own choice
    put = client.put(
        "/api/student-dashboard/exemptions/UMP7704",
        headers=mentor_headers,
        json={"subjects": ["Law", "SM"]},
    )
    assert put.status_code == 200, put.text
    assert put.json()["subjects"] == ["Law", "SM"]
    assert put.json()["updatedBy"] == "mentor"

    # unknown student → clear 404
    missing = client.put(
        "/api/student-dashboard/exemptions/UMP0404",
        headers=mentor_headers,
        json={"subjects": []},
    )
    assert missing.status_code == 404


def test_remind_skips_students_exempt_for_that_subject(client, mentor_headers):
    exempt_actor = seed_student_auth(client, mentor_headers, student_id="UMP7706")
    normal_actor = seed_student_auth(client, mentor_headers, student_id="UMP7707")
    assert normal_actor  # both exist; only UMP7706 declares an exemption
    client.post(
        "/api/student-dashboard/exemptions/me",
        headers=exempt_actor,
        json={"subjects": ["DT"]},
    )

    res = client.post(
        "/api/student-dashboard/solved-questions-remind",
        headers=mentor_headers,
        json={
            "studentIds": ["UMP7706", "UMP7707"],
            "date": "2026-12-02",
            "subject": "DT",
            "chapterName": "",
            "message": "",
        },
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert "UMP7706" not in body["studentIds"], "exempt student was reminded"
    assert "UMP7707" in body["studentIds"]
    assert body["exemptSkipped"] == ["UMP7706"]

    # a different subject still reaches the exempt student
    res2 = client.post(
        "/api/student-dashboard/solved-questions-remind",
        headers=mentor_headers,
        json={
            "studentIds": ["UMP7706"],
            "date": "2026-12-02",
            "subject": "GST",
            "chapterName": "",
            "message": "",
        },
    )
    assert res2.status_code == 200
    assert "UMP7706" in res2.json()["studentIds"]


def test_storage_roundtrip(client, mentor_headers):
    actor = seed_student_auth(client, mentor_headers, student_id="UMP7708")
    client.post(
        "/api/student-dashboard/exemptions/me",
        headers=actor,
        json={"subjects": ["FM"]},
    )
    run = asyncio.run

    async def read():
        doc = await get_db()[STUDENT_EXEMPTIONS].find_one({"studentId": "UMP7708"})
        return doc

    doc = run(read())
    assert doc and doc["subjects"] == ["FM"]
    assert doc["updatedBy"] == "student"


def test_solved_report_exports_pending_and_exempt_subjects(client, mentor_headers, monkeypatch):
    today_day = datetime.now(IST).date()
    today = today_day.isoformat()
    joined_on = (today_day - timedelta(days=1)).isoformat()
    monkeypatch.setattr(student_dashboard, "_fetch_tracker_submissions_sync", lambda: [])
    monkeypatch.setattr(student_dashboard, "_fetch_tracker_roster_sync", lambda: [])

    async def seed():
        db = get_db()
        for sid, name in (("UMP7709", "Partial Exempt"), ("UMP7710", "Group Exempt")):
            await upsert_student_account(
                StudentImportItem(
                    studentId=sid,
                    studentName=name,
                    password="Pass@7709",
                    attempt="Jan 2027",
                    batch="Fixture",
                    group="Group 1",
                    joinedOn=joined_on,
                )
            )
        await save_exemption(db, "UMP7709", ["DT", "Costing"], updated_by="mentor")
        await save_exemption(
            db,
            "UMP7710",
            ["Accounts", "Law", "DT", "GST"],
            updated_by="mentor",
        )

    asyncio.run(seed())

    response = client.get(
        f"/api/student-dashboard/solved-questions-report?from={today}&to={today}",
        headers=mentor_headers,
    )
    assert response.status_code == 200, response.text
    report = response.json()
    rows = {row["studentId"]: row for row in report["items"]}

    assert rows["UMP7709"]["status"] == "not_submitted"
    assert rows["UMP7709"]["exemptionStatus"] == "Partially exempt"
    assert rows["UMP7709"]["exemptSubjects"] == ["DT"]
    assert rows["UMP7709"]["applicableSubjects"] == ["Accounts", "Law", "DT", "GST"]
    assert rows["UMP7709"]["pendingSubjects"] == ["Accounts", "Law", "GST"]
    assert rows["UMP7710"]["status"] == "exempt"
    assert rows["UMP7710"]["exemptionStatus"] == "Fully exempt"
    assert rows["UMP7710"]["pendingSubjects"] == []
    assert report["summary"]["notSubmittedCount"] == 1
    assert report["summary"]["excusedCount"] == 1
    assert report["summary"]["exemptCount"] == 1

    dt_response = client.get(
        f"/api/student-dashboard/solved-questions-report?from={today}&to={today}&subject=DT",
        headers=mentor_headers,
    )
    assert dt_response.status_code == 200, dt_response.text
    dt_report = dt_response.json()
    dt_rows = {row["studentId"]: row for row in dt_report["items"]}
    assert dt_rows["UMP7709"]["status"] == "exempt"
    assert dt_rows["UMP7709"]["pendingSubjects"] == []
    assert dt_rows["UMP7710"]["status"] == "exempt"
    assert dt_report["summary"]["notSubmittedCount"] == 0
    assert dt_report["summary"]["exemptCount"] == 2

    chapter_response = client.post(
        "/api/student-dashboard/solved-question-chapters",
        headers=mentor_headers,
        json={
            "subject": "DT",
            "chapterName": "Exempt chapter must not create defaulters",
            "batch": "All Batches",
            "group": "Group 1",
            "targetQuestions": 25,
        },
    )
    assert chapter_response.status_code == 200, chapter_response.text
    chapter_id = chapter_response.json()["chapter"]["chapterId"]
    chapter_report_response = client.get(
        f"/api/student-dashboard/solved-questions-report?from={today}&to={today}&chapterId={chapter_id}",
        headers=mentor_headers,
    )
    assert chapter_report_response.status_code == 200, chapter_report_response.text
    chapter_report = chapter_report_response.json()
    assert chapter_report["selectedChapter"]["expectedCount"] == 0
    assert chapter_report["selectedChapter"]["notSubmittedCount"] == 0
    assert all(row["status"] == "exempt" for row in chapter_report["items"])
