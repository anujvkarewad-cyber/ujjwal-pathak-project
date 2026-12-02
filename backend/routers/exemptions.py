"""Subject-wise submission exemptions — student popup + mentor matrix.

Student (X-Student-Id + X-Session-Password):
  GET  /exemptions/me   → own record; ``seen`` false means the
                          "Do you have any exemptions?" popup should show.
  POST /exemptions/me   → save the popup choice ("No exemption" = []).

Mentor:
  GET  /exemptions      → student × subject matrix (who to ask for what).
  PUT  /exemptions/{id} → mentor override for a student who cannot answer.
"""
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field

from auth import require_mentor
from db import STUDENT_ACCOUNTS, get_db
from exemptions_store import (
    EXEMPTION_SUBJECTS,
    all_exemptions,
    get_exemption,
    save_exemption,
)
from routers.dashboard_access import dashboard_student
from routers.student_auth import normalize_student_id

router = APIRouter(prefix="/api/student-dashboard", tags=["exemptions"])


class ExemptionSaveBody(BaseModel):
    subjects: list[str] = Field(default_factory=list)


@router.get("/exemptions/me")
async def my_exemptions(response: Response, principal=Depends(dashboard_student)):
    response.headers["Cache-Control"] = "no-store"
    doc = await get_exemption(get_db(), principal["studentId"])
    return {
        "studentId": principal["studentId"],
        "subjects": (doc or {}).get("subjects") or [],
        "updatedAt": (doc or {}).get("updatedAt"),
        "seen": doc is not None,
        "allSubjects": list(EXEMPTION_SUBJECTS),
    }


@router.post("/exemptions/me")
async def save_my_exemptions(
    body: ExemptionSaveBody, response: Response, principal=Depends(dashboard_student)
):
    response.headers["Cache-Control"] = "no-store"
    saved = await save_exemption(
        get_db(), principal["studentId"], body.subjects, updated_by="student"
    )
    return {**saved, "seen": True, "allSubjects": list(EXEMPTION_SUBJECTS)}


@router.get("/exemptions")
async def list_exemptions(_mentor=Depends(require_mentor)):
    """Student × subject matrix for the mentor's submission follow-ups."""
    db = get_db()
    exempt = {d.get("studentId"): d for d in await all_exemptions(db)}
    items: list[dict] = []
    async for acc in db[STUDENT_ACCOUNTS].find(
        {},
        {"_id": 0, "studentId": 1, "studentName": 1, "removedAt": 1, "status": 1, "master": 1},
    ):
        sid = normalize_student_id(str(acc.get("studentId") or ""))
        if (
            not sid
            or acc.get("master")
            or acc.get("removedAt")
            or str(acc.get("status") or "").lower() == "removed"
        ):
            continue
        doc = exempt.get(sid) or {}
        items.append(
            {
                "studentId": sid,
                "name": str(acc.get("studentName") or ""),
                "subjects": doc.get("subjects") or [],
                "updatedAt": doc.get("updatedAt"),
                "updatedBy": doc.get("updatedBy"),
            }
        )
    items.sort(key=lambda x: x["studentId"])
    return {"subjects": list(EXEMPTION_SUBJECTS), "items": items}


@router.put("/exemptions/{student_id}")
async def mentor_set_exemption(
    student_id: str, body: ExemptionSaveBody, _mentor=Depends(require_mentor)
):
    sid = normalize_student_id(student_id)
    if not sid:
        raise HTTPException(status_code=400, detail="Invalid student id.")
    db = get_db()
    account = await db[STUDENT_ACCOUNTS].find_one({"studentId": sid}, {"_id": 1})
    if not account:
        raise HTTPException(status_code=404, detail="Student not found.")
    saved = await save_exemption(db, sid, body.subjects, updated_by="mentor")
    return {**saved, "seen": True}
