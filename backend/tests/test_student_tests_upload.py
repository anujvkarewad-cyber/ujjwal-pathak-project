"""Tests for the answer-sheet upload + retrieval endpoints
(POST /api/student-tests/upload, GET /api/student-tests/answer-sheet/{file_id}).

These replace the dead Apps Script `student.test.uploadSubmission` action
that paper-test students previously used.
"""
import base64
import asyncio

from db import MENTOR_TESTS, get_db


def _seed_paper_test(test_id="PAPER-001"):
    async def _do():
        db = get_db()
        await db[MENTOR_TESTS].insert_one({
            "testId": test_id,
            "title": "Mock Test 1",
            "subject": "Accounts",
            "kind": "paper-test",
            "published": True,
            "paper_url": "https://example.test/question-paper.pdf",
            "total_marks": 100,
            "question_count": 0,
            "chapters": [],
            "batch": "",
            "group": "",
        })
    asyncio.run(_do())


def _seed_student(client, mentor_headers, student_id, password, name="Test Student"):
    """Import a student via the existing mentor endpoint."""
    res = client.post(
        "/api/student-auth/import",
        headers=mentor_headers,
        json={
            "students": [
                {
                    "studentId": student_id.lower(),
                    "password": password,
                    "studentName": name,
                    "email": f"{student_id.lower()}@test.local",
                    "attempt": "Jan 2027",
                    "batch": "Super 30",
                    "passwordChanged": "No",
                }
            ]
        },
    )
    assert res.status_code == 200, res.text
    assert res.json()["upserted"] == 1


def test_upload_and_retrieve_answer_sheet(client, mentor_headers):
    """Full flow: seed test + student, upload a PDF, retrieve it back."""
    _seed_paper_test()
    _seed_student(client, mentor_headers, "UMP0001", "test-pass-123")

    pdf_bytes = b"%PDF-1.4\n%fake pdf content for testing\n%%EOF"
    b64 = base64.b64encode(pdf_bytes).decode("ascii")

    res = client.post("/api/student-tests/upload", json={
        "studentId": "UMP0001",
        "password": "test-pass-123",
        "testId": "PAPER-001",
        "base64": b64,
        "mimeType": "application/pdf",
        "filename": "my-answers.pdf",
    })
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["ok"] is True
    assert data["fileId"].startswith("AS-")
    assert "/api/student-tests/answer-sheet/" in data["url"]
    assert data["attempted"] is True
    assert data["submissionStatus"] == "answer-uploaded"

    # Re-entering the upload screen after leaving returns the saved sheet instead
    # of creating a new upload or making the student submit it again.
    retry = client.post("/api/student-tests/upload", json={
        "studentId": "UMP0001", "password": "test-pass-123", "testId": "PAPER-001",
        "base64": "b3RoZXItZmlsZQ==", "mimeType": "application/pdf", "filename": "retry.pdf",
    })
    assert retry.status_code == 200, retry.text
    assert retry.json()["alreadyUploaded"] is True
    assert retry.json()["url"] == data["url"]
    assert retry.json()["marksSubmissionAllowed"] is True

    # The student app gets an explicit uploaded state and a direct URL on its next
    # list refresh, while the mentor roster can see the upload as a real submission.
    listed = client.post("/api/student-tests/list", json={
        "studentId": "UMP0001", "password": "test-pass-123",
    })
    assert listed.status_code == 200
    listed_test = next(item for item in listed.json()["tests"] if item["testId"] == "PAPER-001")
    assert listed_test["attempted"] is True
    assert listed_test["submissionStatus"] == "answer-uploaded"
    assert listed_test["answerSheetUploaded"] is True
    assert listed_test["uploadedAnswerUrl"] == data["url"]
    assert listed_test["uploadedAnswerFilename"] == "my-answers.pdf"
    assert listed_test["marksSubmissionAllowed"] is True

    paper = client.post("/api/student-tests/paper", json={
        "studentId": "UMP0001", "password": "test-pass-123", "testId": "PAPER-001",
    })
    assert paper.status_code == 200, paper.text
    assert paper.json()["test"]["uploadedAnswerUrl"] == data["url"]
    assert paper.json()["test"]["marksSubmissionAllowed"] is True

    # Entering marks completes the same placeholder record rather than creating a
    # second attempt; the student then sees the normal marked state.
    marked = client.post("/api/student-tests/submit", json={
        "studentId": "UMP0001", "password": "test-pass-123", "testId": "PAPER-001",
        "selfMarks": 72, "remarks": "checked", "answers": {},
    })
    assert marked.status_code == 200, marked.text
    assert marked.json()["answerUrl"] == data["url"]
    history = asyncio.run(get_db()["analytics_test_history"].find({
        "studentId": "UMP0001", "testId": "PAPER-001", "kind": "paper-test",
    }).to_list(None))
    assert len(history) == 1 and history[0]["score"] == 72
    paper_after_marks = client.post("/api/student-tests/paper", json={
        "studentId": "UMP0001", "password": "test-pass-123", "testId": "PAPER-001",
    })
    assert paper_after_marks.status_code == 200, paper_after_marks.text
    assert paper_after_marks.json()["test"]["selfMarksSubmitted"] is True
    assert paper_after_marks.json()["test"]["selfMarks"] == 72
    assert paper_after_marks.json()["test"]["selfRemarks"] == "checked"

    # Retrieve as student (own file)
    file_id = data["fileId"]
    res2 = client.get(f"/api/student-tests/answer-sheet/{file_id}", headers={
        "X-Student-Id": "UMP0001",
        "X-Session-Password": "test-pass-123",
    })
    assert res2.status_code == 200, res2.text
    assert res2.content == pdf_bytes
    assert res2.headers["content-type"] == "application/pdf"
    assert "my-answers.pdf" in res2.headers["content-disposition"]


def test_on_time_upload_closes_marks_at_window_end(client, mentor_headers):
    """An on-time sheet remains readable, but cannot extend the marks deadline."""
    from datetime import datetime, timedelta, timezone
    from db import ANSWER_SHEET_FILES

    test_id = "PAPER-ON-TIME"
    student_id = "UMP0012"
    _seed_paper_test(test_id)
    _seed_student(client, mentor_headers, student_id, "test-pass-123")
    now = datetime.now(timezone.utc)

    async def set_window(end):
        await get_db()[MENTOR_TESTS].update_one(
            {"testId": test_id},
            {"$set": {
                "window_start": (now - timedelta(hours=2)).isoformat(),
                "window_end": end.isoformat(),
                "paper_url": "https://example.test/paper.pdf",
            }},
        )

    asyncio.run(set_window(now + timedelta(hours=1)))
    payload = {
        "studentId": student_id,
        "password": "test-pass-123",
        "testId": test_id,
        "base64": base64.b64encode(b"on-time answers").decode(),
        "mimeType": "application/pdf",
        "filename": "on-time.pdf",
    }
    uploaded = client.post("/api/student-tests/upload", json=payload)
    assert uploaded.status_code == 200, uploaded.text
    upload_row = asyncio.run(get_db()[ANSWER_SHEET_FILES].find_one({
        "studentId": student_id, "testId": test_id,
    }))
    assert upload_row["uploadWindowState"] == "open"

    # While the effective window is open, the stored sheet unlocks marks.
    open_paper = client.post("/api/student-tests/paper", json={
        "studentId": student_id, "password": "test-pass-123", "testId": test_id,
    })
    assert open_paper.status_code == 200, open_paper.text
    assert open_paper.json()["test"]["marksSubmissionAllowed"] is True

    # Closing the window closes marks even though the sheet was received on time.
    asyncio.run(set_window(datetime.now(timezone.utc) - timedelta(minutes=1)))
    listed = client.post("/api/student-tests/list", json={
        "studentId": student_id, "password": "test-pass-123",
    })
    listed_test = next(item for item in listed.json()["tests"] if item["testId"] == test_id)
    assert listed_test["marksSubmissionAllowed"] is False
    assert listed_test["status"] == "closed"
    assert listed_test["lateSubmissionAllowed"] is False
    assert listed_test["answerUploadAllowed"] is False

    paper = client.post("/api/student-tests/paper", json={
        "studentId": student_id, "password": "test-pass-123", "testId": test_id,
    })
    assert paper.status_code == 200, paper.text
    assert paper.json()["test"]["marksSubmissionAllowed"] is False
    assert paper.json()["test"]["readOnly"] is True

    marked = client.post("/api/student-tests/submit", json={
        "studentId": student_id, "password": "test-pass-123", "testId": test_id,
        "selfMarks": 84, "remarks": "checked after the window closed",
        # A client URL must not replace the backend-recorded sheet or reopen marks.
        "answerUrl": "https://example.invalid/not-the-recorded-sheet.pdf",
    })
    assert marked.status_code == 409, marked.text

    # Retrying the upload remains idempotent without reopening marks.
    retry = client.post("/api/student-tests/upload", json=payload)
    assert retry.status_code == 200, retry.text
    assert retry.json()["alreadyUploaded"] is True
    assert retry.json()["marksSubmissionAllowed"] is False

    # The explicit late-reopen path remains the only exception after closure.
    from db import LATE_TEST_UPLOAD_UNLOCKS
    asyncio.run(get_db()[LATE_TEST_UPLOAD_UNLOCKS].insert_one({
        "studentId": student_id, "testId": test_id, "status": "open",
    }))
    reopened = client.post("/api/student-tests/list", json={
        "studentId": student_id, "password": "test-pass-123",
    })
    reopened_test = next(item for item in reopened.json()["tests"] if item["testId"] == test_id)
    assert reopened_test["marksSubmissionAllowed"] is True
    assert reopened_test["lateSubmissionAllowed"] is True
    marked_after_reopen = client.post("/api/student-tests/submit", json={
        "studentId": student_id, "password": "test-pass-123", "testId": test_id,
        "selfMarks": 84, "remarks": "entered after mentor reopen",
    })
    assert marked_after_reopen.status_code == 200, marked_after_reopen.text
    assert marked_after_reopen.json()["answerUrl"] == uploaded.json()["url"]


def test_legacy_upload_does_not_extend_closed_window(client, mentor_headers):
    """Legacy timestamps do not override the confirmed window-end rule."""
    from db import ANSWER_SHEET_FILES

    test_id = "PAPER-LEGACY-ON-TIME"
    student_id = "UMP0013"
    _seed_paper_test(test_id)
    _seed_student(client, mentor_headers, student_id, "test-pass-123")

    async def seed_legacy_upload():
        db = get_db()
        await db[MENTOR_TESTS].update_one(
            {"testId": test_id},
            {"$set": {
                "window_start": "2026-01-01T00:00:00+00:00",
                "window_end": "2026-01-02T00:00:00+00:00",
                "paper_url": "https://example.test/paper.pdf",
            }},
        )
        await db[ANSWER_SHEET_FILES].insert_one({
            "fileId": "AS-legacy-on-time",
            "studentId": student_id,
            "testId": test_id,
            "filename": "legacy-on-time.pdf",
            "createdAt": "2026-01-01T12:00:00+00:00",
        })

    asyncio.run(seed_legacy_upload())
    listed = client.post("/api/student-tests/list", json={
        "studentId": student_id, "password": "test-pass-123",
    })
    listed_test = next(item for item in listed.json()["tests"] if item["testId"] == test_id)
    assert listed_test["marksSubmissionAllowed"] is False
    assert listed_test["lateSubmissionAllowed"] is False

    marked = client.post("/api/student-tests/submit", json={
        "studentId": student_id, "password": "test-pass-123", "testId": test_id,
        "selfMarks": 70, "remarks": "legacy on-time sheet",
        "answerUrl": "https://example.invalid/client-url.pdf",
    })
    assert marked.status_code == 409, marked.text


def test_open_paper_marks_require_stored_answer_sheet(client, mentor_headers):
    """An open window never turns a caller URL into upload proof."""
    test_id = "PAPER-OPEN-MISSING"
    student_id = "UMP0016"
    _seed_paper_test(test_id)
    _seed_student(client, mentor_headers, student_id, "test-pass-123")

    marked = client.post("/api/student-tests/submit", json={
        "studentId": student_id, "password": "test-pass-123", "testId": test_id,
        "selfMarks": 70, "remarks": "no stored sheet",
        "answerUrl": "https://example.invalid/client-url.pdf",
    })
    assert marked.status_code == 409, marked.text
    assert "answer sheet" in marked.json()["detail"].lower()

    listed = client.post("/api/student-tests/list", json={
        "studentId": student_id, "password": "test-pass-123",
    })
    listed_test = next(item for item in listed.json()["tests"] if item["testId"] == test_id)
    assert listed_test["answerSheetUploaded"] is False
    assert listed_test["marksSubmissionAllowed"] is False


def test_closed_window_metadata_without_server_file_cannot_use_client_url(client, mentor_headers):
    """A metadata row without a retrievable file is not submission proof."""
    from db import ANSWER_SHEET_FILES

    test_id = "PAPER-MISSING-FILE"
    student_id = "UMP0015"
    _seed_paper_test(test_id)
    _seed_student(client, mentor_headers, student_id, "test-pass-123")

    async def seed_closed_window_and_incomplete_upload():
        db = get_db()
        await db[MENTOR_TESTS].update_one(
            {"testId": test_id},
            {"$set": {
                "window_start": "2026-01-01T00:00:00+00:00",
                "window_end": "2026-01-02T00:00:00+00:00",
                "paper_url": "https://example.test/paper.pdf",
            }},
        )
        await db[ANSWER_SHEET_FILES].insert_one({
            "studentId": student_id,
            "testId": test_id,
            "filename": "missing-file.pdf",
            "createdAt": "2026-01-01T12:00:00+00:00",
            "uploadWindowState": "open",
        })

    asyncio.run(seed_closed_window_and_incomplete_upload())
    marked = client.post("/api/student-tests/submit", json={
        "studentId": student_id, "password": "test-pass-123", "testId": test_id,
        "selfMarks": 70, "remarks": "must not use a client URL",
        "answerUrl": "https://example.invalid/client-supplied-sheet.pdf",
    })
    assert marked.status_code == 409, marked.text

    login = {"studentId": student_id, "password": "test-pass-123"}
    listed = client.post("/api/student-tests/list", json=login)
    listed_test = next(item for item in listed.json()["tests"] if item["testId"] == test_id)
    assert listed_test["answerSheetUploaded"] is False
    assert listed_test["attempted"] is False
    assert listed_test["marksSubmissionAllowed"] is False
    paper = client.post("/api/student-tests/paper", json={**login, "testId": test_id})
    assert paper.status_code == 200, paper.text
    assert paper.json()["test"]["answerSheetUploaded"] is False
    assert paper.json()["test"]["marksSubmissionAllowed"] is False

    payload = {
        **login, "testId": test_id,
        "base64": base64.b64encode(b"replacement sheet").decode(),
        "mimeType": "application/pdf", "filename": "replacement.pdf",
    }
    rejected = client.post("/api/student-tests/upload", json=payload)
    assert rejected.status_code == 409, rejected.text

    # The mentor's explicit reopen still permits a real replacement upload and
    # the resulting marks submission; incomplete metadata does not consume it.
    from db import LATE_TEST_UPLOAD_UNLOCKS
    asyncio.run(get_db()[LATE_TEST_UPLOAD_UNLOCKS].insert_one({
        "studentId": student_id, "testId": test_id, "status": "open",
    }))
    accepted = client.post("/api/student-tests/upload", json=payload)
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["alreadyUploaded"] is False
    marked_after_reopen = client.post("/api/student-tests/submit", json={
        **login, "testId": test_id, "selfMarks": 70, "remarks": "reopened",
    })
    assert marked_after_reopen.status_code == 200, marked_after_reopen.text
    assert marked_after_reopen.json()["answerUrl"] == accepted.json()["url"]


def test_late_upload_without_reopen_does_not_unlock_marks(client, mentor_headers):
    """A closed-window sheet remains controlled by the mentor's one-time reopen."""
    from datetime import datetime, timedelta, timezone
    from db import LATE_TEST_UPLOAD_UNLOCKS

    test_id = "PAPER-LATE-NO-REOPEN"
    student_id = "UMP0014"
    _seed_paper_test(test_id)
    _seed_student(client, mentor_headers, student_id, "test-pass-123")

    async def close_window_and_reopen_once():
        db = get_db()
        await db[MENTOR_TESTS].update_one(
            {"testId": test_id},
            {"$set": {
                "window_start": (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat(),
                "window_end": (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat(),
                "paper_url": "https://example.test/paper.pdf",
            }},
        )
        await db[LATE_TEST_UPLOAD_UNLOCKS].insert_one({
            "studentId": student_id, "testId": test_id, "status": "open",
        })

    asyncio.run(close_window_and_reopen_once())
    payload = {
        "studentId": student_id,
        "password": "test-pass-123",
        "testId": test_id,
        "base64": base64.b64encode(b"late answers").decode(),
        "mimeType": "application/pdf",
        "filename": "late.pdf",
    }
    uploaded = client.post("/api/student-tests/upload", json=payload)
    assert uploaded.status_code == 200, uploaded.text

    # The upload was late and its one-time reopen was consumed. Removing that
    # permission must not turn the stored sheet into an on-time submission.
    asyncio.run(get_db()[LATE_TEST_UPLOAD_UNLOCKS].delete_one({
        "studentId": student_id, "testId": test_id,
    }))
    listed = client.post("/api/student-tests/list", json={
        "studentId": student_id, "password": "test-pass-123",
    })
    listed_test = next(item for item in listed.json()["tests"] if item["testId"] == test_id)
    assert listed_test["marksSubmissionAllowed"] is False
    assert listed_test["lateSubmissionAllowed"] is False

    marked = client.post("/api/student-tests/submit", json={
        "studentId": student_id, "password": "test-pass-123", "testId": test_id,
        "selfMarks": 60, "remarks": "must remain rejected",
        "answerUrl": "https://example.invalid/client-supplied-late-sheet.pdf",
    })
    assert marked.status_code == 409, marked.text


def test_open_paper_test_lists_upload_action_independent_of_session_end(client, mentor_headers):
    _seed_paper_test("PAPER-OPEN-UPLOAD")
    _seed_student(client, mentor_headers, "UMP0011", "test-pass-123")
    # A completed/ended timer session must not hide the answer-sheet action while
    # the regular upload window remains open.
    async def seed_ended_session():
        db = get_db()
        await db["student_test_sessions"].insert_one({
            "studentId": "UMP0011", "testId": "PAPER-OPEN-UPLOAD",
            "startedAt": 1_800_000_000_000, "endedAt": 1_800_000_300_000,
        })
    asyncio.run(seed_ended_session())

    result = client.post("/api/student-tests/list", json={
        "studentId": "UMP0011", "password": "test-pass-123",
    })
    assert result.status_code == 200, result.text
    test = next(item for item in result.json()["tests"] if item["testId"] == "PAPER-OPEN-UPLOAD")
    assert test["answerUploadAllowed"] is True
    assert test["lateUploadAllowed"] is False
    assert test["status"] == "open"


def test_closed_window_rejects_upload_until_mentor_reopens(client, mentor_headers):
    from datetime import datetime, timedelta, timezone
    from db import LATE_TEST_UPLOAD_UNLOCKS

    _seed_paper_test("PAPER-LATE")
    _seed_student(client, mentor_headers, "UMP0010", "test-pass-123")
    async def close_window():
        db = get_db()
        await db[MENTOR_TESTS].update_one(
            {"testId": "PAPER-LATE"},
            {"$set": {
                "window_end": (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(),
                "paper_url": "https://example.test/paper.pdf",
            }},
        )
    asyncio.run(close_window())
    payload = {
        "studentId": "UMP0010", "password": "test-pass-123", "testId": "PAPER-LATE",
        "base64": base64.b64encode(b"late sheet").decode(), "mimeType": "application/pdf",
    }
    rejected = client.post("/api/student-tests/upload", json=payload)
    assert rejected.status_code == 409

    async def reopen():
        await get_db()[LATE_TEST_UPLOAD_UNLOCKS].insert_one({
            "studentId": "UMP0010", "testId": "PAPER-LATE", "status": "open",
        })
    asyncio.run(reopen())
    accepted = client.post("/api/student-tests/upload", json=payload)
    assert accepted.status_code == 200, accepted.text

    async def assert_consumed():
        unlock = await get_db()[LATE_TEST_UPLOAD_UNLOCKS].find_one({"studentId": "UMP0010", "testId": "PAPER-LATE"})
        assert unlock["status"] == "submitted"
    asyncio.run(assert_consumed())

    # Reopening again after the one-time upload should unlock marks too, even
    # while the unlock document is open rather than submitted.
    async def reopen_marks_after_upload():
        await get_db()[LATE_TEST_UPLOAD_UNLOCKS].update_one(
            {"studentId": "UMP0010", "testId": "PAPER-LATE"},
            {"$set": {"status": "open"}},
        )
    asyncio.run(reopen_marks_after_upload())

    # A reopened, already-uploaded paper remains visible and writable for marks;
    # the upload was one-time, but self-evaluation is still allowed.
    listed = client.post("/api/student-tests/list", json={
        "studentId": "UMP0010", "password": "test-pass-123",
    })
    late_item = next(item for item in listed.json()["tests"] if item["testId"] == "PAPER-LATE")
    assert late_item["status"] == "open"
    assert late_item["lateSubmissionAllowed"] is True
    assert late_item["marksSubmissionAllowed"] is True
    assert late_item["answerUploadAllowed"] is False

    paper = client.post("/api/student-tests/paper", json={
        "studentId": "UMP0010", "password": "test-pass-123", "testId": "PAPER-LATE",
    })
    assert paper.status_code == 200, paper.text
    assert paper.json()["test"]["readOnly"] is False
    assert paper.json()["test"]["lateSubmissionAllowed"] is True
    assert paper.json()["test"]["marksSubmissionAllowed"] is True

    marks = client.post("/api/student-tests/submit", json={
        "studentId": "UMP0010", "password": "test-pass-123", "testId": "PAPER-LATE",
        "selfMarks": 68, "remarks": "late marks", "answers": {},
    })
    assert marks.status_code == 200, marks.text
    assert marks.json()["answerUrl"] == accepted.json()["url"]
    retry_upload = client.post("/api/student-tests/upload", json=payload)
    assert retry_upload.status_code == 200, retry_upload.text
    assert retry_upload.json()["alreadyUploaded"] is True
    assert retry_upload.json()["url"] == accepted.json()["url"]


def test_upload_rejects_wrong_password(client, mentor_headers):
    _seed_paper_test()
    _seed_student(client, mentor_headers, "UMP0002", "correct-pass")

    res = client.post("/api/student-tests/upload", json={
        "studentId": "UMP0002",
        "password": "wrong-password",
        "testId": "PAPER-001",
        "base64": base64.b64encode(b"data").decode(),
        "mimeType": "application/pdf",
        "filename": "x.pdf",
    })
    assert res.status_code == 401


def test_upload_rejects_unknown_test(client, mentor_headers):
    _seed_student(client, mentor_headers, "UMP0003", "pass-123")

    res = client.post("/api/student-tests/upload", json={
        "studentId": "UMP0003",
        "password": "pass-123",
        "testId": "NO-SUCH-TEST",
        "base64": base64.b64encode(b"data").decode(),
        "mimeType": "application/pdf",
        "filename": "x.pdf",
    })
    assert res.status_code == 404


def test_upload_rejects_bad_mime(client, mentor_headers):
    _seed_paper_test()
    _seed_student(client, mentor_headers, "UMP0004", "pass-123")

    res = client.post("/api/student-tests/upload", json={
        "studentId": "UMP0004",
        "password": "pass-123",
        "testId": "PAPER-001",
        "base64": base64.b64encode(b"data").decode(),
        "mimeType": "application/exe",
        "filename": "virus.exe",
    })
    assert res.status_code == 415


def test_retrieve_requires_auth(client, mentor_headers):
    _seed_paper_test()
    _seed_student(client, mentor_headers, "UMP0005", "pass-123")

    # Upload first
    res = client.post("/api/student-tests/upload", json={
        "studentId": "UMP0005",
        "password": "pass-123",
        "testId": "PAPER-001",
        "base64": base64.b64encode(b"data").decode(),
        "mimeType": "application/pdf",
        "filename": "x.pdf",
    })
    assert res.status_code == 200
    file_id = res.json()["fileId"]

    # No auth → 401
    res2 = client.get(f"/api/student-tests/answer-sheet/{file_id}")
    assert res2.status_code == 401

    # Wrong student → 403
    res3 = client.get(f"/api/student-tests/answer-sheet/{file_id}", headers={
        "X-Student-Id": "UMP9999",
        "X-Session-Password": "pass-123",
    })
    assert res3.status_code == 403


def test_retrieve_as_mentor(client, mentor_headers):
    """Mentor JWT can retrieve any answer sheet."""
    _seed_paper_test()
    _seed_student(client, mentor_headers, "UMP0006", "pass-123")

    res = client.post("/api/student-tests/upload", json={
        "studentId": "UMP0006",
        "password": "pass-123",
        "testId": "PAPER-001",
        "base64": base64.b64encode(b"mentor-view-data").decode(),
        "mimeType": "application/pdf",
        "filename": "x.pdf",
    })
    assert res.status_code == 200
    file_id = res.json()["fileId"]

    res2 = client.get(f"/api/student-tests/answer-sheet/{file_id}", headers=mentor_headers)
    assert res2.status_code == 200
    assert res2.content == b"mentor-view-data"


def test_retrieve_unknown_file(client, mentor_headers):
    res = client.get("/api/student-tests/answer-sheet/AS-NOPE", headers=mentor_headers)
    assert res.status_code == 404


def test_upload_and_submission_reject_closed_test(client, mentor_headers):
    """A closed test remains readable elsewhere, but students cannot upload or submit."""
    from db import MENTOR_TESTS, get_db
    import asyncio

    _seed_paper_test("PAPER-CLOSED")
    _seed_student(client, mentor_headers, "UMP0008", "pass-123")

    async def _close_window():
        await get_db()[MENTOR_TESTS].update_one(
            {"testId": "PAPER-CLOSED"},
            {"$set": {"window_start": "2020-01-01T00:00", "window_end": "2020-01-02T00:00"}},
        )
    asyncio.run(_close_window())

    upload = client.post("/api/student-tests/upload", json={
        "studentId": "UMP0008", "password": "pass-123", "testId": "PAPER-CLOSED",
        "base64": base64.b64encode(b"answers").decode(), "mimeType": "application/pdf", "filename": "answers.pdf",
    })
    assert upload.status_code == 409
    assert "band" in upload.json()["detail"]

    submit = client.post("/api/student-tests/submit", json={
        "studentId": "UMP0008", "password": "pass-123", "testId": "PAPER-CLOSED",
        "selfMarks": 50, "remarks": "checked", "answerUrl": "https://example.invalid/answer.pdf",
        "answers": {}, "durationSeconds": 60,
    })
    assert submit.status_code == 409
    assert "band" in submit.json()["detail"]


def test_upload_rejects_oversized_file(client, mentor_headers, monkeypatch):
    import routers.student_tests as student_tests_mod

    _seed_paper_test()
    _seed_student(client, mentor_headers, "UMP0007", "pass-123")

    # Cap now sits at the single-request transport ceiling (20 MB); shrink it
    # to prove the guard still fires (bigger files go through /api/uploads).
    monkeypatch.setattr(student_tests_mod, "MAX_UPLOAD_BYTES", 8)
    big = b"x" * (11 * 1024 * 1024)
    res = client.post("/api/student-tests/upload", json={
        "studentId": "UMP0007",
        "password": "pass-123",
        "testId": "PAPER-001",
        "base64": base64.b64encode(big).decode(),
        "mimeType": "application/pdf",
        "filename": "big.pdf",
    })
    assert res.status_code == 413
    assert "Single-request" in res.json()["detail"]
