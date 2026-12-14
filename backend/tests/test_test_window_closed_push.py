"""Closed test windows announce themselves, once, to the people who still owe one.

A closed test stays in the student's list on purpose so the question paper can still be
read (owner, 14-Dec-2026). The side effect is that the deadline passes silently. This
job is the announcement - and because it is a push to real devices, the rules around it
matter more than the message itself:

  * one message per test per day, so a restart cannot double-send;
  * never for a test that closed long ago (shipping this must not wake the whole batch
    about exams from last month);
  * only students in the test's own audience, and only those who did NOT submit;
  * nothing at all when push is not configured, or during quiet hours.
"""
import asyncio
import datetime as dt
from datetime import datetime, timedelta

import pytest

IST = dt.timezone(timedelta(hours=5, minutes=30))

import push as push_service  # noqa: E402
import push_scheduler as ps  # noqa: E402
from db import get_db, reset_db  # noqa: E402

BATCH = "After Result Batch 1"


def _run(coro):
    return asyncio.run(coro)


def _stamp(when):
    return when.astimezone(IST).strftime("%Y-%m-%dT%H:%M")


@pytest.fixture(autouse=True)
def _clean_db():
    _run(reset_db())
    yield
    _run(reset_db())


@pytest.fixture
def sent(monkeypatch):
    """Capture pushes instead of hitting FCM, and pretend push is configured."""
    got: list[dict] = []

    async def fake_push_to_students(student_ids, title, body, *, link="", tag="", throttle_s=0.15):
        for sid in student_ids:
            got.append({"studentId": sid, "title": title, "body": body, "tag": tag})
        return len(got)

    monkeypatch.setattr(push_service, "push_to_students", fake_push_to_students)
    monkeypatch.setattr(push_service, "configured", lambda: True)
    return got


def _seed_students(ids=None):
    ids = ids or ["UMP3001", "UMP3002", "UMP3003"]

    async def go():
        db = get_db()
        await db["student_accounts"].insert_many([
            {"studentId": sid, "studentName": f"Student {sid}", "batch": BATCH,
             "group": "Group 1", "removedAt": None}
            for sid in ids
        ])

    _run(go())
    return ids


def _seed_test(window_end, *, test_id="MT-CLOSE-1", title="Accounts test 1", groups=None, batches=None):
    async def go():
        db = get_db()
        await db["mentor_tests"].insert_one({
            "testId": test_id,
            "title": title,
            "kind": "paper-test",
            "published": True,
            "batch": BATCH,
            "group": groups or "Group 1",
            **({"groups": groups} if isinstance(groups, list) else {}),
            **({"batches": batches} if isinstance(batches, list) else {}),
            "window_start": _stamp(window_end - timedelta(hours=2)),
            "window_end": _stamp(window_end),
        })

    _run(go())


def _submitted(student_id, test_id="MT-CLOSE-1"):
    async def go():
        db = get_db()
        await db["analytics_test_history"].insert_one({
            "studentId": student_id, "testId": test_id, "at": "2026-12-14T09:00",
            "at_ms": 1, "score": 10, "total": 20,
        })

    _run(go())


def _noon_after(window_end):
    """A tick shortly after the window closed - the normal case."""
    return window_end + timedelta(minutes=5)


def test_the_people_who_did_not_submit_are_told(sent):
    ids = _seed_students()
    end = datetime(2026, 12, 14, 10, 0, tzinfo=IST)
    _seed_test(end)
    _submitted(ids[0])          # this one already handed it in

    _run(ps._job_test_window_closed(_noon_after(end)))

    told = sorted(row["studentId"] for row in sent)
    assert told == ["UMP3002", "UMP3003"], "only the students who did not submit"
    assert all(row["title"] == "Test window band ho gayi" for row in sent)
    assert "Question paper ab bhi khulega" in sent[0]["body"]


def test_an_open_window_says_nothing(sent):
    _seed_students()
    end = datetime(2026, 12, 14, 10, 0, tzinfo=IST)
    _seed_test(end)

    # still inside the window
    _run(ps._job_test_window_closed(end - timedelta(minutes=30)))
    assert sent == []


def test_a_long_closed_test_is_not_re_announced(sent):
    """Shipping this must not notify anyone about exams from last week."""
    _seed_students()
    end = datetime(2026, 12, 10, 10, 0, tzinfo=IST)
    _seed_test(end)

    _run(ps._job_test_window_closed(datetime(2026, 12, 14, 12, 0, tzinfo=IST)))
    assert sent == [], "closed four days ago: outside the catch-up window"


def test_it_is_sent_once_even_if_the_scheduler_runs_again(sent):
    _seed_students()
    end = datetime(2026, 12, 14, 10, 0, tzinfo=IST)
    _seed_test(end)

    tick = _noon_after(end)
    _run(ps._job_test_window_closed(tick))
    first = len(sent)
    assert first == 3

    _run(ps._job_test_window_closed(tick + timedelta(minutes=1)))
    _run(ps._job_test_window_closed(tick + timedelta(minutes=5)))
    assert len(sent) == first, "a restart or a second tick must not double-send"


def test_everyone_submitted_means_no_message(sent):
    ids = _seed_students()
    end = datetime(2026, 12, 14, 10, 0, tzinfo=IST)
    _seed_test(end)
    for sid in ids:
        _submitted(sid)

    _run(ps._job_test_window_closed(_noon_after(end)))
    assert sent == []


def test_only_the_tests_own_audience_is_told(sent):
    """A Group 2 student must not be woken by a Group 1 test."""
    async def go():
        db = get_db()
        await db["student_accounts"].insert_many([
            {"studentId": "UMP3001", "studentName": "G1", "batch": BATCH, "group": "Group 1", "removedAt": None},
            {"studentId": "UMP3004", "studentName": "G2", "batch": BATCH, "group": "Group 2", "removedAt": None},
        ])

    _run(go())
    end = datetime(2026, 12, 14, 10, 0, tzinfo=IST)
    _seed_test(end, groups="Group 1")

    _run(ps._job_test_window_closed(_noon_after(end)))
    assert sorted(row["studentId"] for row in sent) == ["UMP3001"]


def test_a_test_with_no_window_never_closes(sent):
    _seed_students()

    async def go():
        db = get_db()
        await db["mentor_tests"].insert_one({
            "testId": "MT-ALWAYS", "title": "Always open", "published": True,
            "batch": BATCH, "group": "Group 1", "window_end": "",
        })

    _run(go())
    _run(ps._job_test_window_closed(datetime(2026, 12, 14, 12, 0, tzinfo=IST)))
    assert sent == []


def test_nothing_is_sent_when_push_is_not_configured(sent, monkeypatch):
    monkeypatch.setattr(push_service, "configured", lambda: False)
    _seed_students()
    end = datetime(2026, 12, 14, 10, 0, tzinfo=IST)
    _seed_test(end)

    _run(ps._job_test_window_closed(_noon_after(end)))
    assert sent == []


def test_a_removed_student_is_not_notified(sent):
    async def go():
        db = get_db()
        await db["student_accounts"].insert_many([
            {"studentId": "UMP3001", "studentName": "Active", "batch": BATCH, "group": "Group 1", "removedAt": None},
            {"studentId": "UMP3009", "studentName": "Removed", "batch": BATCH, "group": "Group 1",
             "removedAt": "2026-11-01T00:00:00"},
        ])

    _run(go())
    end = datetime(2026, 12, 14, 10, 0, tzinfo=IST)
    _seed_test(end)

    _run(ps._job_test_window_closed(_noon_after(end)))
    assert sorted(row["studentId"] for row in sent) == ["UMP3001"]


def test_an_unreadable_window_end_is_skipped_not_guessed(sent):
    _seed_students()

    async def go():
        db = get_db()
        await db["mentor_tests"].insert_one({
            "testId": "MT-BAD", "title": "Bad window", "published": True,
            "batch": BATCH, "group": "Group 1", "window_end": "not-a-date",
        })

    _run(go())
    _run(ps._job_test_window_closed(datetime(2026, 12, 14, 12, 0, tzinfo=IST)))
    assert sent == []
