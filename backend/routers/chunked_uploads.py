"""Shared, durable chunked upload staging for files uploaded through the API.

The client protocol is:

    POST   /api/uploads/init                       {size, name?, mime?}
                                                   -> {uploadId, chunkSize, chunks}
    PUT    /api/uploads/{uploadId}/chunks/{index}  raw bytes (<= chunkSize)
                                                   -> {done, stagedId, bytes}
    DELETE /api/uploads/{uploadId}                 abort / cleanup

Session metadata and chunk bytes live in MongoDB, not process memory or a
container-local temp directory. Cloud Run can route init, each chunk, and the
final consumer to different instances; shared storage makes that safe across
instances and restarts. Each chunk is stored as its own BSON binary value below
MongoDB's 16 MB document limit. Staged sessions expire after the configured TTL.
"""
from __future__ import annotations

import os
import secrets
import time
from typing import Optional

from fastapi import APIRouter, HTTPException, Request

from db import get_db

router = APIRouter(prefix="/api/uploads", tags=["uploads"])

# 8 MiB raw per request → comfortably under the limits of the API proxies and
# under MongoDB's 16 MB per-document limit when stored as one binary chunk.
CHUNK_SIZE = 8 * 1024 * 1024
MAX_UPLOAD_BYTES = int(os.environ.get("UMP_UPLOAD_MAX_BYTES", str(4 * 1024 ** 3)))
MAX_SESSIONS = int(os.environ.get("UMP_UPLOAD_MAX_SESSIONS", "64"))
STAGED_TTL = int(os.environ.get("UMP_UPLOAD_STAGED_TTL", "900"))
UPLOAD_STAGING = "upload_staging"
UPLOAD_STAGING_CHUNKS = "upload_staging_chunks"


def _now_epoch() -> int:
    return int(time.time())


def _validate_upload_id(upload_id: str) -> None:
    if not upload_id or not upload_id.isalnum() or len(upload_id) > 64:
        raise HTTPException(status_code=404, detail="Upload session not found.")


async def _delete_session(db, upload_id: str) -> None:
    await db[UPLOAD_STAGING].delete_one({"uploadId": upload_id})
    await db[UPLOAD_STAGING_CHUNKS].delete_many({"uploadId": upload_id})


async def _sweep_expired(db, now: Optional[int] = None) -> None:
    now = now or _now_epoch()
    expired = await db[UPLOAD_STAGING].find(
        {"expiresAt": {"$lte": now}}, {"_id": 0, "uploadId": 1}
    ).to_list(None)
    if not expired:
        return
    ids = [row["uploadId"] for row in expired if row.get("uploadId")]
    await db[UPLOAD_STAGING].delete_many({"uploadId": {"$in": ids}})
    await db[UPLOAD_STAGING_CHUNKS].delete_many({"uploadId": {"$in": ids}})


@router.post("/init")
async def init_upload(request: Request):
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="JSON body required.")
    size = body.get("size")
    if not isinstance(size, int) or isinstance(size, bool) or size < 1:
        raise HTTPException(status_code=400, detail="size must be a positive integer (bytes).")
    if size > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"File is larger than the {MAX_UPLOAD_BYTES // (1024 ** 3)} GB server ceiling.",
        )

    now = _now_epoch()
    db = get_db()
    await _sweep_expired(db, now)
    active = await db[UPLOAD_STAGING].count_documents({"expiresAt": {"$gt": now}})
    if active >= MAX_SESSIONS:
        # Evict the oldest sessions first, as the previous in-process staging
        # implementation did. Remove their parts too so abandoned uploads do not
        # accumulate in the shared collection.
        excess = active - MAX_SESSIONS + 1
        oldest = await db[UPLOAD_STAGING].find(
            {"expiresAt": {"$gt": now}}, {"_id": 0, "uploadId": 1}
        ).sort("createdAt", 1).limit(excess).to_list(excess)
        ids = [row["uploadId"] for row in oldest if row.get("uploadId")]
        if ids:
            await db[UPLOAD_STAGING].delete_many({"uploadId": {"$in": ids}})
            await db[UPLOAD_STAGING_CHUNKS].delete_many({"uploadId": {"$in": ids}})

    name = str(body.get("name") or "file")[:200]
    mime = str(body.get("mime") or "application/octet-stream")[:120]
    upload_id = secrets.token_urlsafe(24).replace("-", "").replace("_", "")[:32]
    # Enforce id uniqueness even if a mobile client retries a chunk while its
    # first request is still completing on another instance.
    await db[UPLOAD_STAGING].create_index("uploadId", unique=True)
    await db[UPLOAD_STAGING_CHUNKS].create_index([("uploadId", 1), ("index", 1)], unique=True)

    total = (size + CHUNK_SIZE - 1) // CHUNK_SIZE
    await db[UPLOAD_STAGING].insert_one({
        "uploadId": upload_id,
        "size": size,
        "name": name,
        "mime": mime,
        "chunks": total,
        "received": [],
        "createdAt": now,
        "expiresAt": now + STAGED_TTL,
    })
    return {"uploadId": upload_id, "chunkSize": CHUNK_SIZE, "chunks": total}


@router.put("/{upload_id}/chunks/{index}")
async def put_chunk(upload_id: str, index: int, request: Request):
    _validate_upload_id(upload_id)
    now = _now_epoch()
    db = get_db()
    session = await db[UPLOAD_STAGING].find_one({"uploadId": upload_id, "expiresAt": {"$gt": now}})
    if not session:
        raise HTTPException(status_code=404, detail="Upload session not found or expired. Upload again.")

    total = int(session.get("chunks") or 0)
    if index < 0 or index >= total:
        raise HTTPException(status_code=400, detail="Chunk index out of range.")
    data = await request.body()
    offset = index * CHUNK_SIZE
    expected = min(CHUNK_SIZE, int(session["size"]) - offset)
    if len(data) != expected:
        raise HTTPException(
            status_code=400,
            detail=f"Chunk must be exactly {expected} bytes for index {index}.",
        )

    # Upsert makes a retry of the same index idempotent. The session received
    # list is updated atomically using $addToSet, so duplicate retries cannot
    # falsely complete a session.
    await db[UPLOAD_STAGING_CHUNKS].replace_one(
        {"uploadId": upload_id, "index": index},
        {"uploadId": upload_id, "index": index, "data": data},
        upsert=True,
    )
    await db[UPLOAD_STAGING].update_one(
        {"uploadId": upload_id, "expiresAt": {"$gt": now}},
        {"$addToSet": {"received": index}},
    )
    refreshed = await db[UPLOAD_STAGING].find_one({"uploadId": upload_id, "expiresAt": {"$gt": now}})
    if not refreshed:
        # Session may have expired/been evicted while the body was transferring.
        await db[UPLOAD_STAGING_CHUNKS].delete_one({"uploadId": upload_id, "index": index})
        raise HTTPException(status_code=404, detail="Upload session expired. Upload again.")
    received_count = len(refreshed.get("received") or [])
    if received_count == total:
        return {"done": True, "stagedId": upload_id, "bytes": session["size"]}
    return {"done": False, "received": received_count, "chunks": total}


@router.delete("/{upload_id}")
async def abort_upload(upload_id: str):
    if not upload_id or not upload_id.isalnum() or len(upload_id) > 64:
        return {"ok": True}
    await _delete_session(get_db(), upload_id)
    return {"ok": True}


async def resolve_staged(staged_id: Optional[str]) -> tuple[bytes, dict]:
    """Resolve a complete upload to ``(bytes, metadata)`` across any instance."""
    if not staged_id:
        raise HTTPException(status_code=400, detail="stagedId required.")
    _validate_upload_id(staged_id)
    db = get_db()
    now = _now_epoch()
    session = await db[UPLOAD_STAGING].find_one({"uploadId": staged_id, "expiresAt": {"$gt": now}})
    if not session:
        raise HTTPException(status_code=404, detail="Staged upload not found or expired. Upload again.")
    total = int(session.get("chunks") or 0)
    received = set(session.get("received") or [])
    if len(received) != total:
        raise HTTPException(status_code=409, detail="Upload is incomplete.")

    parts = await db[UPLOAD_STAGING_CHUNKS].find(
        {"uploadId": staged_id}, {"_id": 0, "index": 1, "data": 1}
    ).sort("index", 1).to_list(total)
    if len(parts) != total or [part.get("index") for part in parts] != list(range(total)):
        raise HTTPException(status_code=409, detail="Upload is incomplete. Upload the missing chunks again.")
    data = b"".join(bytes(part.get("data") or b"") for part in parts)
    if len(data) != int(session["size"]):
        raise HTTPException(status_code=409, detail="Uploaded file size does not match. Upload again.")
    meta = {key: session.get(key) for key in ("size", "name", "mime", "createdAt", "expiresAt")}
    return data, meta


async def release_staged(staged_id: Optional[str]) -> None:
    """Remove consumed staging metadata and chunks from shared storage."""
    if staged_id and staged_id.isalnum() and len(staged_id) <= 64:
        await _delete_session(get_db(), staged_id)
