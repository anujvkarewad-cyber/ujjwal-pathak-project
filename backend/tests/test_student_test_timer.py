"""Per-student Start Test / End Test timing endpoints."""
import asyncio

from db import MENTOR_TESTS, get_db

SID = "UMPTIMER1"
PASSWORD = "timer-fixture-password"


def _run(coro):
    return asyncio.run(coro)


def test_start_is_idempotent_and_end_persists_elapsed_time(client, mentor_headers):
    imported = client.post(
        "/api/student-auth/import",
        headers=mentor_headers,
        json={"students": [{
            "studentId": SID, "password": PASSWORD, "studentName": "Timer Fixture",
            "attempt": "Jan 2027", "batch": "Timer Batch", "group": "Group 1",
        }]},
    )
    assert imported.status_code == 200, imported.text

    async def seed():
        await get_db()[MENTOR_TESTS].insert_one({
            "testId": "TIMER-TEST", "title": "Timer test", "published": True,
            "kind": "paper-test", "batch": "Timer Batch", "group": "Group 1",
            "duration_minutes": 50,
        })
    _run(seed())
    body = {"studentId": SID, "password": PASSWORD, "testId": "TIMER-TEST"}

    first = client.post("/api/student-tests/start", json=body)
    assert first.status_code == 200, first.text
    resumed = client.post("/api/student-tests/start", json=body)
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["startedAt"] == first.json()["startedAt"]
    assert resumed.json()["durationMinutes"] == 50

    ended = client.post("/api/student-tests/end", json=body)
    assert ended.status_code == 200, ended.text
    repeated_end = client.post("/api/student-tests/end", json=body)
    assert repeated_end.json()["endedAt"] == ended.json()["endedAt"]
    assert repeated_end.json()["elapsedSeconds"] >= 0

    cannot_restart = client.post("/api/student-tests/start", json=body)
    assert cannot_restart.status_code == 409
