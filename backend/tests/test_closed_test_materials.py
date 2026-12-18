"""Closed mentor-test windows, audience filtering, and Materials paper pairs."""
import asyncio
from datetime import datetime, timedelta, timezone

from db import ANALYTICS_TEST_HISTORY, MENTOR_TESTS, STUDENT_ACCESS_EVENTS, get_db

STUDENT_ID = "UMP0674"
PASSWORD = "closed-window-fixture"
BATCH = "Before Result Batch 1"
GROUP = "Group 1"
CHAPTER = "Ch 13 — Amalgamation of Companies"


def _run(coro):
    return asyncio.run(coro)


def _iso(stamp):
    return stamp.astimezone(timezone.utc).isoformat(timespec="minutes")


def _test(test_id, title, now, *, start_delta=-2, end_delta=-1, batch=BATCH, group=GROUP, **fields):
    return {
        "testId": test_id,
        "title": title,
        "kind": "paper-test",
        "subject": "Accounts",
        "chapters": [CHAPTER],
        "batch": batch,
        "group": group,
        "published": True,
        "window_start": _iso(now + timedelta(hours=start_delta)),
        "window_end": _iso(now + timedelta(hours=end_delta)),
        "createdAt": int(now.timestamp() * 1000),
        **fields,
    }


def test_closed_tests_stay_listed_but_only_their_paper_pair_enters_materials(client, mentor_headers, monkeypatch):
    imported = client.post(
        "/api/student-auth/import",
        headers=mentor_headers,
        json={"students": [{
            "studentId": STUDENT_ID,
            "password": PASSWORD,
            "studentName": "Closed Window Fixture",
            "attempt": "Jan 2027",
            "batch": BATCH,
            "group": GROUP,
        }]},
    )
    assert imported.status_code == 200, imported.text
    now = datetime.now(timezone.utc)

    async def seed():
        db = get_db()
        await db[MENTOR_TESTS].insert_many([
            _test(
                "CLOSED-SUBMITTED", "AS 13 submitted", now,
                paper_url="https://drive.google.com/file/d/qp-submitted/view",
                answer_sheet_text="Answer key: debit the asset account.",
            ),
            _test(
                "CLOSED-NOT-SUBMITTED", "AS 13 not submitted", now,
                paper_url="https://drive.google.com/file/d/qp-not-submitted/view",
                answer_sheet_url="https://drive.google.com/file/d/as-not-submitted/view",
            ),
            _test(
                "OPEN-NOT-SUBMITTED", "Open test", now,
                start_delta=-1, end_delta=1,
                paper_url="https://drive.google.com/file/d/qp-open/view",
                answer_sheet_url="https://drive.google.com/file/d/as-open/view",
            ),
            _test(
                "UPCOMING-NOT-SUBMITTED", "Upcoming test", now,
                start_delta=1, end_delta=2,
                paper_url="https://drive.google.com/file/d/qp-upcoming/view",
                answer_sheet_url="https://drive.google.com/file/d/as-upcoming/view",
            ),
            _test(
                "CLOSED-WRONG-BATCH", "Another batch", now,
                batch="After Result Batch 2",
                paper_url="https://drive.google.com/file/d/qp-other-batch/view",
                answer_sheet_url="https://drive.google.com/file/d/as-other-batch/view",
            ),
            _test(
                "CLOSED-WRONG-GROUP", "Another group", now,
                group="Group 2",
                paper_url="https://drive.google.com/file/d/qp-other-group/view",
                answer_sheet_url="https://drive.google.com/file/d/as-other-group/view",
            ),
        ])
        await db[ANALYTICS_TEST_HISTORY].insert_one({
            "id": f"mentor-test:CLOSED-SUBMITTED:{STUDENT_ID}",
            "studentId": STUDENT_ID,
            "testId": "CLOSED-SUBMITTED",
            "kind": "paper-test",
            "at": _iso(now),
            "at_ms": int(now.timestamp() * 1000),
            "score": 72,
            "total": 100,
        })

    _run(seed())
    student_headers = {"X-Student-Id": STUDENT_ID, "X-Session-Password": PASSWORD}

    listed = client.post(
        "/api/student-tests/list",
        json={"studentId": STUDENT_ID, "password": PASSWORD},
    )
    assert listed.status_code == 200, listed.text
    by_id = {item["testId"]: item for item in listed.json()["tests"]}
    assert by_id["CLOSED-SUBMITTED"]["status"] == "closed"
    assert by_id["CLOSED-SUBMITTED"]["attempted"] is True
    assert by_id["CLOSED-NOT-SUBMITTED"]["status"] == "closed"
    assert by_id["CLOSED-NOT-SUBMITTED"]["attempted"] is False
    assert by_id["OPEN-NOT-SUBMITTED"]["status"] == "open"
    assert by_id["UPCOMING-NOT-SUBMITTED"]["status"] == "upcoming"
    assert "CLOSED-WRONG-BATCH" not in by_id
    assert "CLOSED-WRONG-GROUP" not in by_id

    materials = client.post(
        "/api/student-dashboard/get",
        headers=student_headers,
        json={"action": "notes.listForStudent", "payload": {"studentId": STUDENT_ID}},
    )
    assert materials.status_code == 200, materials.text
    assert materials.json()["found"] is True
    rows = materials.json()["result"]
    assert {row["testId"] for row in rows} == {"CLOSED-SUBMITTED", "CLOSED-NOT-SUBMITTED"}
    for test_id in ("CLOSED-SUBMITTED", "CLOSED-NOT-SUBMITTED"):
        pair = [row for row in rows if row["testId"] == test_id]
        assert {row["materialType"] for row in pair} == {"question-paper", "answer-paper"}
        assert {row["chapter"] for row in pair} == {CHAPTER}
        assert {row["category"] for row in pair} == {"Mentor Tests"}
    answer_key = next(row for row in rows if row["testId"] == "CLOSED-SUBMITTED" and row["materialType"] == "answer-paper")
    assert answer_key["textContent"] == "Answer key: debit the asset account."

    question_paper = next(row for row in rows if row["testId"] == "CLOSED-SUBMITTED" and row["materialType"] == "question-paper")
    assert question_paper["fileId"] == "qp-submitted"

    class DriveResponse:
        status_code = 200
        headers = {"Content-Type": "application/pdf"}

        def iter_content(self, chunk_size=0):
            yield b"%PDF-1.7\nclosed test paper\n%%EOF"

        def close(self):
            pass

    monkeypatch.setattr("routers.notes_inbox._drive_headers", lambda: {"Authorization": "Bearer test"})
    monkeypatch.setattr("routers.student_dashboard.requests.get", lambda *args, **kwargs: DriveResponse())

    # The closed QP has to be present in the visible virtual material rows and
    # can then be streamed by the protected PDF endpoint.
    closed_pdf = client.get("/api/student-dashboard/notes/file/qp-submitted", headers=student_headers)
    assert closed_pdf.status_code == 200, closed_pdf.text
    assert closed_pdf.content.startswith(b"%PDF-")

    # Tests screen QPs must also open during an active window, before they are
    # added to the closed-test Materials list.
    active_pdf = client.get("/api/student-dashboard/notes/file/qp-open", headers=student_headers)
    assert active_pdf.status_code == 200, active_pdf.text
    assert active_pdf.content.startswith(b"%PDF-")
    active_answer_sheet = client.get("/api/student-dashboard/notes/file/as-open", headers=student_headers)
    assert active_answer_sheet.status_code == 200, active_answer_sheet.text
    assert active_answer_sheet.content.startswith(b"%PDF-")

    # An attachment from another group remains hidden.
    hidden_pdf = client.get("/api/student-dashboard/notes/file/qp-other-group", headers=student_headers)
    assert hidden_pdf.status_code == 404


def test_materials_respects_the_student_makeup_shift_before_releasing_papers(client, mentor_headers):
    imported = client.post(
        "/api/student-auth/import",
        headers=mentor_headers,
        json={"students": [{
            "studentId": STUDENT_ID,
            "password": PASSWORD,
            "studentName": "Closed Window Fixture",
            "attempt": "Jan 2027",
            "batch": BATCH,
            "group": GROUP,
        }]},
    )
    assert imported.status_code == 200, imported.text
    now = datetime.now(timezone.utc)

    async def seed():
        db = get_db()
        await db[MENTOR_TESTS].insert_one(_test(
            "MAKEUP-MATERIAL-WINDOW", "Makeup-window test", now,
            start_delta=-4, end_delta=-0.1,
            paper_url="https://drive.google.com/file/d/qp-makeup/view",
            answer_sheet_url="https://drive.google.com/file/d/as-makeup/view",
        ))
        await db[STUDENT_ACCESS_EVENTS].insert_many([
            {"studentId": STUDENT_ID, "enabled": False, "at": (now - timedelta(hours=3)).isoformat()},
            {"studentId": STUDENT_ID, "enabled": True, "at": (now - timedelta(hours=2)).isoformat()},
        ])

    _run(seed())
    listed = client.post(
        "/api/student-tests/list",
        json={"studentId": STUDENT_ID, "password": PASSWORD},
    )
    assert listed.status_code == 200, listed.text
    test = next(row for row in listed.json()["tests"] if row["testId"] == "MAKEUP-MATERIAL-WINDOW")
    assert test["makeup"] is True
    assert test["status"] == "open"

    materials = client.post(
        "/api/student-dashboard/get",
        headers={"X-Student-Id": STUDENT_ID, "X-Session-Password": PASSWORD},
        json={"action": "notes.listForStudent", "payload": {"studentId": STUDENT_ID}},
    )
    assert materials.status_code == 200, materials.text
    assert not [row for row in materials.json().get("result", []) if row.get("testId") == "MAKEUP-MATERIAL-WINDOW"]


def test_new_test_materials_appear_under_the_chapter_selected_at_creation(client, mentor_headers):
    imported = client.post(
        "/api/student-auth/import",
        headers=mentor_headers,
        json={"students": [{
            "studentId": STUDENT_ID,
            "password": PASSWORD,
            "studentName": "Closed Window Fixture",
            "attempt": "Jan 2027",
            "batch": BATCH,
            "group": GROUP,
        }]},
    )
    assert imported.status_code == 200, imported.text
    now = datetime.now(timezone.utc)
    chapter = "Ch 13 — Amalgamation of Companies"
    created = client.post(
        "/api/mentor/tests",
        headers=mentor_headers,
        json={
            "title": "",
            "kind": "paper-test",
            "subject": "Accounts",
            "chapters": [chapter],
            "batch": BATCH,
            "group": GROUP,
            "window_start": _iso(now - timedelta(hours=2)),
            "window_end": _iso(now - timedelta(hours=1)),
            "paper_url": "https://drive.google.com/file/d/selected-chapter-qp/view",
            "answer_sheet_url": "https://drive.google.com/file/d/selected-chapter-as/view",
        },
    )
    assert created.status_code == 201, created.text
    test = created.json()["test"]
    assert test["title"] == f"Practice test — {chapter}"
    assert test["chapters"] == [chapter]

    async def publish_for_student_materials():
        db = get_db()
        await db[MENTOR_TESTS].update_one({"testId": test["testId"]}, {"$set": {"published": True}})

    _run(publish_for_student_materials())
    materials = client.post(
        "/api/student-dashboard/get",
        headers={"X-Student-Id": STUDENT_ID, "X-Session-Password": PASSWORD},
        json={"action": "notes.listForStudent", "payload": {"studentId": STUDENT_ID}},
    )
    assert materials.status_code == 200, materials.text
    rows = [row for row in materials.json()["result"] if row.get("testId") == test["testId"]]
    assert {row["chapter"] for row in rows} == {chapter}
    assert {row["materialType"] for row in rows} == {"question-paper", "answer-paper"}


# --------------------------------------------------------------------------- #
# a closed window still shows the paper (owner, 14-Dec-2026)
# --------------------------------------------------------------------------- #
def test_closed_test_still_serves_its_question_paper_read_only(client, mentor_headers, monkeypatch):
    """Closing the window stops the attempt, not the reading.

    The closed test deliberately stays in the student's list. Before, that entry opened
    a 409 wall - the list advertised a test whose paper could not be opened. Now the
    paper is served with readOnly=true so the client can render it without an attempt
    form, while the deadline still governs marking.
    """
    imported = client.post(
        "/api/student-auth/import",
        headers=mentor_headers,
        json={"students": [{
            "studentId": STUDENT_ID,
            "password": PASSWORD,
            "studentName": "Closed Window Fixture",
            "attempt": "Jan 2027",
            "batch": BATCH,
            "group": GROUP,
        }]},
    )
    assert imported.status_code == 200, imported.text
    now = datetime.now(timezone.utc)

    async def seed():
        db = get_db()
        await db[MENTOR_TESTS].insert_one(_test(
            "CLOSED-PAPER-OPEN", "AS 13 closed but readable", now,
            paper_url="https://drive.google.com/file/d/qp-closed/view",
            answer_sheet_url="https://drive.google.com/file/d/as-closed/view",
        ))

    _run(seed())

    listed = client.post("/api/student-tests/list", json={"studentId": STUDENT_ID, "password": PASSWORD})
    assert listed.status_code == 200, listed.text
    item = next(row for row in listed.json()["tests"] if row["testId"] == "CLOSED-PAPER-OPEN")
    assert item["status"] == "closed"
    # the list carries the link up front, so a closed card needs no second round trip
    assert "qp-closed" in item["paperUrl"]
    assert "as-closed" in item["answerSheetUrl"]

    paper = client.post(
        "/api/student-tests/paper",
        json={"studentId": STUDENT_ID, "password": PASSWORD, "testId": "CLOSED-PAPER-OPEN"},
    )
    assert paper.status_code == 200, paper.text
    body = paper.json()
    assert body["test"]["readOnly"] is True
    assert body["test"]["status"] == "closed"
    assert "qp-closed" in body["test"]["paperUrl"]
    assert "as-closed" in body["test"]["answerSheetUrl"]


def test_open_test_paper_is_not_read_only(client, mentor_headers, monkeypatch):
    """readOnly must mean "window closed", never leak onto a live test."""
    imported = client.post(
        "/api/student-auth/import",
        headers=mentor_headers,
        json={"students": [{
            "studentId": STUDENT_ID,
            "password": PASSWORD,
            "studentName": "Closed Window Fixture",
            "attempt": "Jan 2027",
            "batch": BATCH,
            "group": GROUP,
        }]},
    )
    assert imported.status_code == 200, imported.text
    now = datetime.now(timezone.utc)

    async def seed():
        db = get_db()
        await db[MENTOR_TESTS].insert_one(_test(
            "OPEN-PAPER", "AS 14 still live", now,
            start_delta=-1, end_delta=5,
            paper_url="https://drive.google.com/file/d/qp-open/view",
        ))

    _run(seed())

    paper = client.post(
        "/api/student-tests/paper",
        json={"studentId": STUDENT_ID, "password": PASSWORD, "testId": "OPEN-PAPER"},
    )
    assert paper.status_code == 200, paper.text
    assert paper.json()["test"]["readOnly"] is False
    assert paper.json()["test"]["status"] == "open"


def test_a_test_with_no_window_is_never_finished():
    """No window_end means always open - it must not be filed under 'Finished'."""
    from routers.test_history import _window_finished

    now = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
    assert _window_finished({"window_end": ""}, now) is False
    assert _window_finished({}, now) is False
    assert _window_finished({"window_end": "2026-12-13T10:00"}, now) is True
    assert _window_finished({"window_end": "2026-12-15T10:00"}, now) is False
