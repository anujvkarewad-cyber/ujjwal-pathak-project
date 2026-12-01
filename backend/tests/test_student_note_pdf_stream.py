import asyncio

from db import DASHBOARD_SHARED, get_db
from routers.student_auth import StudentImportItem, upsert_student_account


PDF_BYTES = b"%PDF-1.7\nmock test pdf\n%%EOF"


class FakeDriveResponse:
    status_code = 200
    headers = {"Content-Type": "application/pdf"}

    def iter_content(self, chunk_size=0):
        yield PDF_BYTES

    def close(self):
        pass


def test_student_note_pdf_stream_returns_pdf_bytes_and_checks_visibility(client, monkeypatch):
    async def seed():
        await upsert_student_account(StudentImportItem(
            studentId="UMP9101",
            studentName="PDF Test Student",
            password="Pass@9101",
            attempt="Jan 2027",
            batch="Before Result Batch 1",
            group="Group 1",
            joinedOn="2026-10-01",
        ))
        await get_db()[DASHBOARD_SHARED].update_one(
            {"_id": "shared"},
            {"$set": {"notes": [{
                "id": "visible-note-1",
                "title": "Protected note",
                "fileId": "DriveFile_9101",
                "audience": "Before Result Batch 1",
                "group": "Group 1",
            }]}},
            upsert=True,
        )

    asyncio.run(seed())
    monkeypatch.setattr("routers.notes_inbox._drive_headers", lambda: {"Authorization": "Bearer test"})
    monkeypatch.setattr("routers.student_dashboard.requests.get", lambda *args, **kwargs: FakeDriveResponse())
    student_headers = {"X-Student-Id": "UMP9101", "X-Session-Password": "Pass@9101"}

    response = client.get("/api/student-dashboard/notes/file/DriveFile_9101", headers=student_headers)
    assert response.status_code == 200, response.text
    assert response.content == PDF_BYTES
    assert response.headers["content-type"].startswith("application/pdf")
    assert response.headers["cache-control"] == "private, no-store"

    hidden = client.get("/api/student-dashboard/notes/file/OtherFile_9101", headers=student_headers)
    assert hidden.status_code == 404
    unauthenticated = client.get("/api/student-dashboard/notes/file/DriveFile_9101")
    assert unauthenticated.status_code == 401
