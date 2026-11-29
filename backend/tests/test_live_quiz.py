"""End-to-end tests for Daily Live Quiz:
- Single-PDF MCQ + Answer Key extraction (`pypdf` real PDF + multipart upload)
- Default `ump0000_only` rollout gate vs `all` student rollout
- Group targeting (`Group 1`, `Group 2`, `Both Groups`, `exclusiveGroup`)
- ICAI grading (no negative marking) + fastest-time tie-breaker
- 2-stage anti-leak solutions (locked during window, unlocked after `windowEnd`)
- `UMP0000` test-attempt reset & leaderboard isolation from real students
- 300-concurrent-student room capacity & zero-503 concurrent auth/paper/submit
"""
from __future__ import annotations

import asyncio
import io
from datetime import datetime, timedelta, timezone

import pytest

from db import LIVE_QUIZZES, STUDENT_ACCOUNTS, get_db

IST = timezone(timedelta(hours=5, minutes=30))


def _run(coro):
    return asyncio.run(coro)


def _build_text_pdf(lines: list[str]) -> bytes:
    """Create a valid single-page PDF with selectable text readable by pypdf."""
    escaped_ops = ["BT", "/F1 11 Tf", "40 770 Td", "14 TL"]
    for line in lines:
        safe = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        escaped_ops.append(f"({safe}) Tj T*")
    escaped_ops.append("ET")
    stream_bytes = "\n".join(escaped_ops).encode("latin-1")

    objs: list[bytes] = []
    objs.append(b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n")
    objs.append(b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n")
    objs.append(
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>\nendobj\n"
    )
    objs.append(
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n"
    )
    objs.append(
        f"5 0 obj\n<< /Length {len(stream_bytes)} >>\nstream\n".encode("latin-1")
        + stream_bytes
        + b"\nendstream\nendobj\n"
    )

    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets: list[int] = [0]
    for obj in objs:
        offsets.append(out.tell())
        out.write(obj)
    xref_pos = out.tell()
    out.write(f"xref\n0 {len(objs) + 1}\n".encode("latin-1"))
    out.write(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.write(f"{off:010d} 00000 n \n".encode("latin-1"))
    out.write(
        f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode(
            "latin-1"
        )
    )
    return out.getvalue()


async def _seed_students():
    db = get_db()
    await db[STUDENT_ACCOUNTS].insert_many(
        [
            {
                "studentId": "UMP0000",
                "studentName": "Mentor Test Student",
                "password": "ump0000-pass",
                "batch": "Batch 1",
                "group": "Group 2",
                "attempt": "Jan 27",
                "master": True,
                "accessEnabled": True,
            },
            {
                "studentId": "UMP1001",
                "studentName": "Aarav Sharma",
                "password": "pass-1001",
                "batch": "Batch 1",
                "group": "Group 1",
                "attempt": "Jan 27",
                "accessEnabled": True,
            },
            {
                "studentId": "UMP1002",
                "studentName": "Diya Kulkarni",
                "password": "pass-1002",
                "batch": "Batch 1",
                "group": "Group 1",
                "attempt": "Jan 27",
                "accessEnabled": True,
            },
            {
                "studentId": "UMP2001",
                "studentName": "Rohan Joshi",
                "password": "pass-2001",
                "batch": "Batch 2",
                "group": "Group 2",
                "attempt": "Jan 27",
                "accessEnabled": True,
            },
            {
                "studentId": "UMP3001",
                "studentName": "Sneha Patil",
                "password": "pass-3001",
                "batch": "Batch 1",
                "group": "Both Groups",
                "attempt": "Jan 27",
                "accessEnabled": True,
            },
        ]
    )


def test_parse_daily_mcq_pdf_with_answer_key_and_explanations(client, mentor_headers):
    pdf_bytes = _build_text_pdf(
        [
            "CA INTER DAILY MCQ TEST - AUDITING & ASSURANCE",
            "1. Under SA 200, what level of assurance does an auditor obtain?",
            "(A) Absolute assurance",
            "(B) Reasonable assurance",
            "(C) Moderate assurance",
            "(D) Guarantee against fraud",
            "2. Casual vacancy in the office of a non-government company auditor (other than resignation) is filled by:",
            "(A) Shareholders at EGM within 3 months",
            "(B) Central Government within 30 days",
            "(C) Board of Directors within 30 days",
            "(D) Audit Committee within 60 days",
            "3. Reporting on fraud to the Central Government under Section 143(12) is triggered when fraud involves at least:",
            "(A) Rs. 1 Crore",
            "(B) Rs. 50 Lakhs",
            "(C) Rs. 5 Crore",
            "(D) Rs. 10 Lakhs",
            "ANSWER KEY & SOLUTIONS",
            "1. (B) - SA 200 requires the auditor to obtain reasonable assurance, not absolute assurance.",
            "2. (C) - Under Section 139(8)(i), casual vacancy other than resignation is filled by the Board within 30 days.",
            "3. (A) - Rule 13 prescribes Rs. 1 Crore or more for reporting to the Central Government in Form ADT-4.",
        ]
    )

    res = client.post(
        "/api/live-quiz/mentor/parse-pdf",
        headers=mentor_headers,
        files={"file": ("daily-audit-mcq.pdf", pdf_bytes, "application/pdf")},
        data={"defaultMarks": "2"},
    )
    assert res.status_code == 200, res.text
    payload = res.json()
    assert payload["ok"] is True
    assert payload["questionCount"] == 3
    assert payload["missingAnswerCount"] == 0
    q1, q2, q3 = payload["questions"]
    assert q1["correctOptionId"] == "B"
    assert q1["marks"] == 2
    assert "reasonable assurance" in q1["explanation"].lower()
    assert q2["correctOptionId"] == "C"
    assert q3["correctOptionId"] == "A"


def test_pdf_health_and_pymupdf_multi_page_extraction(client, mentor_headers, monkeypatch):
    import pymupdf

    health_res = client.get("/api/live-quiz/pdf-health")
    assert health_res.status_code == 200, health_res.text
    health = health_res.json()
    assert health["ok"] is True
    assert health["pymupdf"] is True
    assert health["pypdf"] is True
    assert health["extractedQuestions"] == 1

    # Real PyMuPDF-generated multi-page PDF with Answer Key on final page
    with pymupdf.open() as doc:
        p1 = doc.new_page()
        p1.insert_text(
            (48, 72),
            "Q1. Under Section 16(4) of the CGST Act, ITC must be availed on or before:\n"
            "(A) 20th October of next FY\n"
            "(B) 30th November of next FY or filing of annual return, whichever is earlier\n"
            "(C) 31st December of next FY\n"
            "(D) 30th September of next FY",
        )
        p2 = doc.new_page()
        p2.insert_text(
            (48, 72),
            "ANSWER KEY & EXPLANATIONS\n"
            "1. (B) - Amended Section 16(4) fixes 30th November following the end of the financial year.",
        )
        real_pdf = doc.tobytes()

    parse_res = client.post(
        "/api/live-quiz/mentor/parse-pdf",
        headers=mentor_headers,
        files={"file": ("gst-daily-quiz.pdf", real_pdf, "application/pdf")},
        data={"defaultMarks": "1"},
    )
    assert parse_res.status_code == 200, parse_res.text
    parsed = parse_res.json()
    assert parsed["ok"] is True
    assert parsed["pageCount"] == 2
    assert parsed["questionCount"] == 1
    assert parsed["questions"][0]["correctOptionId"] == "B"
    assert "30th november" in parsed["questions"][0]["explanation"].lower()

    # Scanned / image-only PDF fallback via Vision OCR when selectable text is absent
    with pymupdf.open() as img_doc:
        blank_page = img_doc.new_page(width=400, height=300)
        blank_page.draw_rect(pymupdf.Rect(20, 20, 380, 280), color=(0, 0, 0))
        scanned_pdf = img_doc.tobytes()

    async def _fake_vision(pdf_raw, default_marks=1):
        assert len(pdf_raw) > 100
        return [
            {
                "number": 1,
                "prompt": "Scanned MCQ: Which SA deals with Fraud?",
                "options": [
                    {"id": "A", "text": "SA 200"},
                    {"id": "B", "text": "SA 240"},
                    {"id": "C", "text": "SA 300"},
                    {"id": "D", "text": "SA 500"},
                ],
                "correctOptionId": "B",
                "explanation": "SA 240 covers Auditor's Responsibilities Relating to Fraud.",
                "marks": default_marks,
            }
        ]

    import live_quiz_pdf

    monkeypatch.setattr(live_quiz_pdf, "parse_scanned_pdf_with_vision", _fake_vision)
    ocr_res = client.post(
        "/api/live-quiz/mentor/parse-pdf",
        headers=mentor_headers,
        files={"file": ("scanned-quiz.pdf", scanned_pdf, "application/pdf")},
        data={"defaultMarks": "1"},
    )
    assert ocr_res.status_code == 200, ocr_res.text
    ocr_json = ocr_res.json()
    assert ocr_json["ok"] is True
    assert ocr_json["extractionMethod"] == "vision_ocr"
    assert ocr_json["questionCount"] == 1
    assert ocr_json["questions"][0]["correctOptionId"] == "B"


def test_separate_questions_pdf_and_answer_key_pdf_matching(client, mentor_headers):
    import json as _json
    import pymupdf

    # 1. Generate Questions-ONLY PDF (zero answers inside)
    with pymupdf.open() as q_doc:
        qp = q_doc.new_page()
        qp.insert_text(
            (45, 60),
            "1. Under SA 200, the overall objective of the independent auditor is:\n"
            "(A) Absolute assurance\n"
            "(B) Reasonable assurance\n"
            "(C) Guarantee of zero misstatement\n"
            "(D) Statutory certification\n\n"
            "2. Casual vacancy in the office of auditor (other than resignation) is filled by:\n"
            "(A) Shareholders in EGM\n"
            "(B) Central Government\n"
            "(C) Board of Directors within 30 days\n"
            "(D) Audit Committee\n\n"
            "3. Fraud reporting to Central Government in Form ADT-4 applies at or above:\n"
            "(A) Rs. 1 Crore\n"
            "(B) Rs. 50 Lakhs\n"
            "(C) Rs. 5 Crore\n"
            "(D) Rs. 10 Lakhs\n\n"
            "4. Standard on Quality Control is:\n"
            "(A) SA 220\n"
            "(B) SA 230\n"
            "(C) SA 240\n"
            "(D) SQC 1",
        )
        questions_pdf = q_doc.tobytes()

    # 2. Generate Separate Answer Key / Solutions PDF using mixed real-world ICAI styles
    #    - Q1: "1. (B) - Explanation..."
    #    - Q2: "Q2: Correct Option: (c) — Section 139(8)(i)..."
    #    - Q3: Option-text only without letter ("3. Rs. 1 Crore — Rule 13 prescribes...")
    #    - Q4: Table style ("4 | D")
    with pymupdf.open() as a_doc:
        ap = a_doc.new_page()
        ap.insert_text(
            (45, 60),
            "1. (B) - SA 200 requires reasonable assurance.\n"
            "Q2. Correct Answer: (c) - Section 139(8)(i) empowers the Board within 30 days.\n"
            "3. Rs. 1 Crore - Rule 13 fixes the threshold at Rs. 1 Crore.\n"
            "4 | D",
        )
        answers_pdf = a_doc.tobytes()

    # Step 1A: Upload Questions PDF first
    q_res = client.post(
        "/api/live-quiz/mentor/parse-pdf",
        headers=mentor_headers,
        files={"file": ("Audit_Questions.pdf", questions_pdf, "application/pdf")},
        data={"defaultMarks": "1"},
    )
    assert q_res.status_code == 200, q_res.text
    q_payload = q_res.json()
    assert q_payload["ok"] is True
    assert q_payload["questionCount"] == 4
    assert q_payload["missingAnswerCount"] == 4

    # Step 1B: Upload Separate Answer Key / Solutions PDF next
    a_res = client.post(
        "/api/live-quiz/mentor/parse-answer-pdf",
        headers=mentor_headers,
        files={"file": ("Audit_Answers.pdf", answers_pdf, "application/pdf")},
        data={"questions": _json.dumps(q_payload["questions"])},
    )
    assert a_res.status_code == 200, a_res.text
    a_payload = a_res.json()
    assert a_payload["ok"] is True
    assert a_payload["matchedAnswerCount"] == 4
    assert a_payload["missingAnswerCount"] == 0
    mq1, mq2, mq3, mq4 = a_payload["questions"]
    assert mq1["correctOptionId"] == "B"
    assert "reasonable assurance" in mq1["explanation"].lower()
    assert mq2["correctOptionId"] == "C"
    assert "139(8)" in mq2["explanation"]
    assert mq3["correctOptionId"] == "A"
    assert "rule 13" in mq3["explanation"].lower()
    assert mq4["correctOptionId"] == "D"

    # Also verify simultaneous 2-PDF upload (`file` + `answerFile` together)
    both_res = client.post(
        "/api/live-quiz/mentor/parse-pdf",
        headers=mentor_headers,
        files={
            "file": ("Audit_Questions.pdf", questions_pdf, "application/pdf"),
            "answerFile": ("Audit_Answers.pdf", answers_pdf, "application/pdf"),
        },
        data={"defaultMarks": "2"},
    )
    assert both_res.status_code == 200, both_res.text
    both_payload = both_res.json()
    assert both_payload["ok"] is True
    assert both_payload["questionCount"] == 4
    assert both_payload["matchedAnswerCount"] == 4
    assert both_payload["missingAnswerCount"] == 0
    assert [q["correctOptionId"] for q in both_payload["questions"]] == ["B", "C", "A", "D"]


def test_fema_wrapped_key_strip_page_footer_and_vertical_table_cells(client, mentor_headers):
    """Regression test for wrapped key strips ('10-B, 11-C, 12-C05'), kerning-glued option echoes,
    Q. No. headers, and PyMuPDF vertical newline table cells."""
    import json as _json
    import pymupdf

    questions = [
        {
            "id": "Q9",
            "number": 9,
            "prompt": "The family friend submits a US hospital estimate of USD 400,000 for the kidney transplant.",
            "options": [
                {"id": "A", "text": "Release only USD 250,000"},
                {"id": "B", "text": "Release any amount without documents"},
                {
                    "id": "C",
                    "text": "Release USD 250,000 without RBI approval and the additional amount on the basis of the medical estimate, without referring the case to RBI",
                },
                {"id": "D", "text": "Reject the request"},
            ],
            "correctOptionId": "",
            "explanation": "",
            "marks": 1,
        },
        {
            "id": "Q10",
            "number": 10,
            "prompt": "If Mrinal comes to India to take up business, when does she become resident under FEMA?",
            "options": [
                {"id": "A", "text": "Only after 182 days"},
                {"id": "B", "text": "From the date of her arrival for that purpose"},
                {"id": "C", "text": "After commercial operations"},
                {"id": "D", "text": "After RBI approval"},
            ],
            "correctOptionId": "",
            "explanation": "",
            "marks": 1,
        },
        {
            "id": "Q11",
            "number": 11,
            "prompt": "Advance payments received by StyleAura from overseas buyers for exports are generally:",
            "options": [
                {"id": "A", "text": "Prohibited"},
                {"id": "B", "text": "Allowed up to USD 10,000"},
                {"id": "C", "text": "Permissible if shipment is made within 1 year"},
                {"id": "D", "text": "Subject to prior CG approval"},
            ],
            "correctOptionId": "",
            "explanation": "",
            "marks": 1,
        },
        {
            "id": "Q12",
            "number": 12,
            "prompt": "Export proceeds realization period under FEMA is generally:",
            "options": [
                {"id": "A", "text": "3 months"},
                {"id": "B", "text": "6 months"},
                {"id": "C", "text": "9 months from date of export"},
                {"id": "D", "text": "24 months"},
            ],
            "correctOptionId": "",
            "explanation": "",
            "marks": 1,
        },
    ]

    with pymupdf.open() as a_doc:
        p1 = a_doc.new_page()
        p1.insert_text(
            (45, 60),
            "Answer Key: 9-C,\n"
            "10-B, 11-C, 12-C05\n\n"
            "9. (C) Release USD 250,000 without RBI approval and the additional amount on the basis of themedical estimate, without referring the case to RBIAn individual may ordinarily draw up to USD 250,000 for medical treatment abroad.\n"
            "10. (B) Under Section 2(v) of FEMA, she becomes resident from the date of her arrival.\n"
            "Q. No. 11\n"
            "(C)\n"
            "Advance payments are permissible if shipment is made within one year.",
        )
        ans_pdf = a_doc.tobytes()

    res = client.post(
        "/api/live-quiz/mentor/parse-answer-pdf",
        headers=mentor_headers,
        files={"file": ("FEMA_Answers.pdf", ans_pdf, "application/pdf")},
        data={"questions": _json.dumps(questions)},
    )
    assert res.status_code == 200, res.text
    payload = res.json()
    assert payload["ok"] is True
    assert payload["matchedAnswerCount"] == 4
    assert payload["missingAnswerCount"] == 0
    q9, q10, q11, q12 = payload["questions"]
    assert q9["correctOptionId"] == "C"
    assert q9["explanation"].startswith("An individual may ordinarily draw")
    assert q10["correctOptionId"] == "B"
    assert ", 11-C" not in q10["explanation"]
    assert "section 2(v)" in q10["explanation"].lower()
    assert q11["correctOptionId"] == "C"
    assert "within one year" in q11["explanation"].lower()
    assert q12["correctOptionId"] == "C"
    assert q12["explanation"] == ""


def test_ump0000_rollout_gate_and_group_targeting(client, mentor_headers):
    _run(_seed_students())
    now = datetime.now(IST)
    start_iso = (now - timedelta(minutes=2)).isoformat(timespec="seconds")
    end_iso = (now + timedelta(minutes=28)).isoformat(timespec="seconds")

    create_res = client.post(
        "/api/live-quiz/mentor/quizzes",
        headers=mentor_headers,
        json={
            "title": "Daily Live Quiz - Accounting AS 2",
            "group": "Group 1",
            "exclusiveGroup": False,
            "subject": "Advanced Accounting",
            "windowStart": start_iso,
            "windowEnd": end_iso,
            "durationMinutes": 30,
            "maxParticipants": 300,
            "status": "published",
            "questions": [
                {
                    "prompt": "Inventories under AS 2 are valued at:",
                    "options": [
                        {"id": "A", "text": "Cost only"},
                        {"id": "B", "text": "NRV only"},
                        {"id": "C", "text": "Lower of Cost and NRV"},
                        {"id": "D", "text": "Higher of Cost and NRV"},
                    ],
                    "correctOptionId": "C",
                    "explanation": "AS 2 mandates valuation at lower of cost and net realisable value.",
                    "marks": 1,
                }
            ],
        },
    )
    assert create_res.status_code == 200, create_res.text
    quiz_id = create_res.json()["quiz"]["quizId"]

    # 1. Default rolloutMode is ump0000_only -> UMP0000 sees it even though UMP0000's profile says Group 2!
    ump0_list = client.post(
        "/api/live-quiz/student/list",
        json={"studentId": "UMP0000", "password": "ump0000-pass"},
    )
    assert ump0_list.status_code == 200
    assert ump0_list.json()["enabled"] is True
    assert ump0_list.json()["activeQuiz"]["quizId"] == quiz_id

    # 2. Real Group 1 student UMP1001 gets enabled=False (stays on Coming Soon) while rolloutMode == ump0000_only
    g1_gated = client.post(
        "/api/live-quiz/student/list",
        json={"studentId": "UMP1001", "password": "pass-1001"},
    )
    assert g1_gated.status_code == 200
    assert g1_gated.json()["enabled"] is False
    assert g1_gated.json()["quizzes"] == []

    # 3. Mentor flips rolloutMode -> "all"
    flip = client.patch(
        "/api/live-quiz/mentor/settings",
        headers=mentor_headers,
        json={"rolloutMode": "all"},
    )
    assert flip.status_code == 200
    assert flip.json()["settings"]["rolloutMode"] == "all"

    # Now Group 1 (UMP1001) and Both Groups (UMP3001) see the Group 1 quiz, while Group 2 (UMP2001) does not!
    g1_open = client.post(
        "/api/live-quiz/student/list",
        json={"studentId": "UMP1001", "password": "pass-1001"},
    ).json()
    assert g1_open["enabled"] is True
    assert [q["quizId"] for q in g1_open["quizzes"]] == [quiz_id]

    both_open = client.post(
        "/api/live-quiz/student/list",
        json={"studentId": "UMP3001", "password": "pass-3001"},
    ).json()
    assert [q["quizId"] for q in both_open["quizzes"]] == [quiz_id]

    g2_open = client.post(
        "/api/live-quiz/student/list",
        json={"studentId": "UMP2001", "password": "pass-2001"},
    ).json()
    assert g2_open["enabled"] is True
    assert g2_open["quizzes"] == []


def test_icai_grading_tiebreak_antileak_and_ump0000_reset(client, mentor_headers):
    _run(_seed_students())
    client.patch(
        "/api/live-quiz/mentor/settings",
        headers=mentor_headers,
        json={"rolloutMode": "all"},
    )

    now = datetime.now(IST)
    start_iso = (now - timedelta(minutes=3)).isoformat(timespec="seconds")
    end_iso = (now + timedelta(minutes=27)).isoformat(timespec="seconds")

    create_res = client.post(
        "/api/live-quiz/mentor/quizzes",
        headers=mentor_headers,
        json={
            "title": "ICAI Pattern Tie-Break & Anti-Leak Quiz",
            "group": "Group 1",
            "subject": "Corporate & Other Laws",
            "windowStart": start_iso,
            "windowEnd": end_iso,
            "durationMinutes": 30,
            "status": "published",
            "questions": [
                {
                    "prompt": "Minimum members in a Public Company:",
                    "options": [
                        {"id": "A", "text": "2"},
                        {"id": "B", "text": "7"},
                        {"id": "C", "text": "15"},
                        {"id": "D", "text": "50"},
                    ],
                    "correctOptionId": "B",
                    "explanation": "Section 3(1)(a) requires at least 7 members for a public company.",
                    "marks": 2,
                },
                {
                    "prompt": "Maximum directors without special resolution:",
                    "options": [
                        {"id": "A", "text": "10"},
                        {"id": "B", "text": "12"},
                        {"id": "C", "text": "15"},
                        {"id": "D", "text": "20"},
                    ],
                    "correctOptionId": "C",
                    "explanation": "Section 149(1) allows up to 15 directors without special resolution.",
                    "marks": 2,
                },
            ],
        },
    )
    quiz_id = create_res.json()["quiz"]["quizId"]

    # Paper NEVER leaks correctOptionId or explanation
    paper_res = client.post(
        "/api/live-quiz/student/paper",
        json={"studentId": "UMP1001", "password": "pass-1001", "testId": quiz_id},
    )
    assert paper_res.status_code == 200
    paper = paper_res.json()
    for q in paper["questions"]:
        assert "correctOptionId" not in q
        assert "explanation" not in q

    # UMP0000 submits perfect 4/4 first — should NOT appear on real students' leaderboard!
    s_ump0 = client.post(
        "/api/live-quiz/student/submit",
        json={
            "studentId": "UMP0000",
            "password": "ump0000-pass",
            "testId": quiz_id,
            "answers": {"Q1": "B", "Q2": "C"},
        },
    )
    assert s_ump0.status_code == 200
    assert s_ump0.json()["score"] == 4

    # UMP1001 gets Q1 right (+2) and Q2 wrong (0, NO negative marking!) -> score = 2
    s_1001 = client.post(
        "/api/live-quiz/student/submit",
        json={
            "studentId": "UMP1001",
            "password": "pass-1001",
            "testId": quiz_id,
            "answers": {"Q1": "B", "Q2": "A"},
        },
    )
    assert s_1001.status_code == 200
    assert s_1001.json()["score"] == 2
    assert s_1001.json()["wrongCount"] == 1

    # UMP1002 also gets score = 2, and we give UMP1002 a faster timeSeconds to verify tie-breaker
    s_1002 = client.post(
        "/api/live-quiz/student/submit",
        json={
            "studentId": "UMP1002",
            "password": "pass-1002",
            "testId": quiz_id,
            "answers": {"Q1": "D", "Q2": "C"},
        },
    )
    assert s_1002.status_code == 200
    assert s_1002.json()["score"] == 2

    async def _adjust_times():
        db = get_db()
        await db["live_quiz_attempts"].update_one(
            {"quizId": quiz_id, "studentId": "UMP1001"}, {"$set": {"timeSeconds": 240}}
        )
        await db["live_quiz_attempts"].update_one(
            {"quizId": quiz_id, "studentId": "UMP1002"}, {"$set": {"timeSeconds": 115}}
        )

    _run(_adjust_times())
    from routers.live_quiz import invalidate_live_quiz_caches

    invalidate_live_quiz_caches(quiz_id)

    # Real student leaderboard excludes UMP0000 and ranks UMP1002 (#1, 115s) ahead of UMP1001 (#2, 240s)
    lb_real = client.post(
        "/api/live-quiz/student/result",
        json={"studentId": "UMP1001", "password": "pass-1001", "testId": quiz_id},
    ).json()
    assert [r["studentId"] for r in lb_real["rows"]] == ["UMP1002", "UMP1001"]
    assert lb_real["rank"] == 2
    assert lb_real["participants"] == 2

    # Stage 1 Review (window still active): isCorrect is shown, correctOptionId & explanation are withheld!
    rev_locked = client.post(
        "/api/live-quiz/student/review",
        json={"studentId": "UMP1001", "password": "pass-1001", "testId": quiz_id},
    ).json()
    assert rev_locked["unlocked"] is False
    assert rev_locked["questions"][0]["isCorrect"] is True
    assert rev_locked["questions"][0]["correctOptionId"] is None
    assert rev_locked["questions"][1]["isCorrect"] is False
    assert rev_locked["questions"][1]["correctOptionId"] is None
    assert rev_locked["questions"][1]["explanation"] is None

    # Move quiz window into the past -> Stage 2 Review unlocks full solutions!
    async def _expire_window():
        db = get_db()
        past_start = int((datetime.now(IST) - timedelta(minutes=45)).timestamp() * 1000)
        past_end = int((datetime.now(IST) - timedelta(minutes=10)).timestamp() * 1000)
        await db[LIVE_QUIZZES].update_one(
            {"quizId": quiz_id},
            {"$set": {"windowStartEpoch": past_start, "windowEndEpoch": past_end}},
        )

    _run(_expire_window())
    rev_unlocked = client.post(
        "/api/live-quiz/student/review",
        json={"studentId": "UMP1001", "password": "pass-1001", "testId": quiz_id},
    ).json()
    assert rev_unlocked["unlocked"] is True
    assert rev_unlocked["questions"][1]["correctOptionId"] == "C"
    assert "Section 149(1)" in rev_unlocked["questions"][1]["explanation"]

    # Reset UMP0000's attempt so mentor can dry-run again cleanly
    reset_res = client.post(
        f"/api/live-quiz/mentor/quizzes/{quiz_id}/reset-test-student?studentId=UMP0000",
        headers=mentor_headers,
    )
    assert reset_res.status_code == 200
    assert reset_res.json()["deletedCount"] == 1


def test_300_concurrent_students_capacity_and_zero_503(client, mentor_headers):
    """Simulate 301 Group 1 students + UMP0000 hitting the Live Quiz room concurrently."""

    async def _seed_301_group1_plus_master():
        db = get_db()
        docs = [
            {
                "studentId": "UMP0000",
                "studentName": "Master Tester",
                "password": "pw-0",
                "batch": "Batch 1",
                "group": "Group 1",
                "attempt": "Jan 27",
                "master": True,
                "accessEnabled": True,
            }
        ]
        for i in range(1, 302):
            sid = f"UMP{1000 + i:04d}"
            docs.append(
                {
                    "studentId": sid,
                    "studentName": f"Student {i}",
                    "password": f"pw-{i}",
                    "batch": "Batch 1",
                    "group": "Group 1",
                    "attempt": "Jan 27",
                    "accessEnabled": True,
                }
            )
        await db[STUDENT_ACCOUNTS].insert_many(docs)

    _run(_seed_301_group1_plus_master())
    client.patch(
        "/api/live-quiz/mentor/settings",
        headers=mentor_headers,
        json={"rolloutMode": "all"},
    )

    now = datetime.now(IST)
    create_res = client.post(
        "/api/live-quiz/mentor/quizzes",
        headers=mentor_headers,
        json={
            "title": "300-Seat Concurrent Stress Quiz",
            "group": "Group 1",
            "subject": "Taxation",
            "windowStart": (now - timedelta(minutes=1)).isoformat(timespec="seconds"),
            "windowEnd": (now + timedelta(minutes=29)).isoformat(timespec="seconds"),
            "durationMinutes": 30,
            "maxParticipants": 300,
            "status": "published",
            "questions": [
                {
                    "prompt": "Basic exemption limit under default regime (Sec 115BAC):",
                    "options": [
                        {"id": "A", "text": "Rs. 2,50,000"},
                        {"id": "B", "text": "Rs. 3,00,000"},
                        {"id": "C", "text": "Rs. 5,00,000"},
                        {"id": "D", "text": "Rs. 7,00,000"},
                    ],
                    "correctOptionId": "B",
                    "marks": 1,
                }
            ],
        },
    )
    quiz_id = create_res.json()["quiz"]["quizId"]

    import httpx
    from server import app

    async def _burst_300_students():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            # Fire 300 simultaneous paper fetches (cold auth -> semaphore + token -> paper cache)
            tasks = [
                ac.post(
                    "/api/live-quiz/student/paper",
                    json={
                        "studentId": f"UMP{1000 + i:04d}",
                        "password": f"pw-{i}",
                        "testId": quiz_id,
                    },
                )
                for i in range(1, 301)
            ]
            responses = await asyncio.gather(*tasks)
            statuses = [r.status_code for r in responses]
            assert all(code == 200 for code in statuses), f"Unexpected statuses: {set(statuses)}"

            # 301st real student is cleanly rejected with 409 Room Full (300/300)
            r301 = await ac.post(
                "/api/live-quiz/student/paper",
                json={
                    "studentId": "UMP1301",
                    "password": "pw-301",
                    "testId": quiz_id,
                },
            )
            assert r301.status_code == 409
            assert "300/300" in r301.json()["detail"]

            # UMP0000 (test account) can STILL enter and test even when 300/300 real seats are taken!
            r_ump0 = await ac.post(
                "/api/live-quiz/student/paper",
                json={"studentId": "UMP0000", "password": "pw-0", "testId": quiz_id},
            )
            assert r_ump0.status_code == 200

            # Concurrent submit across all 300 joined students using their issued liveQuizToken
            submit_tasks = [
                ac.post(
                    "/api/live-quiz/student/submit",
                    json={
                        "liveQuizToken": responses[idx].json()["liveQuizToken"],
                        "testId": quiz_id,
                        "answers": {"Q1": "B" if idx % 2 == 0 else "A"},
                    },
                )
                for idx in range(300)
            ]
            sub_res = await asyncio.gather(*submit_tasks)
            assert all(r.status_code == 200 for r in sub_res)

            # Concurrent leaderboard result reads across all 300 students
            result_tasks = [
                ac.post(
                    "/api/live-quiz/student/result",
                    json={
                        "liveQuizToken": responses[idx].json()["liveQuizToken"],
                        "testId": quiz_id,
                    },
                )
                for idx in range(300)
            ]
            res_reads = await asyncio.gather(*result_tasks)
            assert all(r.status_code == 200 for r in res_reads)
            assert res_reads[0].json()["participants"] == 300

    _run(_burst_300_students())


def test_case_study_extraction_and_per_question_timer_end_to_end(client, mentor_headers):
    """Verify ICAI Case Scenario extraction (preamble + mid-paper range) and per-question timer."""
    _run(_seed_students())

    raw_paper = """
    Case Scenario 1:
    Read the following case scenario and answer Question Nos. 1 to 2:
    Apex Exports Ltd., an Indian resident company, realized USD 2,50,000 from export of software
    and wishes to retain foreign currency in an EEFC account with an Authorized Dealer Category-I bank.

    1. Under FEMA, 1999, an EEFC account can be maintained only in the form of:
    (A) Term deposit earning fixed interest
    (B) Non-interest bearing current account
    (C) Recurring deposit account
    (D) Savings account with 4% interest

    2. Who regulates capital account transactions under Section 6 of FEMA, 1999?
    (A) SEBI exclusively
    (B) Reserve Bank of India in consultation with Central Government
    (C) Ministry of Corporate Affairs
    (D) Directorate General of Foreign Trade
    Standalone MCQs
    3. Audit documentation is governed by which Standard on Auditing?
    (A) SA 200
    (B) SA 230
    (C) SA 240
    (D) SA 315

    ANSWER KEY
    1. (B) - EEFC accounts are non-interest bearing current accounts.
    2. (B) - RBI in consultation with the Central Government.
    3. (B) - SA 230 deals with Audit Documentation.
    """

    parsed = client.post(
        "/api/live-quiz/mentor/parse-pdf",
        headers=mentor_headers,
        json={"fileName": "case-study-mcq.pdf", "rawText": raw_paper, "defaultMarks": 2},
    )
    assert parsed.status_code == 200
    qs = parsed.json()["questions"]
    assert len(qs) == 3
    assert "Apex Exports Ltd." in qs[0]["caseStudy"]
    assert "Apex Exports Ltd." in qs[1]["caseStudy"]
    # Option D of Q2 must NOT contain 'Standalone MCQs'
    assert "Standalone" not in qs[1]["options"][3]["text"]
    # Q3 is a standalone MCQ after 'Standalone MCQs' -> empty caseStudy
    assert qs[2]["caseStudy"] == ""

    now = datetime.now(IST)
    create_res = client.post(
        "/api/live-quiz/mentor/quizzes",
        headers=mentor_headers,
        json={
            "title": "FEMA Case Study + 120s Per-Question Timer",
            "group": "Group 1",
            "subject": "Law",
            "windowStart": (now - timedelta(minutes=1)).isoformat(timespec="seconds"),
            "durationMinutes": 2,  # 3 questions * 120s = 6 min -> auto-upscales to 6 min!
            "questionTimeSeconds": 120,
            "status": "published",
            "questions": qs,
        },
    )
    assert create_res.status_code == 200
    created_quiz = create_res.json()["quiz"]
    assert created_quiz["questionTimeSeconds"] == 120
    assert created_quiz["durationMinutes"] == 6
    quiz_id = created_quiz["quizId"]

    # UMP0000 sees questionTimeSeconds in /student/list, /student/join, and caseStudy + timeSeconds in /student/paper
    lst = client.post(
        "/api/live-quiz/student/list",
        json={"studentId": "UMP0000", "password": "ump0000-pass"},
    ).json()
    assert lst["enabled"] is True
    assert lst["activeQuiz"]["questionTimeSeconds"] == 120

    paper = client.post(
        "/api/live-quiz/student/paper",
        json={"studentId": "UMP0000", "password": "ump0000-pass", "testId": quiz_id},
    ).json()
    assert paper["questionTimeSeconds"] == 120
    assert paper["questions"][0]["timeSeconds"] == 120
    assert "Apex Exports Ltd." in paper["questions"][0]["caseStudy"]
    assert "Apex Exports Ltd." in paper["questions"][1]["caseStudy"]
    assert paper["questions"][2]["caseStudy"] == ""


def test_as_astra_coaching_series_mcqs_and_suggested_answers_pdf(client, mentor_headers):
    import pymupdf

    with pymupdf.open() as q_doc:
        qp1 = q_doc.new_page()
        qp1.insert_text(
            (45, 55),
            "AS- ASTRA | AS MCQ PRACTICE SERIES\n"
            "2\n"
            "M-1 Under AS 2, fixed production overheads are allocated based on:\n"
            "(a) Actual production (b) Normal capacity\n"
            "(c) Sales volume (d) Maximum plant capacity\n\n"
            "M-2 Which statement regarding administrative overheads is INCORRECT under AS 2?\n"
            "(a) Necessary storage costs are included (b) Variable production overheads use actual use\n"
            "(c) Directly attributable purchase costs are included (d) Administrative overheads are always included\n\n"
            "Case Scenario: Read the following facts and answer M-3 to M-4:\n"
            "Zenith Traders purchased 20,000 kg of material at Rs. 155 per kg plus recoverable GST of Rs. 3,00,000 "
            "and direct transit freight of Rs. 5,00,000. Normal transit loss is 3%. Actual receipt was 19,000 kg "
            "and 17,600 kg was consumed.\n\n"
            "M-3 Total cost of purchase of material is:\n"
            "(a) Rs. 36,00,000 (b) Rs. 39,00,000\n"
            "(c) Rs. 31,00,000 (d) Rs. 34,00,000\n",
        )
        qp2 = q_doc.new_page()
        qp2.insert_text(
            (45, 55),
            "AS- ASTRA | AS MCQ PRACTICE SERIES\n"
            "3\n"
            "M-4 Value of closing stock of raw material is:\n"
            "(a) Rs. 2,17,000 (b) Rs. 2,52,000\n"
            "(c) Rs. 2,65,200 (d) Rs. 2,59,700\n\n"
            "Standalone MCQs\n"
            "M-5 A partly finished unit costs Rs. 530; completion cost is Rs. 310; selling price is Rs. 750 with 8% brokerage. Value is:\n"
            "(a) Rs. 530 (b) Rs. 380\n"
            "(c) Rs. 440 (d) Rs. 750\n",
        )
        q_pdf = q_doc.tobytes()

    with pymupdf.open() as a_doc:
        ap1 = a_doc.new_page()
        ap1.insert_text(
            (45, 55),
            "AS- ASTRA • ADVANCED ACCOUNTING\nAS 2 | VALUATION OF INVENTORIES\nSUGGESTED ANSWERS",
        )
        ap2 = a_doc.new_page()
        ap2.insert_text(
            (45, 55),
            "AS- ASTRA | AS MCQ PRACTICE SERIES\n"
            "2\n"
            "ANSWER KEY\n"
            "M-1\n(b)\nM-2\n(d)\nM-3\n(a)\nM-4\n(d)\nM-5\n(b)\n"
            "SUGGESTED EXPLANATIONS\n"
            "M-1 • (b) Fixed production overheads allocated on normal capacity are part of conversion cost.\n"
            "M-2 • (d) Administrative overheads are included only when they bring inventory to present location. "
            "The Study Material key is (d), the clearly wrong statement.\n"
            "M-3 • (a) Purchase price net of recoverable GST is Rs. 31,00,000 plus transit Rs. 5,00,000 = Rs. 36,00,000.\n",
        )
        ap3 = a_doc.new_page()
        ap3.insert_text(
            (45, 55),
            "AS- ASTRA | AS MCQ PRACTICE SERIES\n"
            "3\n"
            "M-4 • (d)\n"
            "Closing stock = 19,000 kg - 17,600 kg = 1,400 kg valued at normal rate = Rs. 2,59,700.\n"
            "M-5 • (b) NRV = 750 - 310 - 60 = Rs. 380, lower than cost Rs. 530.\n",
        )
        a_pdf = a_doc.tobytes()

    # Also verify NUL-byte minus restoration directly on raw answer text
    from live_quiz_pdf import parse_answer_key_from_text

    nul_map = parse_answer_key_from_text("M-5 • (b) NRV = 750 \x00 310 \x00 60 = ₹380")
    assert nul_map[5]["answer"] == "B"
    assert "750 − 310 − 60 = ₹380" in nul_map[5]["explanation"]

    res = client.post(
        "/api/live-quiz/mentor/parse-pdf",
        headers=mentor_headers,
        files={
            "file": ("AS_2_mcq.pdf", q_pdf, "application/pdf"),
            "answerFile": ("AS_2_mcq_ans.pdf", a_pdf, "application/pdf"),
        },
    )
    assert res.status_code == 200, res.text
    payload = res.json()
    assert payload["ok"] is True
    assert payload["questionCount"] == 5
    assert payload["matchedAnswerCount"] == 5
    assert payload["missingAnswerCount"] == 0

    qs = payload["questions"]
    assert [q["correctOptionId"] for q in qs] == ["B", "D", "A", "D", "B"]
    assert all(len(q["options"]) == 4 for q in qs)
    # M-2 full paragraph preserved (not truncated at "Study Material key is (d)")
    assert qs[1]["explanation"].startswith("Administrative overheads are included only")
    # M-3 & M-4 inherit Case Scenario, while M-5 after Standalone MCQs does not
    assert "Zenith Traders" in qs[2]["caseStudy"]
    assert "Zenith Traders" in qs[3]["caseStudy"]
    assert qs[4]["caseStudy"] == ""
    # M-4 newline-after-(d) explanation captured cleanly without running header pollution
    assert "2,59,700" in qs[3]["explanation"]
    assert "AS MCQ PRACTICE SERIES" not in qs[3]["explanation"]


def test_topic_wise_summary_solved_questions_pdf_conversion_and_answer_only_detection(client, mentor_headers):
    import pymupdf

    with pymupdf.open() as sum_doc:
        sp1 = sum_doc.new_page()
        sp1.insert_text(
            (45, 55),
            "CA INTER SUPER 75\n"
            "AS 2 | VALUATION OF INVENTORIES\n"
            "COMPREHENSIVE SUMMARY - NOTES BY N | 2\n"
            "Question 19 - Empty bottles: asset or scrap?\n"
            "Night Ltd. sells beverages in bars, collects empty bottles left behind, keeps detailed records "
            "and sells them via tender. Decide whether year-end bottles are inventory under AS 2 or scrap.\n"
            "Solution\n"
            "The bottles are assets controlled by the entity. Since they are held for sale and subject to "
            "detailed controlled recording, they are inventory under AS 2, not merely scrap.\n"
            "2. COMPONENTS OF COST\n"
            "A. Cost of purchase — stock-in-trade\n"
            "Invoice price less trade discount plus non-refundable taxes.\n"
            "B. Cost of conversion — finished goods\n"
            "Direct labour plus variable and fixed production overheads.\n"
            "Question 10 - Joint cost allocation after by-product and scrap\n"
            "Vijoy Ltd. produces MP1 and MP2. Outputs: MP1 6,250 units (closing stock 800); MP2 5,000 units "
            "(closing stock 200). Net joint cost to allocate in 2:1 sales value ratio is Rs. 3,04,000. "
            "Calculate closing stock of MP1 and MP2.",
        )
        sp2 = sum_doc.new_page()
        sp2.insert_text(
            (45, 55),
            "CA INTER SUPER 75\n"
            "AS 2 | VALUATION OF INVENTORIES\n"
            "COMPREHENSIVE SUMMARY - NOTES BY N | 3\n"
            "Solution\n"
            "MP1 cost per unit\n"
            "Rs. 2,02,667 / 6,250\n"
            "Rs. 32.43\n"
            "MP2 cost per unit\n"
            "Rs. 1,01,333 / 5,000\n"
            "Rs. 20.27\n"
            "Closing stock MP1\n"
            "800 * Rs. 32.43\n"
            "Rs. 25,944\n"
            "Closing stock MP2\n"
            "200 * Rs. 20.27\n"
            "Rs. 4,054\n"
            "Question 14 - Two NRV situations\n"
            "Raw material X: 500 units costing Rs. 220 (replacement Rs. 150).\n"
            "Finished goods Y: 1,200 units costing Rs. 330.\n"
            "Calculate closing stock when (i) NRV of Y is Rs. 400 and (ii) NRV is Rs. 300.\n"
            "Solution\n"
            "(i) NRV Y = Rs. 400\n"
            "Rs. 5,06,000\n"
            "(ii) NRV Y = Rs. 300\n"
            "Rs. 4,35,000\n"
            "7. COST FORMULAS AND RETAIL METHOD\n"
            "FIFO and weighted average are permitted.",
        )
        sum_pdf = sum_doc.tobytes()

    sum_res = client.post(
        "/api/live-quiz/mentor/parse-pdf",
        headers=mentor_headers,
        files={"file": ("AS2_Summary_Super75.pdf", sum_pdf, "application/pdf")},
    )
    assert sum_res.status_code == 200, sum_res.text
    s_data = sum_res.json()
    assert s_data["ok"] is True
    assert s_data["extractionMethod"].startswith("solved_questions")
    assert s_data["questionCount"] == 3
    assert s_data["missingAnswerCount"] == 0
    s_qs = s_data["questions"]
    assert [q["number"] for q in s_qs] == [19, 10, 14]
    assert all(len(q["options"]) == 4 and q["correctOptionId"] in {"A", "B", "C", "D"} for q in s_qs)

    q10_ans_txt = next(o["text"] for o in s_qs[1]["options"] if o["id"] == s_qs[1]["correctOptionId"])
    assert q10_ans_txt == "MP1: ₹25,944; MP2: ₹4,054"
    q14_ans_txt = next(o["text"] for o in s_qs[2]["options"] if o["id"] == s_qs[2]["correctOptionId"])
    assert q14_ans_txt == "(i) ₹5,06,000 and (ii) ₹4,35,000"

    # Also verify Step 1A auto-detects an Answer-Key-only PDF so Mentor Studio queues it into Step 1B
    with pymupdf.open() as ans_only_doc:
        ap = ans_only_doc.new_page()
        ap.insert_text(
            (45, 55),
            "SUGGESTED ANSWERS\nANSWER KEY\nM-1\n(b)\nM-2\n(a)\nM-3\n(c)\n"
            "SUGGESTED EXPLANATIONS\nM-1 • (b) Normal capacity.\nM-2 • (a) Retain at cost.\nM-3 • (c) Primary packing.",
        )
        ans_only_pdf = ans_only_doc.tobytes()

    ans_step1a = client.post(
        "/api/live-quiz/mentor/parse-pdf",
        headers=mentor_headers,
        files={"file": ("AS_2_mcq_ans.pdf", ans_only_pdf, "application/pdf")},
    )
    assert ans_step1a.status_code == 200
    a_data = ans_step1a.json()
    assert a_data["ok"] is False
    assert a_data["detectedAsAnswerKeyPdf"] is True
    assert a_data["detectedAnswerCount"] == 3

    health = client.get("/api/live-quiz/pdf-health").json()
    assert health["ok"] is True
    assert health["coachingSeriesSelfTestOk"] is True
    assert health["multiChapterSelfTestOk"] is True


def test_mixed_multi_chapter_combined_and_separate_pdfs(client, mentor_headers):
    """Verify 2+ chapters combined into one PDF (both bottom-key and interleaved-key)
    and separate Questions + Answer Key PDFs where numbering restarts 1..N per chapter."""
    import json as _json
    import pymupdf

    # 1. Interleaved single PDF: Ch 1 Q1..Q2 -> Ch 1 Key -> Ch 2 Q1..Q2 -> Ch 2 Key
    with pymupdf.open() as inter_doc:
        p1 = inter_doc.new_page()
        p1.insert_text(
            (45, 55),
            "CHAPTER 1: AS 2 INVENTORIES\n"
            "1. AS 2 values inventory at:\n"
            "(A) Cost only\n"
            "(B) Lower of cost and NRV\n"
            "(C) Selling price\n"
            "(D) Replacement cost\n\n"
            "2. Abnormal waste under AS 2 is:\n"
            "(A) Added to cost\n"
            "(B) Deferred\n"
            "(C) Charged to P&L\n"
            "(D) Capitalised\n\n"
            "ANSWER KEY - CHAPTER 1\n"
            "1. (B) - Para 5 mandates lower of cost and NRV.\n"
            "2. (C) - Abnormal waste is expensed in P&L.\n",
        )
        p2 = inter_doc.new_page()
        p2.insert_text(
            (45, 55),
            "CHAPTER 2: AS 10 PPE\n"
            "1. AS 10 applies to:\n"
            "(A) Property, Plant and Equipment\n"
            "(B) Biological assets\n"
            "(C) Wasting mineral rights\n"
            "(D) Goodwill\n\n"
            "2. Depreciation begins when the asset is:\n"
            "(A) Purchased\n"
            "(B) Paid for\n"
            "(C) Ordered\n"
            "(D) Available for use\n\n"
            "SUGGESTED ANSWERS - CHAPTER 2\n"
            "1. (A) - AS 10 covers tangible PPE.\n"
            "2. (D) - Depreciation starts when available for use.\n",
        )
        inter_pdf = inter_doc.tobytes()

    inter_res = client.post(
        "/api/live-quiz/mentor/parse-pdf",
        headers=mentor_headers,
        files={"file": ("Combined_Interleaved_AS2_AS10.pdf", inter_pdf, "application/pdf")},
    )
    assert inter_res.status_code == 200, inter_res.text
    inter_data = inter_res.json()
    assert inter_data["ok"] is True
    assert inter_data["questionCount"] == 4
    assert inter_data["missingAnswerCount"] == 0
    assert [q["correctOptionId"] for q in inter_data["questions"]] == ["B", "C", "A", "D"]
    assert "para 5" in inter_data["questions"][0]["explanation"].lower()
    assert "available for use" in inter_data["questions"][3]["explanation"].lower()

    # 2. Separate Multi-Chapter Questions PDF (M-1..M-3 for AS 2 + M-1..M-3 for AS 10)
    #    paired with Separate Multi-Chapter Answer PDF using MIXED formats across chapters:
    #    - Ch 1 has BOTH a Quick Key strip AND Detailed Explanations (double-run within Ch 1)
    #    - Ch 2 has explicit Answer lines AND an option-text-only answer (no letter!) on M-3
    with pymupdf.open() as mq_doc:
        mqp1 = mq_doc.new_page()
        mqp1.insert_text(
            (45, 55),
            "CHAPTER 1: AS 2 PRACTICE\n"
            "M-1 Fixed overheads are allocated on:\n"
            "(a) Actual output (b) Normal capacity\n"
            "(c) Sales units (d) Peak capacity\n\n"
            "M-2 Primary packing cost is:\n"
            "(a) Selling cost (b) Excluded\n"
            "(c) Included in inventory cost (d) Finance cost\n\n"
            "M-3 Interest on working capital loan for routine inventory is:\n"
            "(a) Added to inventory (b) Capitalised\n"
            "(c) Deferred revenue (d) Excluded from inventory cost\n",
        )
        mqp2 = mq_doc.new_page()
        mqp2.insert_text(
            (45, 55),
            "CHAPTER 2: AS 10 PRACTICE\n"
            "M-1 Initial recognition of PPE is at:\n"
            "(a) Cost (b) Market value\n"
            "(c) Fair value only (d) NRV\n\n"
            "M-2 Routine servicing and day-to-day repairs of PPE are:\n"
            "(a) Added to PPE (b) Recognised in P&L as incurred\n"
            "(c) Revaluation reserve (d) Capitalised\n\n"
            "M-3 Carrying amount under AS 10 means:\n"
            "(a) Historical cost only\n"
            "(b) Residual value\n"
            "(c) Cost less accumulated depreciation and impairment\n"
            "(D) Replacement value\n",
        )
        mq_pdf = mq_doc.tobytes()

    with pymupdf.open() as ma_doc:
        map1 = ma_doc.new_page()
        map1.insert_text(
            (45, 55),
            "CHAPTER 1 - ANSWER KEY\n"
            "M-1 (b) M-2 (c) M-3 (d)\n"
            "SUGGESTED EXPLANATIONS - CHAPTER 1\n"
            "M-1 - (b) Normal capacity is used for fixed overheads.\n"
            "M-2 - (c) Primary packing brings goods to salable condition.\n"
            "M-3 - (d) AS 16 / AS 2 excludes routine borrowing cost.\n",
        )
        map2 = ma_doc.new_page()
        map2.insert_text(
            (45, 55),
            "CHAPTER 2 - SUGGESTED SOLUTIONS\n"
            "M-1: Correct Answer: (a) - PPE that qualifies is measured at cost.\n"
            "M-2: (b) - Day-to-day servicing is expensed in P&L.\n"
            "M-3. Cost less accumulated depreciation and impairment - Per AS 10 definitions.\n",
        )
        ma_pdf = ma_doc.tobytes()

    # Step 1A: Verify Answer-only upload into Step 1A counts all 6 answers across both chapters!
    detect_res = client.post(
        "/api/live-quiz/mentor/parse-pdf",
        headers=mentor_headers,
        files={"file": ("AS2_AS10_Answers.pdf", ma_pdf, "application/pdf")},
    )
    assert detect_res.status_code == 200
    assert detect_res.json()["detectedAsAnswerKeyPdf"] is True
    assert detect_res.json()["detectedAnswerCount"] == 6

    # Step 1A + Step 1B together:
    q_only_res = client.post(
        "/api/live-quiz/mentor/parse-pdf",
        headers=mentor_headers,
        files={"file": ("AS2_AS10_Questions.pdf", mq_pdf, "application/pdf")},
    )
    assert q_only_res.status_code == 200
    q_only_data = q_only_res.json()
    assert q_only_data["questionCount"] == 6
    assert q_only_data["missingAnswerCount"] == 6

    paired_res = client.post(
        "/api/live-quiz/mentor/parse-answer-pdf",
        headers=mentor_headers,
        files={"file": ("AS2_AS10_Answers.pdf", ma_pdf, "application/pdf")},
        data={"questions": _json.dumps(q_only_data["questions"])},
    )
    assert paired_res.status_code == 200, paired_res.text
    paired = paired_res.json()
    assert paired["ok"] is True
    assert paired["matchedAnswerCount"] == 6
    assert paired["missingAnswerCount"] == 0
    assert [q["correctOptionId"] for q in paired["questions"]] == ["B", "C", "D", "A", "B", "C"]
    assert "normal capacity" in paired["questions"][0]["explanation"].lower()
    assert "measured at cost" in paired["questions"][3]["explanation"].lower()
    assert "as 10 definitions" in paired["questions"][5]["explanation"].lower()


def test_per_question_timer_no_30min_wait_and_configurable_lobby(client, mentor_headers):
    """Verify:
    1. A 15-question quiz at 15s/question auto-fits durationMinutes (4 min, NOT 30 min) and
       sets solutionUnlockAt = windowStart + 225s so students NEVER wait 30 minutes for answers.
    2. Solutions unlock the exact second the 225s per-question schedule finishes (even while
       the late-join grace window is still open), while staying locked mid-round.
    3. answerReleaseMode = 'instant_on_submit' unlocks solutions immediately upon submit.
    4. Configurable lobbyMinutes (e.g. 15 min vs 0 min) controls Lobby phase & join gate."""
    _run(_seed_students())
    client.patch(
        "/api/live-quiz/mentor/settings",
        headers=mentor_headers,
        json={"rolloutMode": "all"},
    )

    questions_15 = [
        {
            "prompt": f"Rapid Fire Question {i}: Select Option B",
            "options": [
                {"id": "A", "text": "Wrong A"},
                {"id": "B", "text": "Correct B"},
                {"id": "C", "text": "Wrong C"},
                {"id": "D", "text": "Wrong D"},
            ],
            "correctOptionId": "B",
            "explanation": f"Official explanation for Q{i}.",
            "marks": 1,
        }
        for i in range(1, 16)
    ]

    # Case A: 15 questions * 15s = 225s (3m 45s), even if caller sends default durationMinutes=30!
    now = datetime.now(IST)
    start_live = (now - timedelta(seconds=60)).isoformat(timespec="seconds")
    res_15s = client.post(
        "/api/live-quiz/mentor/quizzes",
        headers=mentor_headers,
        json={
            "title": "15x15s Rapid Fire Audit Quiz",
            "group": "Group 1",
            "subject": "Auditing",
            "windowStart": start_live,
            "durationMinutes": 30,  # Untouched Studio default -> auto-fitted to 4 min!
            "questionTimeSeconds": 15,
            "lobbyMinutes": 15,
            "status": "published",
            "questions": questions_15,
        },
    )
    assert res_15s.status_code == 200, res_15s.text
    q_15s = res_15s.json()["quiz"]
    quiz_id = q_15s["quizId"]
    assert q_15s["durationMinutes"] == 4
    assert q_15s["totalQuestionSeconds"] == 225
    assert q_15s["lobbyMinutes"] == 15
    assert q_15s["solutionUnlockAt"] == q_15s["windowStartEpoch"] + 225_000

    # Student submits at t = +60s (while others are still on Q4/Q5 -> solutions stay locked until +225s)
    sub_res = client.post(
        "/api/live-quiz/student/submit",
        json={
            "studentId": "UMP1001",
            "password": "pass-1001",
            "testId": quiz_id,
            "answers": {"Q1": "B", "Q2": "A"},
        },
    )
    assert sub_res.status_code == 200
    assert sub_res.json()["solutionUnlockAt"] == q_15s["windowStartEpoch"] + 225_000

    rev_mid = client.post(
        "/api/live-quiz/student/review",
        json={"studentId": "UMP1001", "password": "pass-1001", "testId": quiz_id},
    ).json()
    assert rev_mid["unlocked"] is False
    assert rev_mid["questions"][0]["correctOptionId"] is None

    # Advance clock to t = +226s (1 second after Q15's 15s timer ends; windowEnd still open at +285s!)
    async def _shift_to_just_after_q15():
        db = get_db()
        shifted_start = int((datetime.now(IST) - timedelta(seconds=226)).timestamp() * 1000)
        shifted_end = shifted_start + 285_000  # windowEnd still in the future, NOT 30 min away!
        await db[LIVE_QUIZZES].update_one(
            {"quizId": quiz_id},
            {
                "$set": {
                    "windowStartEpoch": shifted_start,
                    "windowEndEpoch": shifted_end,
                    "updatedAt": datetime.now(timezone.utc).isoformat(),
                }
            },
        )

    _run(_shift_to_just_after_q15())
    from routers.live_quiz import invalidate_live_quiz_caches

    invalidate_live_quiz_caches(quiz_id)

    rev_after_225s = client.post(
        "/api/live-quiz/student/review",
        json={"studentId": "UMP1001", "password": "pass-1001", "testId": quiz_id},
    ).json()
    assert rev_after_225s["unlocked"] is True
    assert rev_after_225s["questions"][0]["correctOptionId"] == "B"
    assert rev_after_225s["questions"][1]["correctOptionId"] == "B"
    assert "Official explanation for Q1." in rev_after_225s["questions"][0]["explanation"]

    # Case B: Configurable Lobby (lobbyMinutes = 15) + answerReleaseMode = "instant_on_submit"
    future_12m = (datetime.now(IST) + timedelta(minutes=12)).isoformat(timespec="seconds")
    res_lobby15 = client.post(
        "/api/live-quiz/mentor/quizzes",
        headers=mentor_headers,
        json={
            "title": "15-Min Lobby Quiz",
            "group": "Group 1",
            "windowStart": future_12m,
            "questionTimeSeconds": 20,
            "lobbyMinutes": 15,
            "answerReleaseMode": "instant_on_submit",
            "status": "published",
            "questions": questions_15[:3],
        },
    )
    assert res_lobby15.status_code == 200
    lobby_qid = res_lobby15.json()["quiz"]["quizId"]

    # 12 mins before start is INSIDE the 15-min lobby (would have failed under hardcoded 5-min lobby!)
    lst_lobby = client.post(
        "/api/live-quiz/student/list",
        json={"studentId": "UMP1001", "password": "pass-1001"},
    ).json()
    lobby_item = next(q for q in lst_lobby["quizzes"] if q["quizId"] == lobby_qid)
    assert lobby_item["phase"] == "lobby"
    assert lobby_item["lobbyMinutes"] == 15

    join_ok = client.post(
        "/api/live-quiz/student/join",
        json={"studentId": "UMP1001", "password": "pass-1001", "testId": lobby_qid},
    )
    assert join_ok.status_code == 200
    assert join_ok.json()["lobbyMinutes"] == 15

    # Patch lobbyMinutes -> 5: now 12 mins before start is upcoming and join returns clear 409 message
    patch_lobby5 = client.patch(
        f"/api/live-quiz/mentor/quizzes/{lobby_qid}",
        headers=mentor_headers,
        json={"lobbyMinutes": 5},
    )
    assert patch_lobby5.status_code == 200
    assert patch_lobby5.json()["quiz"]["phase"] == "upcoming"

    join_early = client.post(
        "/api/live-quiz/student/join",
        json={"studentId": "UMP1002", "password": "pass-1002", "testId": lobby_qid},
    )
    assert join_early.status_code == 409
    assert "5 minutes" in join_early.json()["detail"]

    # Move start to now - 10s and verify instant_on_submit unlocks solutions immediately
    now_live = (datetime.now(IST) - timedelta(seconds=10)).isoformat(timespec="seconds")
    client.patch(
        f"/api/live-quiz/mentor/quizzes/{lobby_qid}",
        headers=mentor_headers,
        json={"windowStart": now_live},
    )
    sub_inst = client.post(
        "/api/live-quiz/student/submit",
        json={
            "studentId": "UMP1001",
            "password": "pass-1001",
            "testId": lobby_qid,
            "answers": {"Q1": "B"},
        },
    )
    assert sub_inst.status_code == 200
    rev_inst = client.post(
        "/api/live-quiz/student/review",
        json={"studentId": "UMP1001", "password": "pass-1001", "testId": lobby_qid},
    ).json()
    assert rev_inst["unlocked"] is True
    assert rev_inst["questions"][0]["correctOptionId"] == "B"



