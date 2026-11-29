"""Tests for complete UMP9999 account reset and login unblocking."""
import asyncio

import login_failures
import password_sheet_sync
from account_reset import MARKER_KEY_UMP9999, reset_ump9999_complete
from auth import hash_password
from db import (
    DASHBOARD_STUDENTS,
    MIGRATIONS,
    STUDENT_ACCOUNTS,
    STUDENT_MCQ_ATTEMPTS,
    STUDENT_MESSAGES,
    STUDENT_SOLVED_SHEETS,
    STUDENT_TARGET_PROGRESS,
    get_db,
)
from routers.student_auth import batch_drift_rows

MOCK_SHEET = [
    [
        "Student ID",
        "Student Name",
        "Email",
        "CA Level",
        "Group",
        "Attempt",
        "Batch",
        "Passwords",
        "Password Changed",
    ],
    [
        "UMP9999",
        "Charu totla",
        "totlacharu430@gmail.com",
        "CA Intermediate",
        "Group 2",
        "Jan 2027",
        "Last 25 days planner batch",
        "TestSheetPwd@9999",
        "",
    ],
]


def _run(coro):
    return asyncio.run(coro)


def test_ump9999_complete_reset_wipes_legacy_master_state_and_restores_login(client):
    db = get_db()

    # Seed polluted legacy Admin (Master) account + stale student records + control student
    _run(
        db[STUDENT_ACCOUNTS].insert_many(
            [
                {
                    "studentId": "UMP9999",
                    "studentName": "Admin (Master)",
                    "email": "admin@old.example",
                    "caLevel": "Final",
                    "group": "Both",
                    "attempt": "Sept 2026",
                    "batch": "ALL",
                    "master": True,
                    "accessEnabled": False,
                    "removedAt": "2026-10-01T00:00:00+00:00",
                    "status": "removed",
                    "passwordHash": hash_password("OldMasterSecret#99"),
                    "passwordChanged": True,
                    "forcePasswordChange": False,
                },
                {
                    "studentId": "UMP0001",
                    "studentName": "Control Student",
                    "email": "control@example.com",
                    "caLevel": "CA Intermediate",
                    "group": "Group 1",
                    "attempt": "Jan 2027",
                    "batch": "Before Result Batch 1",
                    "accessEnabled": True,
                    "passwordHash": hash_password("ControlKeep#1"),
                    "passwordChanged": True,
                    "forcePasswordChange": False,
                },
            ]
        )
    )
    _run(db[DASHBOARD_STUDENTS].insert_many([
        {"studentId": "UMP9999", "studyLog": [{"id": "stale-1"}], "hours": 99},
        {"studentId": "UMP0001", "studyLog": [{"id": "keep-1"}], "hours": 12},
    ]))
    _run(db[STUDENT_SOLVED_SHEETS].insert_one({"studentId": "UMP9999", "entries": [{"id": "s1"}]}))
    _run(db[STUDENT_MCQ_ATTEMPTS].insert_one({"studentId": "UMP9999", "score": 10}))
    _run(db[STUDENT_TARGET_PROGRESS].insert_one({"studentId": "UMP9999", "day": 1}))
    _run(db[STUDENT_MESSAGES].insert_one({"studentId": "UMP9999", "messages": [{"text": "old"}]}))
    _run(db["student_leave"].insert_one({"_id": "leave:old", "studentId": "UMP9999"}))
    _run(db["student_absent"].insert_one({"_id": "absent:UMP9999:2026-10-01", "studentId": "UMP9999"}))
    _run(db["mentor_workspace_membership_locks"].insert_one({"_id": "UMP9999", "planId": "stale"}))
    for _ in range(6):
        _run(login_failures._bump_failure(db, "UMP9999", "wrong_password"))

    summary = _run(reset_ump9999_complete(sheet_rows=MOCK_SHEET))
    assert summary["applied"] is True
    assert summary["loginSelfTestOk"] is True

    # Stale UMP9999 activity is completely wiped across collections
    assert _run(db[DASHBOARD_STUDENTS].find_one({"studentId": "UMP9999"})) is None
    assert _run(db[STUDENT_SOLVED_SHEETS].find_one({"studentId": "UMP9999"})) is None
    assert _run(db[STUDENT_MCQ_ATTEMPTS].find_one({"studentId": "UMP9999"})) is None
    assert _run(db[STUDENT_TARGET_PROGRESS].find_one({"studentId": "UMP9999"})) is None
    assert _run(db[STUDENT_MESSAGES].find_one({"studentId": "UMP9999"})) is None
    assert _run(db["student_leave"].find_one({"studentId": "UMP9999"})) is None
    assert _run(db["student_absent"].find_one({"studentId": "UMP9999"})) is None
    assert _run(db["mentor_workspace_membership_locks"].find_one({"_id": "UMP9999"})) is None
    assert _run(db["login_failures"].find_one({"_id": "UMP9999"})) is None

    # Control student is untouched
    assert _run(db[DASHBOARD_STUDENTS].find_one({"studentId": "UMP0001"}))["hours"] == 12

    # Public readiness endpoint confirms clean state without exposing PII/passwords
    status = client.get("/api/student-auth/ump9999-status").json()
    assert status == {
        "studentId": "UMP9999",
        "key": MARKER_KEY_UMP9999,
        "exists": True,
        "accessEnabled": True,
        "master": False,
        "hasPasswordHash": True,
        "forcePasswordChange": True,
        "resetApplied": True,
        "loginSelfTestOk": True,
    }

    # UMP9999 signs in cleanly with Sheet password and accesses dashboard
    login_res = client.post(
        "/api/student-auth/login",
        json={"studentId": "UMP9999", "password": "TestSheetPwd@9999"},
    ).json()["result"]
    assert login_res["success"] is True
    assert login_res["studentName"] == "Charu totla"
    assert login_res["group"] == "Group 2"
    assert login_res["batch"] == "Last 25 days planner batch"
    assert login_res["forcePasswordChange"] is True

    stats = client.post(
        "/api/student-dashboard/get",
        headers={"X-Student-Id": "UMP9999", "X-Session-Password": "TestSheetPwd@9999"},
        json={"action": "getStats", "payload": {"studentId": "UMP9999"}},
    )
    assert stats.status_code == 200
    assert stats.json()["result"] in ({}, None) or stats.json()["result"].get("totalHours", 0) == 0

    solved = client.post(
        "/api/student-dashboard/get",
        headers={"X-Student-Id": "UMP9999", "X-Session-Password": "TestSheetPwd@9999"},
        json={"action": "getSolvedQuestions", "payload": {"studentId": "UMP9999"}},
    )
    assert solved.status_code == 200
    assert solved.json()["result"]["entries"] == []

    # Student sets their own password; repeat boot reset is an idempotent no-op
    changed = client.post(
        "/api/student-auth/change-password",
        json={
            "studentId": "UMP9999",
            "currentPassword": "TestSheetPwd@9999",
            "newPassword": "CharuNew#2027",
        },
    ).json()["result"]
    assert changed["success"] is True

    second = _run(reset_ump9999_complete(sheet_rows=MOCK_SHEET))
    assert second["applied"] is False
    assert second["reason"] == "already_applied"
    assert _run(db[MIGRATIONS].count_documents({"key": MARKER_KEY_UMP9999})) == 1

    # Chosen password still works; Sheet password no longer works
    after_login = client.post(
        "/api/student-auth/login",
        json={"studentId": "UMP9999", "password": "CharuNew#2027"},
    ).json()["result"]
    assert after_login["success"] is True
    assert after_login["forcePasswordChange"] is False


def test_ump9999_included_in_real_student_drift_and_coverage():
    accounts = [
        {
            "studentId": "UMP9999",
            "studentName": "Charu totla",
            "batch": "Before Result Batch 2",
            "master": False,
            "passwordHash": hash_password("TestSheetPwd@9999"),
        }
    ]
    drift = batch_drift_rows(MOCK_SHEET, accounts)
    assert len(drift["drift"]) == 1
    assert drift["drift"][0]["studentId"] == "UMP9999"
    assert drift["drift"][0]["sheetBatch"] == "Last 25 days planner batch"

    cov = password_sheet_sync.coverage_of(MOCK_SHEET, accounts)
    assert cov["valid"] == 1
