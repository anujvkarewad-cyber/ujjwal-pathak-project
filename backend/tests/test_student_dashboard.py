"""Mongo-backed student dashboard reads."""
from datetime import date, timedelta

# Dates in these fixtures must stay relative to "today": the stats route windows on
# the rolling last 7 days, so a hardcoded date silently rots into a failure.
RECENT_DAY = (date.today() - timedelta(days=1)).isoformat()
TODAY_DAY = date.today().isoformat()


def seed_student_auth(client, mentor_headers, student_id="UMP0001"):
    result = client.post("/api/student-auth/import", headers=mentor_headers, json={"students":[{"studentId":student_id,"password":"synthetic-dashboard","attempt":"Jan 2027","batch":"Fixture"}]})
    assert result.status_code == 200, result.text
    return {"X-Student-Id":student_id,"X-Session-Password":"synthetic-dashboard"}


def test_student_directory_uses_contact_response_fallback(client, mentor_headers, monkeypatch):
    import asyncio
    from db import STUDENT_ACCOUNTS, get_db
    from routers import student_dashboard

    async def seed():
        await get_db()[STUDENT_ACCOUNTS].insert_many([
            {"studentId": "UMP1201", "studentName": "Contact Source Student"},
            {"studentId": "UMP1202", "studentName": "No Contact Student"},
        ])

    async def contact_phones(student_ids):
        assert set(student_ids) == {"UMP1201", "UMP1202"}
        return {"UMP1201": "9000012001"}

    asyncio.run(seed())
    monkeypatch.setattr(student_dashboard, "lookup_contact_phones", contact_phones)
    response = client.get("/api/student-dashboard/students/directory", headers=mentor_headers)
    assert response.status_code == 200, response.text
    by_id = {student["studentId"]: student for student in response.json()["students"]}
    assert by_id["UMP1201"]["phone"] == "9000012001"
    assert by_id["UMP1202"]["phone"] == ""


def test_student_directory_uses_account_phone_and_whatsapp_fallback(client, mentor_headers):
    import asyncio
    from db import STUDENT_ACCOUNTS, get_db

    async def seed():
        db = get_db()
        await db[STUDENT_ACCOUNTS].insert_many([
            {"studentId": "UMP1001", "studentName": "Phone Field Student", "phone": "+91 90000 11111"},
            {"studentId": "UMP1002", "studentName": "WhatsApp Field Student", "whatsapp": "+91 90000 22222"},
        ])

    asyncio.run(seed())
    response = client.get("/api/student-dashboard/students/directory", headers=mentor_headers)
    assert response.status_code == 200, response.text
    by_id = {student["studentId"]: student for student in response.json()["students"]}
    assert by_id["UMP1001"]["name"] == "Phone Field Student"
    assert by_id["UMP1001"]["phone"] == "+91 90000 11111"
    assert by_id["UMP1002"]["name"] == "WhatsApp Field Student"
    assert by_id["UMP1002"]["phone"] == "+91 90000 22222"
    profile = client.get("/api/student-dashboard/students/UMP1002/profile", headers=mentor_headers)
    assert profile.status_code == 200, profile.text
    assert profile.json()["name"] == "WhatsApp Field Student"
    assert profile.json()["phone"] == "+91 90000 22222"


def test_batch_announcement_never_reaches_another_batch(client, mentor_headers):
    """A batch-targeted announcement must not appear in another batch's app."""
    actor = seed_student_auth(client, mentor_headers, student_id="UMP0007")
    run = __import__("asyncio").run
    from db import STUDENT_ACCOUNTS, get_db

    async def setup():
        db = get_db()
        await db[STUDENT_ACCOUNTS].update_one(
            {"studentId": "UMP0007"},
            {"$set": {"batch": "Before Result Batch 2"}}, upsert=True)
        await db["dashboard_shared"].update_one(
            {"_id": "shared"},
            {"$set": {"announcements": [
                {"id": "A-ALL", "title": "Everyone", "message": "m", "audience": "All Batches"},
                {"id": "A-B1", "title": "Batch 1 only", "message": "m", "audience": "Before Result Batch 1"},
            ]}}, upsert=True)
    run(setup())

    res = client.post("/api/student-dashboard/get", headers=actor, json={"action": "getAnnouncements"})
    assert res.status_code == 200
    ids = [a["id"] for a in res.json()["result"]]
    assert "A-ALL" in ids, ids
    assert "A-B1" not in ids, "a batch-targeted announcement leaked into another batch"


def test_dashboard_import_and_reads(client, mentor_headers):
    actor = seed_student_auth(client, mentor_headers)
    imported = client.post(
        "/api/student-dashboard/import",
        headers=mentor_headers,
        json={
            "announcements": [{"id": "A1", "title": "Hello", "message": "World"}],
            "leaderboard": [{"rank": 1, "studentId": "UMP0001", "studentName": "A"}],
            "notes": [{"id": "N1", "title": "PDF", "audience": "All Batches", "group": "Both Groups"}],
            "students": [
                {
                    "studentId": "UMP0001",
                    "stats": {"weeklyHours": 12, "streak": 3},
                    "studyLog": [{"date": RECENT_DAY, "topic": "FM", "hours": 9}],
                    "reports": [{"weekOf": "10 Aug – 16 Aug", "weeklyHours": 55}],
                    "mentorNotes": [{"date": "2026-08-12", "note": "Keep going"}],
                    "feedback": [],
                }
            ],
        },
    )
    assert imported.status_code == 200, imported.text
    assert imported.json()["students"] == 1

    status = client.get("/api/student-dashboard/status").json()
    assert status["shared"] is True
    assert status["students"] == 1
    assert status["announcements"] == 1

    announcements = client.post("/api/student-dashboard/get", headers=actor, json={"action":"getAnnouncements"})
    assert announcements.status_code == 200  # classification/membership: 200 + found, never 5xx
    # An announcement without an explicit audience is programme-wide.
    assert announcements.json()["found"] is True
    assert [a["id"] for a in announcements.json()["result"]] == ["A1"]

    stats = client.post("/api/student-dashboard/get", headers=actor,
        json={"action": "getStats", "payload": {"studentId": "UMP0001"}},
    ).json()
    assert stats["found"] is True
    # getStats recomputes from the study log, so it reports the 9 hours actually
    # logged yesterday rather than echoing the imported placeholder value.
    assert stats["result"]["weeklyHours"] == 9.0
    assert stats["result"]["totalHours"] == 9.0

    missing = client.post("/api/student-dashboard/get", headers=actor, json={"action":"getStats","payload":{"studentId":"UMP9999"}})
    assert missing.status_code == 403  # An authenticated owner cannot probe a different ID.

    notes = client.post("/api/student-dashboard/get", headers=actor, json={"action":"notes.listForStudent","payload":{"studentId":"UMP0001"}})
    assert notes.status_code == 200  # no guessed publication scope: 200, never 5xx
    # "All Batches" material is programme-wide, so it is served; a batch-targeted
    # note is not (see the leak regression test below).
    assert [n["id"] for n in notes.json()["result"]] == ["N1"]

    written = client.post("/api/student-dashboard/write", headers=actor,
        json={
            "action": "addStudyLog",
            "payload": {"studentId": "UMP0001", "date": TODAY_DAY, "hours": 2, "subjects": "Audit"},
        },
    )
    assert written.status_code == 200, written.text
    assert written.json()["ok"] is True
    stats = client.post("/api/student-dashboard/get", headers=actor,
        json={"action": "getStats", "payload": {"studentId": "UMP0001"}},
    ).json()["result"]
    # yesterday's 9 hours + today's 2 hours, both inside the rolling 7-day window
    assert stats["weeklyHours"] == 11.0
    log = client.post("/api/student-dashboard/get", headers=actor,
        json={"action": "getStudyLog", "payload": {"studentId": "UMP0001"}},
    ).json()["result"]
    assert log[0]["topic"] == "Audit"

    denied = client.post("/api/student-dashboard/write", headers=actor,
        json={"action": "announcements.create", "payload": {"title": "Live", "body": "Now"}},
    )
    assert denied.status_code == 403
    anns = client.post("/api/student-dashboard/get", headers=actor, json={"action":"getAnnouncements"})
    assert anns.status_code == 200


def test_contact_phone_health_reports_what_the_form_actually_gave_us(client, mentor_headers, monkeypatch):
    """The Students page shows "Phone not recorded" for two very different problems:
    the form has no number, or the read failed. This endpoint has to tell them apart -
    otherwise a silent Google failure looks like a data problem forever."""
    from routers import student_auth

    def fake_google_token():
        return "fake-token"

    class FakeResponse:
        status_code = 200

        @staticmethod
        def json():
            return {"valueRanges": [{"values": [
                ["Timestamp", "Email address", "Student ID", "Full Name ",
                 "Email", "Address", "Whatsapp number", "CA Level "],
                ["23/07/2026 14:57:39", "", "UMP0001", "andy", "a@x.com", "kandhar", "7709379809", "CA Intermediate"],
                ["02/08/2026 11:16:02", "", "UMP0002", "Shivani", "b@x.com", "dehlon", "7717323539", "CA Intermediate"],
            ]}]}

    class FakeClient:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        @staticmethod
        async def get(*a, **kw):
            return FakeResponse()

    monkeypatch.setattr(student_auth, "_google_token", fake_google_token, raising=False)
    import routers.notes_inbox as notes_inbox
    monkeypatch.setattr(notes_inbox, "_google_token", fake_google_token)
    monkeypatch.setattr(student_auth.httpx, "AsyncClient", FakeClient)

    response = client.get("/api/student-auth/contact-phone-health", headers=mentor_headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["readOk"] is True
    assert body["rows"] == 3
    assert body["parsedPhones"] == 2
    assert body["sampleIds"] == ["UMP0001", "UMP0002"]
    assert body["error"] == ""
    # the endpoint reports shape, never the numbers themselves
    assert "7709379809" not in response.text
