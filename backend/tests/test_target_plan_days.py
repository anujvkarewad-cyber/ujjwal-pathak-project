"""GET /api/ai/target-plan-days — the app's day strip (synthetic data only).

The installed Android app has always called this endpoint from the Daily Target
screen. It was never implemented, so every open returned 404 (93 times in 24 h
on 03-04 Nov 2026). These tests pin the contract the app expects.
"""
import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from auth import hash_password

IST = timezone(timedelta(hours=5, minutes=30))
def _today_ist():
    return datetime.now(IST).date()

SID = "LOCAL_PLAN_1"
PASSWORD = "local-synthetic-password"
HEADERS = {"X-Student-Id": SID, "X-Session-Password": PASSWORD}


@pytest.fixture
def client():
    from server import app
    return TestClient(app)


@pytest.fixture
def seeded():
    from db import STUDENT_ACCOUNTS, get_db

    today = _today_ist()

    async def setup():
        db = get_db()
        await db[STUDENT_ACCOUNTS].update_one(
            {"studentId": SID},
            {"$set": {"studentId": SID, "passwordHash": hash_password(PASSWORD),
                      "batch": "LOCAL BATCH", "group": "Group 1",
                      "attempt": "Jan 2027", "accessEnabled": True}},
            upsert=True,
        )
        for day in (1, 2, 3):
            await db["daily_targets"].update_one(
                {"_id": f"plan-day-{day}"},
                {"$set": {"_id": f"plan-day-{day}", "id": f"plan-day-{day}", "active": True,
                          "attempt": "Jan 2027", "batch": "LOCAL BATCH", "group": "Group 1",
                          "planId": "tp-local", "planDay": day, "subject": "Accounts",
                          "startDate": (today + timedelta(days=day - 1)).isoformat(),
                          "endDate": (today + timedelta(days=day - 1)).isoformat(),
                          "tasks": [{"id": f"d{day}-a", "label": f"Day {day} A", "detail": "ch1", "kind": "chapter"},
                                    {"id": f"d{day}-b", "label": f"Day {day} B", "detail": "ch2", "kind": "chapter"}]}},
                upsert=True,
            )
        await db["daily_target_done"].update_one(
            {"studentId": SID, "date": today.isoformat(), "taskId": "d1-a"},
            {"$set": {"doneAt": "synthetic"}}, upsert=True,
        )

    asyncio.run(setup())
    return SID


def test_endpoint_is_registered(client):
    assert "get" in client.get("/openapi.json").json()["paths"]["/api/ai/target-plan-days"]


def test_returns_every_published_day_with_ticks(client, seeded):
    res = client.get(f"/api/ai/target-plan-days?studentId={seeded}", headers=HEADERS)
    assert res.status_code == 200
    body = res.json()
    assert body["today"] == _today_ist().isoformat()
    assert [d["day"] for d in body["days"]] == [1, 2, 3]
    assert body["days"][0]["isToday"] is True
    assert body["days"][1]["isToday"] is False
    done = {t["id"]: t["done"] for t in body["days"][0]["tasks"]}
    assert done == {"d1-a": True, "d1-b": False}
    # past days stay visible once the plan is longer than today
    assert all(d["date"] for d in body["days"])


def test_requires_the_owning_session(client, seeded):
    assert client.get(f"/api/ai/target-plan-days?studentId={seeded}").status_code == 401
    assert client.get("/api/ai/target-plan-days?studentId=UMP9999", headers=HEADERS).status_code == 403


def test_student_without_targets_gets_an_empty_list(client, seeded):
    from db import STUDENT_ACCOUNTS, get_db

    other = "LOCAL_PLAN_2"

    async def setup():
        await get_db()[STUDENT_ACCOUNTS].update_one(
            {"studentId": other},
            {"$set": {"studentId": other, "passwordHash": hash_password(PASSWORD),
                      "batch": "NO SUCH BATCH", "group": "Group 1",
                      "attempt": "Jan 2027", "accessEnabled": True}},
            upsert=True,
        )

    asyncio.run(setup())
    res = client.get(f"/api/ai/target-plan-days?studentId={other}",
                     headers={"X-Student-Id": other, "X-Session-Password": PASSWORD})
    assert res.status_code == 200
    assert res.json()["days"] == []


def _publish(group, batch, day, plan_id="tp-aud", subject="Accounts"):
    async def run():
        from db import get_db
        await get_db()["daily_targets"].update_one(
            {"_id": f"{plan_id}-{batch}-{group}-{day}"},
            {"$set": {"_id": f"{plan_id}-{batch}-{group}-{day}", "id": f"{plan_id}-{group}-{day}",
                      "active": True, "attempt": "Jan 2027", "batch": batch, "group": group,
                      "planId": plan_id, "planDay": day, "subject": subject,
                      "startDate": _today_ist().isoformat(), "endDate": _today_ist().isoformat(),
                      "tasks": [{"id": f"{plan_id}-{group}-d{day}", "label": "task", "detail": "",
                                 "kind": "chapter"}]}},
            upsert=True,
        )
    asyncio.run(run())


def _student(sid, group, batch):
    async def run():
        from db import STUDENT_ACCOUNTS, get_db
        await get_db()[STUDENT_ACCOUNTS].update_one(
            {"studentId": sid},
            {"$set": {"studentId": sid, "passwordHash": hash_password(PASSWORD),
                      "batch": batch, "group": group, "attempt": "Jan 2027", "accessEnabled": True}},
            upsert=True,
        )
    asyncio.run(run())


def test_a_both_groups_plan_reaches_group1_and_group2_of_that_batch_only(client):
    """One batch plan published as "Both Groups" is that batch's target for G1 and G2.

    After Result Batch 1 had 34 students with a target and 177 without, purely
    because the plan carried the "Both Groups" label.

    The subject is "All" here on purpose: a "Both Groups" plan publishes EVERY
    subject, and a student only ever sees the papers of their own group (the
    rule pinned in test_target_audience_and_days.py - a Group 2 student must
    not be shown Advanced Accounting / Taxation). This test pins the GROUP
    routing; the paper routing is pinned there.
    """
    batch = "ARB1-AUDIENCE"
    _student("AUD-G1", "Group 1", batch)
    _student("AUD-G2", "Group 2", batch)
    _student("AUD-OTHER", "Group 1", "SOME OTHER BATCH")
    _publish("Both", batch, 1, subject="All")

    for sid in ("AUD-G1", "AUD-G2"):
        res = client.get(f"/api/ai/target-plan-days?studentId={sid}",
                         headers={"X-Student-Id": sid, "X-Session-Password": PASSWORD})
        assert res.status_code == 200, sid
        assert len(res.json()["days"]) == 1, sid

    # Never crosses into another batch.
    res = client.get("/api/ai/target-plan-days?studentId=AUD-OTHER",
                     headers={"X-Student-Id": "AUD-OTHER", "X-Session-Password": PASSWORD})
    assert res.json()["days"] == []


def test_a_single_group_plan_does_not_leak_to_the_other_group(client):
    """A plan published for one group never reaches the other group of the batch.

    The subject is a Group 2 paper on purpose, so the only thing that can keep
    the Group 1 student out is the group routing itself.
    """
    batch = "ARB1-LEAK"
    _student("LEAK-G1", "Group 1", batch)
    _student("LEAK-G2", "Group 2", batch)
    _publish("Group 2", batch, 1, plan_id="tp-leak", subject="Cost and Management Accounting")

    g2 = client.get("/api/ai/target-plan-days?studentId=LEAK-G2",
                    headers={"X-Student-Id": "LEAK-G2", "X-Session-Password": PASSWORD})
    g1 = client.get("/api/ai/target-plan-days?studentId=LEAK-G1",
                    headers={"X-Student-Id": "LEAK-G1", "X-Session-Password": PASSWORD})
    assert len(g2.json()["days"]) == 1
    assert g1.json()["days"] == []


def test_read_is_scoped_to_the_students_own_plans():
    """The read must be narrowed by plan, not "fetch first N, filter later".

    A fixed unsorted slice decided who saw their target: whichever batches fell
    past the ceiling got a blank day strip (09-Nov-2026). The in-memory store
    ignores cursor limits, so this pins the query shape instead of the count.
    """
    from routers.daily_targets import _scoped_target_query

    query = _scoped_target_query(["tp-mine"])
    assert query["active"] == {"$ne": False}
    assert query["planDay"] == {"$exists": True}

    plan_clause = next(c for c in query["$or"] if "planId" in c and "$in" in c["planId"])
    assert plan_clause["planId"]["$in"] == ["tp-mine"], "another batch's plan must not be read at all"
    # Legacy rows without a planId stay reachable, exactly as from_live_plan keeps them.
    assert {"planId": {"$exists": False}} in query["$or"]


def test_read_ceiling_is_far_above_the_live_collection():
    """The row cap is a guard, never a filter.

    The live collection held ~270 documents across five parallel batches when
    this was fixed; the ceiling must stay far above that so it cannot silently
    drop a batch again.
    """
    from routers.daily_targets import PLAN_DAYS_ROW_LIMIT

    assert PLAN_DAYS_ROW_LIMIT >= 5000


def test_day_strip_still_returns_day_with_noise_present(client):
    """A plan published alongside many other rows still reaches its student."""
    batch = "NOISE BATCH"
    sid = "NOISE-STUDENT"
    _student(sid, "Group 1", batch)
    _publish("Group 1", batch, 1, plan_id="tp-noise-plan")

    async def add_noise():
        from db import get_db
        await get_db()["target_plans"].update_one(
            {"id": "tp-noise-plan"},
            {"$set": {"id": "tp-noise-plan", "status": "active", "batch": batch,
                      "group": "Group 1", "attempt": "Jan 2027"}}, upsert=True)
        for index in range(300):
            await get_db()["daily_targets"].update_one(
                {"_id": f"noise-free-{index:04d}"},
                {"$set": {"_id": f"noise-free-{index:04d}", "id": f"noise-free-{index:04d}",
                          "active": True, "attempt": "Jan 2027", "batch": f"OTHER {index % 4}",
                          "group": "Group 1", "planId": "tp-other", "planDay": (index % 40) + 1,
                          "subject": "Accounts", "startDate": _today_ist().isoformat(),
                          "endDate": _today_ist().isoformat(),
                          "tasks": [{"id": f"n-{index}", "label": "noise", "detail": "",
                                     "kind": "chapter"}]}}, upsert=True)

    asyncio.run(add_noise())
    res = client.get(f"/api/ai/target-plan-days?studentId={sid}",
                     headers={"X-Student-Id": sid, "X-Session-Password": PASSWORD})
    assert res.status_code == 200
    assert len(res.json()["days"]) == 1


def test_group_1_and_both_groups_published_plans_never_mix(client):
    """When BOTH a Group 1 plan and a newer Both Groups plan exist for the same batch,
    Group 1 students get ONLY Group 1 targets and Both Groups students get ONLY Both Groups targets."""
    batch = "ARB1-ISOLATION"
    _student("ISO-G1", "Group 1", batch)
    _student("ISO-BOTH", "Both", batch)

    today_iso = _today_ist().isoformat()

    async def seed_two_cohort_plans():
        from db import get_db
        db = get_db()
        await db["target_plans"].update_one(
            {"id": "tp-g1-only"},
            {"$set": {
                "id": "tp-g1-only", "name": "Group 1 Dedicated Plan", "status": "active",
                "batch": batch, "group": "Group 1", "attempt": "Jan 2027",
                "startDate": today_iso, "createdAt": "2026-11-20T08:00:00Z",
            }},
            upsert=True,
        )
        # Newer Both Groups plan published AFTER Group 1 plan (and even has an extra Day 2!)
        await db["target_plans"].update_one(
            {"id": "tp-both-newer"},
            {"$set": {
                "id": "tp-both-newer", "name": "Both Groups Combined Plan", "status": "active",
                "batch": batch, "group": "Both", "attempt": "Jan 2027",
                "startDate": today_iso, "createdAt": "2026-11-28T09:00:00Z",
            }},
            upsert=True,
        )
        await db["daily_targets"].update_one(
            {"_id": "dt-g1-d1"},
            {"$set": {
                "_id": "dt-g1-d1", "id": "dt-g1-d1", "active": True,
                "attempt": "Jan 2027", "batch": batch, "group": "Group 1",
                "planId": "tp-g1-only", "planDay": 1, "subject": "Advanced Accounting",
                "startDate": today_iso, "endDate": today_iso,
                "createdAt": "2026-11-20T08:00:00Z",
                "tasks": [{"id": "g1-task-1", "label": "AS 2 Valuation of Inventory", "detail": "", "kind": "chapter"}],
            }},
            upsert=True,
        )
        for day_no in (1, 2):
            await db["daily_targets"].update_one(
                {"_id": f"dt-both-d{day_no}"},
                {"$set": {
                    "_id": f"dt-both-d{day_no}", "id": f"dt-both-d{day_no}", "active": True,
                    "attempt": "Jan 2027", "batch": batch, "group": "Both",
                    "planId": "tp-both-newer", "planDay": day_no, "subject": "Taxation",
                    "startDate": today_iso, "endDate": today_iso,
                    "createdAt": "2026-11-28T09:00:00Z",
                    "tasks": [{"id": f"both-task-{day_no}", "label": f"Both Groups Day {day_no}", "detail": "", "kind": "chapter"}],
                }},
                upsert=True,
            )

    asyncio.run(seed_two_cohort_plans())

    # 1. Plan-days endpoint: Group 1 student sees ONLY tp-g1-only (Day 1), never tp-both-newer!
    res_g1 = client.get(
        "/api/ai/target-plan-days?studentId=ISO-G1",
        headers={"X-Student-Id": "ISO-G1", "X-Session-Password": PASSWORD},
    )
    assert res_g1.status_code == 200
    g1_days = res_g1.json()["days"]
    assert len(g1_days) == 1
    assert g1_days[0]["planId"] == "tp-g1-only"
    assert [t["id"] for t in g1_days[0]["tasks"]] == ["g1-task-1"]

    # 2. Daily-target endpoint: Group 1 student gets ONLY g1-task-1
    dt_g1 = client.get(
        "/api/ai/daily-target?studentId=ISO-G1",
        headers={"X-Student-Id": "ISO-G1", "X-Session-Password": PASSWORD},
    )
    assert dt_g1.status_code == 200
    assert [t["id"] for t in dt_g1.json()["tasks"]] == ["g1-task-1"]

    # 3. Both Groups student gets ONLY tp-both-newer
    res_both = client.get(
        "/api/ai/target-plan-days?studentId=ISO-BOTH",
        headers={"X-Student-Id": "ISO-BOTH", "X-Session-Password": PASSWORD},
    )
    assert res_both.status_code == 200
    assert all(d["planId"] == "tp-both-newer" for d in res_both.json()["days"])

    # 4. Ticking Done on g1-task-1 keeps the target visible with done=True (never disappears!)
    tick_res = client.post(
        "/api/targets/complete",
        headers={"X-Student-Id": "ISO-G1", "X-Session-Password": PASSWORD},
        json={"studentId": "ISO-G1", "taskId": "g1-task-1", "date": today_iso, "done": True},
    )
    assert tick_res.status_code == 200

    dt_after = client.get(
        "/api/ai/daily-target?studentId=ISO-G1",
        headers={"X-Student-Id": "ISO-G1", "X-Session-Password": PASSWORD},
    )
    assert dt_after.status_code == 200
    assert dt_after.json()["tasks"][0]["done"] is True

