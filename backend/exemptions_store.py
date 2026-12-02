"""Subject-wise submission exemptions (owner spec 02-Dec-2026).

A student declares exemptions from the app popup ("Do you have any
exemptions?"): picking subjects hides those subjects' resources and stops
submission reminders for them; the bottom action **"No exemption"** saves an
empty list (the student submits for everything).

Storage: ``student_exemptions`` {studentId, subjects[], updatedAt, updatedBy}.

This module is deliberately router-free so both the exemptions router and
``routers.student_dashboard`` (remind filter) can import it without cycles.
"""
from datetime import datetime, timezone
from typing import Any, Iterable

from db import STUDENT_EXEMPTIONS, get_db

# Canonical subjects — MUST stay identical to
# routers.student_dashboard.SOLVED_QUESTION_SUBJECTS (asserted by
# tests/test_exemptions.py so the two can never drift).
EXEMPTION_SUBJECTS: tuple[str, ...] = (
    "Accounts",
    "Law",
    "DT",
    "GST",
    "Costing",
    "Audit",
    "FM",
    "SM",
)

_SUBJECT_ALIASES: dict[str, str] = {
    "accounts": "Accounts",
    "account": "Accounts",
    "advaccounts": "Accounts",
    "advancedaccounting": "Accounts",
    "law": "Law",
    "corporatelaw": "Law",
    "dt": "DT",
    "directtax": "DT",
    "directtaxation": "DT",
    "incometax": "DT",
    "gst": "GST",
    "idt": "GST",
    "indirecttax": "GST",
    "indirecttaxation": "GST",
    "costing": "Costing",
    "cost": "Costing",
    "audit": "Audit",
    "fm": "FM",
    "financialmanagement": "FM",
    "sm": "SM",
    "strategicmanagement": "SM",
}


def canonical_subject(raw: Any) -> str:
    """Map any subject spelling onto the canonical name ('' when unknown)."""
    key = str(raw or "").strip().lower().replace(" ", "").replace("-", "")
    return _SUBJECT_ALIASES.get(key, "")


def normalize_subjects(raw: Any) -> list[str]:
    """Deduplicate + canonicalize a subject list into EXEMPTION_SUBJECTS order."""
    picked: set[str] = set()
    if isinstance(raw, (list, tuple)):
        for item in raw:
            subj = canonical_subject(item)
            if subj:
                picked.add(subj)
    return [s for s in EXEMPTION_SUBJECTS if s in picked]


async def get_exemption(db, student_id: str) -> dict | None:
    return await db[STUDENT_EXEMPTIONS].find_one(
        {"studentId": student_id}, {"_id": 0}
    )


async def save_exemption(
    db, student_id: str, subjects: Any, updated_by: str = "student"
) -> dict:
    clean = normalize_subjects(subjects)
    now = datetime.now(timezone.utc).isoformat()
    await db[STUDENT_EXEMPTIONS].update_one(
        {"studentId": student_id},
        {
            "$set": {
                "studentId": student_id,
                "subjects": clean,
                "updatedAt": now,
                "updatedBy": str(updated_by or "student"),
            }
        },
        upsert=True,
    )
    return {
        "studentId": student_id,
        "subjects": clean,
        "updatedAt": now,
        "updatedBy": str(updated_by or "student"),
    }


async def exempt_subjects(db, student_id: str) -> set[str]:
    doc = await get_exemption(db, student_id)
    return set(doc.get("subjects") or []) if doc else set()


async def all_exemptions(db) -> list[dict]:
    return [d async for d in db[STUDENT_EXEMPTIONS].find({}, {"_id": 0})]


def is_fully_exempt(exempt: Iterable[str]) -> bool:
    """True when every canonical subject is exempt (nothing left to submit)."""
    return set(EXEMPTION_SUBJECTS) <= set(exempt)
