"""Chunked file storage for Mongo-backed uploads.

The legacy stores keep the whole file as one base64 field on one document —
hard-capped by MongoDB's 16 MB BSON document limit (which is why the old
upload caps sat at 10–15 MB). This helper splits the bytes across sibling
``<collection>_chunks`` documents (≤ 6 MB raw each, comfortably under 16 MB
even with BSON overhead) so any size the transport can deliver is storable.

Layout:
  meta collection   : {fileId, ...meta, size}            (no data field)
  <collection>_chunks : [{fileId, idx, data: bytes}, ...]

Legacy documents that still carry a base64 ``data`` field keep working:
readers check :func:`get_file` first and fall back to the legacy field.
"""
from __future__ import annotations

import base64
from typing import Optional

PIECE_BYTES = 6 * 1024 * 1024


def chunks_collection(meta_collection: str) -> str:
    return f"{meta_collection}_chunks"


async def put_file(db, meta_collection: str, file_id: str, data: bytes) -> str:
    """Store ``data`` for ``file_id``; returns the chunks collection name."""
    coll = chunks_collection(meta_collection)
    await db[coll].delete_many({"fileId": file_id})
    pieces = [data[i : i + PIECE_BYTES] for i in range(0, len(data), PIECE_BYTES)] or [b""]
    if pieces:
        await db[coll].insert_many(
            [{"fileId": file_id, "idx": idx, "data": piece} for idx, piece in enumerate(pieces)]
        )
    return coll


async def get_file(db, meta_collection: str, file_id: str) -> Optional[bytes]:
    """Reassemble a stored file; None when no chunks exist."""
    coll = chunks_collection(meta_collection)
    cursor = db[coll].find({"fileId": file_id}).sort("idx", 1)
    parts = [doc.get("data") or b"" async for doc in cursor]
    if not parts:
        return None
    return b"".join(parts if all(isinstance(p, (bytes, bytearray)) for p in parts) else
                     [base64.b64decode(p) if isinstance(p, str) else bytes(p) for p in parts])


async def delete_file(db, meta_collection: str, file_id: str) -> None:
    await db[chunks_collection(meta_collection)].delete_many({"fileId": file_id})


def legacy_decode(data_field) -> bytes:
    """Decode the pre-chunking base64 ``data`` field (str or already-bytes)."""
    if data_field is None:
        return b""
    if isinstance(data_field, (bytes, bytearray)):
        return bytes(data_field)
    return base64.b64decode(data_field)
