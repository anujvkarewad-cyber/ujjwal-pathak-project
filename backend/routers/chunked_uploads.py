"""Chunked upload staging — lifts the 10/15 MB single-request ceilings.

Single-request uploads are bounded by the platform (~32 MB Cloud Run request
cap, minus base64 overhead ≈ 20 MB files) and, for Mongo-backed storage, by
the 16 MB BSON document limit. This router removes both:

    POST   /api/uploads/init                 {size, name?, mime?}
                                            -> {uploadId, chunkSize, chunks}
    PUT    /api/uploads/{uploadId}/chunks/{index}   raw bytes (≤ chunkSize)
         final chunk auto-completes        -> {done: true, stagedId, bytes}
    DELETE /api/uploads/{uploadId}          -> abort / cleanup

The assembled file lives in a temp dir (positional writes — one file, no
concat step). Flow endpoints (mentor-test upload, parse-pdf, paper-test,
solved-sheet) then accept ``{"stagedId": ...}`` instead of inline base64 and
resolve the bytes through :func:`resolve_staged`.

Staged files expire after UPLOAD_STAGED_TTL seconds (default 15 min); a
lazy sweep runs on every init. Sessions are bounded (UPLOAD_MAX_SESSIONS)
so an unauthenticated caller cannot fill the disk with abandoned parts.
"""
from __future__ import annotations

import asyncio
import os
import secrets
import tempfile
import time
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException, Request

router = APIRouter(prefix="/api/uploads", tags=["uploads"])

# 8 MiB raw per request → ~8 MB on the wire, far under every proxy in the
# path (gateway /api/mentor proxy allows 12 MB, Cloud Run allows 32 MB).
CHUNK_SIZE = 8 * 1024 * 1024
# Sanity ceiling only — real PDFs never approach it; guards disk exhaustion.
MAX_UPLOAD_BYTES = int(os.environ.get("UMP_UPLOAD_MAX_BYTES", str(4 * 1024 ** 3)))
MAX_SESSIONS = int(os.environ.get("UMP_UPLOAD_MAX_SESSIONS", "64"))
STAGED_TTL = int(os.environ.get("UMP_UPLOAD_STAGED_TTL", "900"))  # 15 min

_root = Path(tempfile.gettempdir()) / "ump-uploads"
_sessions: dict[str, dict] = {}
_locks: dict[str, asyncio.Lock] = {}


def _sweep(now: float | None = None) -> None:
    now = now or time.time()
    expired = [k for k, s in _sessions.items() if now - s["created"] > STAGED_TTL]
    for key in expired:
        _drop(key)


def _drop(upload_id: str) -> None:
    session = _sessions.pop(upload_id, None)
    _locks.pop(upload_id, None)
    if session:
        try:
            for p in Path(session["dir"]).glob("*"):
                p.unlink(missing_ok=True)
            Path(session["dir"]).rmdir()
        except OSError:
            pass


def _session_path(upload_id: str) -> Path:
    # Upload ids are server-generated; still never trust one as a path.
    if not upload_id or not upload_id.isalnum() or len(upload_id) > 64:
        raise HTTPException(status_code=404, detail="Upload session not found.")
    path = _root / upload_id / "file"
    if upload_id not in _sessions or not path.is_file():
        raise HTTPException(status_code=404, detail="Upload session expired. Upload again.")
    return path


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
    name = str(body.get("name") or "file")[:200]
    mime = str(body.get("mime") or "application/octet-stream")[:120]

    _sweep()
    if len(_sessions) >= MAX_SESSIONS:
        # Oldest first — a stale session is a better victim than a fresh one.
        for key in sorted(_sessions, key=lambda k: _sessions[k]["created"])[: len(_sessions) - MAX_SESSIONS + 1]:
            _drop(key)

    upload_id = secrets.token_urlsafe(24).replace("-", "").replace("_", "")[:32]
    dir_path = _root / upload_id
    dir_path.mkdir(parents=True, exist_ok=True)
    # Pre-size the file so chunk writes can seek to their offset directly.
    with open(dir_path / "file", "wb") as fh:
        fh.truncate(size)
    _sessions[upload_id] = {
        "size": size,
        "name": name,
        "mime": mime,
        "received": set(),
        "created": time.time(),
        "dir": str(dir_path),
    }
    _locks.setdefault(upload_id, asyncio.Lock())
    return {
        "uploadId": upload_id,
        "chunkSize": CHUNK_SIZE,
        "chunks": (size + CHUNK_SIZE - 1) // CHUNK_SIZE,
    }


@router.put("/{upload_id}/chunks/{index}")
async def put_chunk(upload_id: str, index: int, request: Request):
    session = _sessions.get(upload_id)
    if not session:
        raise HTTPException(status_code=404, detail="Upload session not found.")
    total = (session["size"] + CHUNK_SIZE - 1) // CHUNK_SIZE
    if index < 0 or index >= total:
        raise HTTPException(status_code=400, detail="Chunk index out of range.")

    data = await request.body()
    offset = index * CHUNK_SIZE
    expected = min(CHUNK_SIZE, session["size"] - offset)
    if len(data) != expected:
        raise HTTPException(
            status_code=400,
            detail=f"Chunk must be exactly {expected} bytes for index {index}.",
        )

    lock = _locks.setdefault(upload_id, asyncio.Lock())
    async with lock:
        path = _session_path(upload_id)
        with open(path, "r+b") as fh:
            fh.seek(offset)
            fh.write(data)
        session["received"].add(index)
        done = len(session["received"]) == total
    if done:
        return {"done": True, "stagedId": upload_id, "bytes": session["size"]}
    return {"done": False, "received": len(session["received"]), "chunks": total}


@router.delete("/{upload_id}")
async def abort_upload(upload_id: str):
    if upload_id in _sessions:
        _drop(upload_id)
        return {"ok": True}
    return {"ok": True}  # idempotent


def resolve_staged(staged_id: Optional[str]) -> tuple[Path, dict]:
    """Resolve a stagedId to (file path, session meta) for a flow endpoint.

    Raises 404 when unknown/expired. Only completed sessions resolve: partial
    uploads never expose a truncated file (received count == expected).
    """
    if not staged_id:
        raise HTTPException(status_code=400, detail="stagedId required.")
    session = _sessions.get(staged_id)
    if not session:
        raise HTTPException(status_code=404, detail="Staged upload not found or expired. Upload again.")
    total = (session["size"] + CHUNK_SIZE - 1) // CHUNK_SIZE
    if len(session["received"]) != total:
        raise HTTPException(status_code=409, detail="Upload is incomplete.")
    path = _session_path(staged_id)
    return path, session


def release_staged(staged_id: Optional[str]) -> None:
    """Drop a staged file once its flow endpoint has consumed it."""
    if staged_id and staged_id in _sessions:
        _drop(staged_id)
