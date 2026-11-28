"""Local development server: optionally seeds demo data or imports the real
generated content, then serves the API.

    # demo data (synthetic)
    MONGO_URL=memory:// DEV_AUTH_BYPASS=1 SEED_DEMO=1 python -m dev_server --port 8010

    # the REAL generated chapters (what ./run-backend.sh does)
    MONGO_URL=memory:// DEV_AUTH_BYPASS=1 IMPORT_GENERATED=1 \
        GENERATED_DIR=../student-dashboard-frontend/content-pipeline/generated \
        python -m dev_server

MONGO_URL=memory:// keeps the store inside THIS process, so the import has to
run here (in-process) rather than as a separate command.

DEV_AUTH_BYPASS=1 is local-development only (documented in .env.example);
production always requires JWT (mentor login).
"""
import asyncio
import os
import sys

import uvicorn

sys.path.insert(0, os.path.dirname(__file__))

from db import ensure_indexes  # noqa: E402


def _flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


async def bootstrap():
    """Prepare the DB before uvicorn starts serving."""
    await ensure_indexes()

    from persist import dump_store_sync, restore_store, should_persist, uses_real_mongo

    restored = False
    if uses_real_mongo():
        print("[dev_server] MONGO_URL is a real database — skipping JSON restore")
    elif should_persist():
        restored = await restore_store()
        if restored:
            print("[dev_server] restored previous mentor approvals from disk")

    # NEW: SEED_ALL=1 seeds 94 chapters x 50 = 4700 questions (real count)
    if _flag("SEED_ALL") and not restored:
        import seed_all_94
        await seed_all_94.seed_all()
        await dump_store_sync()
        print("[dev_server] SEED_ALL complete - 4700 questions ready")
        return

    if _flag("SEED_DEMO") and not restored:
        import seed_demo

        await seed_demo.seed()

    import_success = False
    if _flag("IMPORT_GENERATED"):
        from db import CONTENT_QUESTIONS, get_db

        existing = 0
        try:
            existing = await get_db()[CONTENT_QUESTIONS].count_documents({})
        except Exception as exc:
            print(f"[dev_server] could not count existing questions: {exc}")

        if existing and not _flag("IMPORT_FORCE"):
            print(
                f"[dev_server] store already has {existing} questions — "
                "skipping generated import (set IMPORT_FORCE=1 to re-import)"
            )
            import_success = True
        else:
            import import_original

            report = await import_original.run_import(
                os.environ.get("GENERATED_DIR"),
                purge_demo_data=not _flag("KEEP_DEMO"),
                force=_flag("IMPORT_FORCE"),
            )
            if not report.get("ok"):
                print("[dev_server] generated content not imported — will fallback to demo seed if available.")
            else:
                print(f"[dev_server] imported {report.get('chapters',0)} chapters, {report.get('questions',0)} questions")
                await dump_store_sync()
                import_success = True

    # FIX: If no generated content and no restore, auto-seed demo data so Review Queue doesn't show 0 questions
    # This prevents empty DB state that confuses users in envs without content-pipeline/generated
    if not import_success and not restored:
        # Check if DB is empty
        try:
            from db import get_db, CONTENT_QUESTIONS
            db = get_db()
            count = await db[CONTENT_QUESTIONS].count_documents({})
            if count == 0:
                print("[dev_server] DB empty and no generated content — seeding demo data for dev...")
                import seed_demo
                await seed_demo.seed()
                await dump_store_sync()
                print("[dev_server] demo seed complete")
        except Exception as e:
            print(f"[dev_server] fallback seed check failed: {e}")
            # Still try to seed if flag not set — better than empty DB
            if not _flag("SEED_DEMO"):
                try:
                    import seed_demo
                    await seed_demo.seed()
                    print("[dev_server] emergency demo seed done")
                except Exception as se:
                    print(f"[dev_server] seed failed: {se}")

    if _flag("SEED_STUDENT_PREVIEW") and not uses_real_mongo():
        await _seed_student_preview()


async def _seed_student_preview():
    """Local sandbox preview seed (never runs against real MongoDB)."""
    from datetime import timedelta
    from db import (
        DASHBOARD_SHARED,
        DASHBOARD_STUDENTS,
        MENTOR_TESTS,
        SOLVED_QUESTION_CHAPTERS,
        STUDENT_ACCOUNTS,
        STUDENT_SOLVED_SHEETS,
        get_db,
    )
    from routers.student_auth import StudentImportItem, upsert_student_account
    from routers.student_dashboard import (
        IST,
        _now,
        _rebuild_leaderboard,
        _recompute_stats,
        _weekly_reports_from_logs,
    )
    from datetime import datetime

    db = get_db()
    if await db[STUDENT_ACCOUNTS].count_documents({"studentId": "UMP0101"}) > 0:
        return

    today = datetime.now(IST).date()
    cohort = [
        ("UMP0101", "Aarav Sharma", "Demo@2026", "Group 1", "Super 75 Batch 1", 2.25, 24),
        ("UMP0102", "Riya Deshmukh", "Demo@2026", "Both Groups", "Super 75 Batch 1", 4.5, 28),
        ("UMP0103", "Karan Mehta", "Demo@2026", "Group 1", "Super 75 Batch 1", 3.5, 19),
        ("UMP0104", "Sneha Kulkarni", "Demo@2026", "Group 2", "Super 75 Batch 1", 3.0, 15),
        ("UMP0105", "Pranav Joshi", "Demo@2026", "Both Groups", "Super 75 Batch 1", 2.0, 11),
    ]
    weekly_pattern = [2.25, 2.5, 1.75, 2.0, 1.5, 1.25, 1.25]  # sums to 12.5h = 12h 30m!

    for idx, (sid, name, pw, grp, batch_name, base_h, streak_days) in enumerate(cohort):
        await upsert_student_account(
            StudentImportItem(
                studentId=sid,
                studentName=name,
                password=pw,
                email=f"{sid.lower()}@preview.ump.local",
                attempt="Jan 2027",
                batch=batch_name,
                group=grp,
                joinedOn=(today - timedelta(days=35)).isoformat(),
            )
        )
        logs = []
        for d_off in range(streak_days):
            day = today - timedelta(days=d_off)
            if sid == "UMP0101" and d_off < 7:
                hrs = weekly_pattern[d_off]
            else:
                hrs = round(max(1.5, base_h + ((d_off + idx) % 3) * 0.5 - 0.25), 2)
            logs.append({
                "date": day.isoformat(),
                "topic": "Accounts, Law, DT, GST" if "1" in grp or "Both" in grp else "Costing, Audit, FM, SM",
                "hours": hrs,
                "proof": "",
                "targetCompleted": "Yes",
                "tomorrowTarget": "Complete scheduled ICAI chapter practice",
                "submittedAt": _now(),
            })
        stats = _recompute_stats(logs, {})
        reports = _weekly_reports_from_logs(logs, stats)
        await db[DASHBOARD_STUDENTS].update_one(
            {"studentId": sid},
            {
                "$set": {
                    "studentId": sid,
                    "studentName": name,
                    "studyLog": logs,
                    "stats": stats,
                    "reports": reports,
                    "feedback": [
                        {
                            "id": f"FB-DEMO-{sid}",
                            "studentId": sid,
                            "date": today.isoformat(),
                            "mentor": "Ujjwal Pathak",
                            "message": "Strong 24-day streak! Keep separating DT and GST practice sheets daily.",
                        }
                    ],
                    "updatedAt": _now(),
                }
            },
            upsert=True,
        )

    # Seed Mentor-Created Chapter Assignments for Solved Questions (DT & GST separate)
    seeded_chapters = [
        {
            "chapterId": "SQCH-DT-04",
            "subject": "DT",
            "chapterName": "Ch 4 — Income under Head PGBP",
            "chapterNameLower": "ch 4 — income under head pgbp",
            "batch": "All Batches",
            "group": "Group 1",
            "targetQuestions": 25,
            "dueDate": (today + timedelta(days=2)).isoformat(),
            "createdAt": _now(),
            "updatedAt": _now(),
            "createdBy": "mentor",
        },
        {
            "chapterId": "SQCH-GST-06",
            "subject": "GST",
            "chapterName": "Ch 6 — Input Tax Credit (Sec 16-18)",
            "chapterNameLower": "ch 6 — input tax credit (sec 16-18)",
            "batch": "All Batches",
            "group": "Group 1",
            "targetQuestions": 20,
            "dueDate": (today + timedelta(days=3)).isoformat(),
            "createdAt": _now(),
            "updatedAt": _now(),
            "createdBy": "mentor",
        },
        {
            "chapterId": "SQCH-ACC-05",
            "subject": "Accounts",
            "chapterName": "Ch 5 — Amalgamation & Adjustments",
            "chapterNameLower": "ch 5 — amalgamation & adjustments",
            "batch": "All Batches",
            "group": "Group 1",
            "targetQuestions": 15,
            "dueDate": today.isoformat(),
            "createdAt": _now(),
            "updatedAt": _now(),
            "createdBy": "mentor",
        },
        {
            "chapterId": "SQCH-LAW-03",
            "subject": "Law",
            "chapterName": "Ch 3 — Prospectus & Allotment of Securities",
            "chapterNameLower": "ch 3 — prospectus & allotment of securities",
            "batch": "All Batches",
            "group": "Group 1",
            "targetQuestions": 18,
            "dueDate": (today + timedelta(days=4)).isoformat(),
            "createdAt": _now(),
            "updatedAt": _now(),
            "createdBy": "mentor",
        },
    ]
    for ch_doc in seeded_chapters:
        await db[SOLVED_QUESTION_CHAPTERS].update_one(
            {"chapterId": ch_doc["chapterId"]},
            {"$set": ch_doc},
            upsert=True,
        )

    # Seed separate Solved Sheets records in student_solved_sheets
    await db[STUDENT_SOLVED_SHEETS].update_one(
        {"studentId": "UMP0101", "date": today.isoformat()},
        {
            "$set": {
                "studentId": "UMP0101",
                "date": today.isoformat(),
                "subjects": {
                    "Accounts": {
                        "count": 15,
                        "chapterId": "SQCH-ACC-05",
                        "sheetName": "Ch 5 — Amalgamation & Adjustments",
                        "proofUrl": "/assets/ca-inter-study-handbook.pdf",
                    },
                    "DT": {
                        "count": 25,
                        "chapterId": "SQCH-DT-04",
                        "sheetName": "Ch 4 — Income under Head PGBP",
                        "proofUrl": "/assets/ca-inter-study-handbook.pdf",
                    },
                },
                "chapterSubmissions": [
                    {
                        "chapterId": "SQCH-ACC-05",
                        "subject": "Accounts",
                        "chapterName": "Ch 5 — Amalgamation & Adjustments",
                        "count": 15,
                        "proofUrl": "/assets/ca-inter-study-handbook.pdf",
                        "notes": "Completed all ICAI SM + RTP sums",
                        "submittedAt": _now(),
                    },
                    {
                        "chapterId": "SQCH-DT-04",
                        "subject": "DT",
                        "chapterName": "Ch 4 — Income under Head PGBP",
                        "count": 25,
                        "proofUrl": "/assets/ca-inter-study-handbook.pdf",
                        "notes": "Sec 28-44AD practice completed",
                        "submittedAt": _now(),
                    },
                ],
                "totalSolved": 40,
                "submittedAt": _now(),
                "updatedAt": _now(),
            }
        },
        upsert=True,
    )
    await db[STUDENT_SOLVED_SHEETS].update_one(
        {"studentId": "UMP0102", "date": today.isoformat()},
        {
            "$set": {
                "studentId": "UMP0102",
                "date": today.isoformat(),
                "subjects": {
                    "DT": {
                        "count": 28,
                        "chapterId": "SQCH-DT-04",
                        "sheetName": "Ch 4 — Income under Head PGBP",
                        "proofUrl": "/assets/ca-inter-study-handbook.pdf",
                    },
                    "GST": {
                        "count": 22,
                        "chapterId": "SQCH-GST-06",
                        "sheetName": "Ch 6 — Input Tax Credit (Sec 16-18)",
                        "proofUrl": "/assets/ca-inter-study-handbook.pdf",
                    },
                },
                "chapterSubmissions": [
                    {
                        "chapterId": "SQCH-DT-04",
                        "subject": "DT",
                        "chapterName": "Ch 4 — Income under Head PGBP",
                        "count": 28,
                        "proofUrl": "/assets/ca-inter-study-handbook.pdf",
                        "notes": "All RTP + MTP questions solved",
                        "submittedAt": _now(),
                    },
                    {
                        "chapterId": "SQCH-GST-06",
                        "subject": "GST",
                        "chapterName": "Ch 6 — Input Tax Credit (Sec 16-18)",
                        "count": 22,
                        "proofUrl": "/assets/ca-inter-study-handbook.pdf",
                        "notes": "Blocked credit Sec 17(5) questions done",
                        "submittedAt": _now(),
                    },
                ],
                "totalSolved": 50,
                "submittedAt": _now(),
                "updatedAt": _now(),
            }
        },
        upsert=True,
    )

    sample_notes = [
        {
            "id": "NOTE-ACC-05",
            "title": "Advanced Accounting — Ch 5: Financial Statement Adjustments",
            "description": "Complete ICAI concept capsule, journal treatments & exam illustrations.",
            "date": today.isoformat(),
            "subject": "Accounts",
            "category": "Super 75 Concept Notes",
            "series": "Super 75 Concept Notes",
            "chapter": "Chapter 5 - Adjustments",
            "url": "/assets/ca-inter-study-handbook.pdf",
            "fileUrl": "/assets/ca-inter-study-handbook.pdf",
            "fileName": "Accounts-Ch5-Adjustments.pdf",
            "batch": "All Batches",
            "group": "All Groups",
        },
        {
            "id": "NOTE-LAW-03",
            "title": "Corporate & Other Laws — Ch 3: Prospectus & Allotment",
            "description": "Section-by-section summary chart with case law triggers & penalty matrix.",
            "date": today.isoformat(),
            "subject": "Law",
            "category": "Super 75 Concept Notes",
            "series": "Super 75 Concept Notes",
            "chapter": "Chapter 3 - Prospectus & Allotment",
            "url": "/assets/ca-inter-study-handbook.pdf",
            "fileUrl": "/assets/ca-inter-study-handbook.pdf",
            "fileName": "Law-Ch3-Prospectus.pdf",
            "batch": "All Batches",
            "group": "All Groups",
        },
        {
            "id": "NOTE-DT-04",
            "title": "Direct Tax (DT) — Ch 4: Computation of Total Income & PGBP",
            "description": "Disallowance checklist u/s 36, 37, 40(a), 43B & depreciation working notes.",
            "date": today.isoformat(),
            "subject": "DT",
            "category": "Super 75 Tax Workbook",
            "series": "Super 75 Tax Workbook",
            "chapter": "Chapter 4 - Computation of Tax",
            "url": "/assets/ca-inter-study-handbook.pdf",
            "fileUrl": "/assets/ca-inter-study-handbook.pdf",
            "fileName": "DT-Ch4-PGBP-Workbook.pdf",
            "batch": "All Batches",
            "group": "All Groups",
        },
        {
            "id": "NOTE-GST-06",
            "title": "Goods & Services Tax (GST) — Ch 6: Input Tax Credit (Sec 16–18)",
            "description": "Blocked credits u/s 17(5), Rule 42/43 reversal steps & RTP illustrations.",
            "date": today.isoformat(),
            "subject": "GST",
            "category": "Super 75 Tax Workbook",
            "series": "Super 75 Tax Workbook",
            "chapter": "Chapter 6 - Input Tax Credit",
            "url": "/assets/ca-inter-study-handbook.pdf",
            "fileUrl": "/assets/ca-inter-study-handbook.pdf",
            "fileName": "GST-Ch6-ITC-Notes.pdf",
            "batch": "All Batches",
            "group": "All Groups",
        },
        {
            "id": "NOTE-COST-02",
            "title": "Cost & Management Accounting — Marginal Costing & CVP",
            "description": "Break-even, key factor decisions & P/V ratio master sheet.",
            "date": (today - timedelta(days=2)).isoformat(),
            "subject": "Costing",
            "category": "Super 75 Practice Sheets",
            "series": "Super 75 Practice Sheets",
            "chapter": "Chapter 2 - Marginal Costing",
            "url": "/assets/ca-inter-study-handbook.pdf",
            "fileUrl": "/assets/ca-inter-study-handbook.pdf",
            "fileName": "Costing-Marginal-Sheet.pdf",
            "batch": "All Batches",
            "group": "All Groups",
        },
        {
            "id": "NOTE-AUDIT-04",
            "title": "Auditing & Ethics — Audit Evidence & SA 500 Series",
            "description": "Keywords, audit procedures & assertion mapping for descriptive answers.",
            "date": (today - timedelta(days=3)).isoformat(),
            "subject": "Audit",
            "category": "Super 75 Concept Notes",
            "series": "Super 75 Concept Notes",
            "chapter": "Chapter 4 - Audit Evidence",
            "url": "/assets/ca-inter-study-handbook.pdf",
            "fileUrl": "/assets/ca-inter-study-handbook.pdf",
            "fileName": "Audit-SA500-Capsule.pdf",
            "batch": "All Batches",
            "group": "All Groups",
        },
    ]

    sample_announcements = [
        {
            "id": "ANN-101",
            "title": "Separate Daily Tracker & Solved Sheets Submissions Now Live",
            "body": "Log your daily study hours in Daily Tracker and upload your subject-wise practice sheets (DT & GST separate) in Solved Sheets before 11:30 PM IST.",
            "date": today.isoformat(),
            "batch": "All Batches",
            "group": "All Groups",
            "priority": "important",
            "author": "Ujjwal Pathak",
        },
        {
            "id": "ANN-102",
            "title": "Chapter-Wise Live Quiz — Direct Tax & Accounting Standards",
            "body": "Join today's timed 15-minute chapter-wise Live Quiz at 7:00 PM IST to benchmark accuracy and speed under exam conditions.",
            "date": today.isoformat(),
            "batch": "All Batches",
            "group": "All Groups",
            "priority": "info",
            "author": "Ujjwal Pathak",
        },
        {
            "id": "ANN-103",
            "title": "Weekend Cumulative Test — DT & GST (50 Marks)",
            "body": "Question paper unlocks tomorrow at 10:00 AM IST. Upload your scanned PDF answer sheet within the test window for mentor remarks.",
            "date": (today - timedelta(days=1)).isoformat(),
            "batch": "All Batches",
            "group": "All Groups",
            "priority": "important",
            "author": "Ujjwal Pathak",
        },
    ]

    await db[DASHBOARD_SHARED].update_one(
        {"_id": "shared"},
        {"$set": {"notes": sample_notes, "announcements": sample_announcements, "updatedAt": _now()}},
        upsert=True,
    )

    await db[MENTOR_TESTS].update_one(
        {"testId": "TEST-TAX-01"},
        {
            "$set": {
                "testId": "TEST-TAX-01",
                "title": "Test – Direct Tax & GST Computation",
                "subject": "DT",
                "chapter": "Chapter 4 - Computation of Tax",
                "chapters": ["Chapter 4 - Computation of Tax", "Chapter 6 - Input Tax Credit"],
                "kind": "paper-test",
                "published": True,
                "totalMarks": 50,
                "durationMinutes": 90,
                "batch": "Super 75 Batch 1",
                "group": "Group 1",
                "attempt": "Jan 2027",
                "paper_url": "/assets/ca-inter-study-handbook.pdf",
                "answer_sheet_text": "Model Key: Verify Sec 43B actual payment disallowances and Sec 17(5) blocked ITC working notes.",
                "createdAt": _now(),
            }
        },
        upsert=True,
    )

    await _rebuild_leaderboard(db)
    print("[dev_server] SEED_STUDENT_PREVIEW complete (UMP0101 / Demo@2026 ready)")


def main():
    port = int(os.environ.get("PORT", "8010"))
    asyncio.run(bootstrap())
    # server.py's startup hook also bootstraps when IMPORT_GENERATED/SEED_* are
    # set (for `uvicorn server:app` deployments); we already did it here.
    os.environ["BOOTSTRAP_DONE"] = "1"
    uvicorn.run("server:app", host="0.0.0.0", port=port, log_level="info")


if __name__ == "__main__":
    main()
