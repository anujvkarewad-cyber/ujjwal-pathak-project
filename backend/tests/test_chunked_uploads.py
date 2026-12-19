"""Chunked upload staging (/api/uploads) — the any-size transfer path.

Covers the session protocol (init → chunks → stagedId → flow endpoint) and
the chunked Mongo storage round-trip used by the paper-test answer sheets.
"""
import asyncio
import base64
import time

import pytest
from fastapi import HTTPException

import routers.chunked_uploads as chunked


def _init(client, size, name="sheet.pdf", mime="application/pdf"):
    res = client.post("/api/uploads/init", json={"size": size, "name": name, "mime": mime})
    assert res.status_code == 200, res.text
    return res.json()


def _put(client, upload_id, index, data):
    return client.put(
        f"/api/uploads/{upload_id}/chunks/{index}",
        content=data,
        headers={"Content-Type": "application/octet-stream"},
    )


def test_init_returns_chunk_plan(client, monkeypatch):
    monkeypatch.setattr(chunked, "CHUNK_SIZE", 10)
    plan = _init(client, 25)
    assert plan["chunkSize"] == 10
    assert plan["chunks"] == 3
    assert len(plan["uploadId"]) >= 16


def test_chunked_roundtrip_and_resolve(client, monkeypatch):
    monkeypatch.setattr(chunked, "CHUNK_SIZE", 10)
    payload = b"%PDF-1.7 " + b"x" * 40  # 49 bytes → 5 chunks of 10 + 9
    plan = _init(client, len(payload))

    for index in range(plan["chunks"]):
        start = index * plan["chunkSize"]
        part = payload[start : start + plan["chunkSize"]]
        res = _put(client, plan["uploadId"], index, part)
        assert res.status_code == 200, res.text
        body = res.json()
        if index < plan["chunks"] - 1:
            assert body["done"] is False
        else:
            assert body == {"done": True, "stagedId": plan["uploadId"], "bytes": len(payload)}

    file_bytes, meta = asyncio.run(chunked.resolve_staged(plan["uploadId"]))
    assert file_bytes == payload
    assert meta["name"] == "sheet.pdf"
    assert meta["mime"] == "application/pdf"

    # Consuming (release) makes the stagedId unusable.
    asyncio.run(chunked.release_staged(plan["uploadId"]))
    with pytest.raises(HTTPException) as exc:
        asyncio.run(chunked.resolve_staged(plan["uploadId"]))
    assert exc.value.status_code == 404


def test_chunks_are_persisted_for_cross_instance_upload_flow(client, monkeypatch):
    """No init/PUT/consume step depends on process-local session state."""
    from db import get_db

    monkeypatch.setattr(chunked, "CHUNK_SIZE", 10)
    payload = b"0123456789abcdefghij"
    plan = _init(client, len(payload))
    first = _put(client, plan["uploadId"], 0, payload[:10])
    assert first.json() == {"done": False, "received": 1, "chunks": 2}

    db = get_db()
    session = asyncio.run(db[chunked.UPLOAD_STAGING].find_one({"uploadId": plan["uploadId"]}))
    stored_chunk = asyncio.run(db[chunked.UPLOAD_STAGING_CHUNKS].find_one({
        "uploadId": plan["uploadId"], "index": 0,
    }))
    assert session is not None and session["received"] == [0]
    assert stored_chunk["data"] == payload[:10]

    # Retrying a chunk must not increment completion twice.
    retry = _put(client, plan["uploadId"], 0, payload[:10])
    assert retry.json() == {"done": False, "received": 1, "chunks": 2}
    done = _put(client, plan["uploadId"], 1, payload[10:])
    assert done.json()["done"] is True
    file_bytes, _ = asyncio.run(chunked.resolve_staged(plan["uploadId"]))
    assert file_bytes == payload


def test_incomplete_upload_is_not_resolvable(client, monkeypatch):
    monkeypatch.setattr(chunked, "CHUNK_SIZE", 10)
    plan = _init(client, 25)
    res = _put(client, plan["uploadId"], 0, b"0123456789")
    assert res.json()["done"] is False
    with pytest.raises(HTTPException) as exc:
        asyncio.run(chunked.resolve_staged(plan["uploadId"]))
    assert exc.value.status_code == 409


def test_rejects_bad_index_and_wrong_chunk_size(client, monkeypatch):
    monkeypatch.setattr(chunked, "CHUNK_SIZE", 10)
    plan = _init(client, 25)
    assert _put(client, plan["uploadId"], 99, b"x").status_code == 400
    assert _put(client, plan["uploadId"], 0, b"short").status_code == 400
    # Session still alive after rejects.
    res = _put(client, plan["uploadId"], 0, b"0123456789")
    assert res.status_code == 200


def test_abort_and_expiry(client, monkeypatch):
    from db import get_db

    monkeypatch.setattr(chunked, "CHUNK_SIZE", 10)
    plan = _init(client, 25)
    # Expiry is persisted in the shared session metadata and enforced on any instance.
    asyncio.run(get_db()[chunked.UPLOAD_STAGING].update_one(
        {"uploadId": plan["uploadId"]}, {"$set": {"expiresAt": int(time.time()) - 1}}
    ))
    assert _put(client, plan["uploadId"], 0, b"0123456789").status_code == 404
    with pytest.raises(HTTPException):
        asyncio.run(chunked.resolve_staged(plan["uploadId"]))

    # Abort endpoint is idempotent and removes persisted parts.
    plan2 = _init(client, 10)
    assert client.delete(f"/api/uploads/{plan2['uploadId']}").json()["ok"] is True
    assert client.delete(f"/api/uploads/{plan2['uploadId']}").json()["ok"] is True
    assert asyncio.run(get_db()[chunked.UPLOAD_STAGING].find_one({"uploadId": plan2["uploadId"]})) is None


def test_init_validates_size(client):
    assert client.post("/api/uploads/init", json={"size": 0}).status_code == 400
    assert client.post("/api/uploads/init", json={"size": "10"}).status_code == 400
    assert (
        client.post("/api/uploads/init", json={"size": chunked.MAX_UPLOAD_BYTES + 1}).status_code
        == 413
    )


def test_staged_answer_sheet_end_to_end(client, mentor_headers, monkeypatch):
    """stage → /api/student-tests/upload {stagedId} → chunk-store → GET."""
    from test_student_tests_upload import _seed_paper_test, _seed_student

    _seed_paper_test()
    _seed_student(client, mentor_headers, "UMP0007", "pass-123")

    payload = b"%PDF-1.7 staged answer sheet " + bytes(range(256)) * 30  # ~7.7 KB
    plan = _init(client, len(payload), name="answers.pdf")
    res = _put(client, plan["uploadId"], 0, payload)
    assert res.json()["done"] is True

    res = client.post("/api/student-tests/upload", json={
        "studentId": "UMP0007",
        "password": "pass-123",
        "testId": "PAPER-001",
        "stagedId": plan["uploadId"],
        "mimeType": "application/pdf",
        "filename": "answers.pdf",
    })
    assert res.status_code == 200, res.text
    file_id = res.json()["fileId"]

    # stagedId is single-use.
    res = client.post("/api/student-tests/upload", json={
        "studentId": "UMP0007",
        "password": "pass-123",
        "testId": "PAPER-001",
        "stagedId": plan["uploadId"],
        "mimeType": "application/pdf",
        "filename": "answers.pdf",
    })
    assert res.status_code == 404

    got = client.get(
        f"/api/student-tests/answer-sheet/{file_id}",
        headers={"X-Student-Id": "UMP0007", "X-Session-Password": "pass-123"},
    )
    assert got.status_code == 200
    assert got.content == payload


def test_legacy_single_doc_still_serves(client, mentor_headers):
    """Old documents with a base64 data field keep working after the split."""
    from db import get_db
    from routers.student_tests import ANSWER_SHEET_FILES

    _import_seeds(client, mentor_headers)
    legacy_bytes = b"%PDF-1.7 legacy"
    file_id = "AS-legacy-1"
    db = get_db()
    import asyncio

    asyncio.run(db[ANSWER_SHEET_FILES].insert_one({
        "fileId": file_id,
        "studentId": "UMP0008",
        "testId": "PAPER-001",
        "filename": "legacy.pdf",
        "mimeType": "application/pdf",
        "size": len(legacy_bytes),
        "data": base64.b64encode(legacy_bytes).decode("ascii"),
        "createdAt": "2026-01-01T00:00:00Z",
    }))
    got = client.get(
        f"/api/student-tests/answer-sheet/{file_id}",
        headers={"X-Student-Id": "UMP0008", "X-Session-Password": "legacy-pass"},
    )
    assert got.status_code == 200
    assert got.content == legacy_bytes


def _import_seeds(client, mentor_headers):
    from test_student_tests_upload import _seed_paper_test, _seed_student

    _seed_paper_test()
    _seed_student(client, mentor_headers, "UMP0008", "legacy-pass")
