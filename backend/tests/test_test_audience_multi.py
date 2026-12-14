"""A test published to "Group 1 + Both" across every batch owes all of them.

The live symptom this file protects, reported 14-Dec-2026 with screenshots: GST Test 1
was created from the dashboard with **Group 1** and **Both** ticked and every batch
selected, which the authoring form stores as::

    {"batch": "All Batches", "group": "All Groups",
     "batches": ["All Batches"], "groups": ["Group 1", "Both"]}

The submissions roster read only ``meta["group"]`` - the legacy scalar - and mapped
"All Groups" to the **Both** bucket. So a test that went to ~300 students reported 77
"submitted / audience", the ``Both`` count, and the other ~220 students were invisible.
The student app (``matches_target``) and the push fan-out already read the arrays
correctly, so nothing was actually wrong with delivery - only with what the mentor saw.

These tests pin the reader down: arrays win over the scalar, ``Both`` stays its own
bucket, several batches are several batches, and the batch x group breakdown reports
each cohort separately.
"""
import asyncio

import pytest

from db import get_db, reset_db
from routers import student_auth, test_history

SHEET_HEADER = ["Student ID", "Student Name", "Email", "CA Level", "Group", "Attempt", "Batch",
                "Passwords", "Password Changed"]

BATCH_A = "After Result Batch 1"
BATCH_B = "After Result Batch 2"
BATCH_C = "Before Result Batch 1"


def _rows(mapping):
    return [SHEET_HEADER] + [[sid, name, f"{sid.lower()}@x.com", "Inter", grp, "Jan 2027", batch, "", ""]
                             for sid, (name, grp, batch) in mapping.items()]


# Six students per bucket across three batches: the shape the live GST tests went out to.
PEOPLE = {
    "UMP1001": ("G1 A1", "Group 1", BATCH_A),
    "UMP1002": ("G2 A1", "Group 2", BATCH_A),
    "UMP1003": ("Both A1", "Both", BATCH_A),
    "UMP1004": ("G1 B1", "Group 1", BATCH_B),
    "UMP1005": ("G2 B1", "Group 2", BATCH_B),
    "UMP1006": ("Both B1", "Both", BATCH_B),
    "UMP1007": ("G1 C1", "Group 1", BATCH_C),
    "UMP1008": ("G2 C1", "Group 2", BATCH_C),
    "UMP1009": ("Both C1", "Both", BATCH_C),
}


@pytest.fixture()
def db(monkeypatch):
    asyncio.run(reset_db())
    handle = get_db()
    state = {"rows": _rows(PEOPLE)}

    async def fake_rows():
        return state["rows"]

    monkeypatch.setattr(student_auth, "_sheet_students_rows", fake_rows)
    test_history._scope_cache.update(at=None, rows={}, ok=False)
    handle.seed = lambda **kw: asyncio.run(_seed(**kw))
    return handle


async def _seed(accounts=(), tests=(), entries=()):
    db = get_db()
    if accounts:
        await db["student_accounts"].insert_many(list(accounts))
    if tests:
        await db["mentor_tests"].insert_many(list(tests))
    if entries:
        await db["analytics_test_history"].insert_many(list(entries))


def _accounts():
    return [{"studentId": sid, "studentName": name, "batch": batch, "group": "",
             "removedAt": None, "accessEnabled": True}
            for sid, (name, _grp, batch) in PEOPLE.items()]


def _gst_test(tid="MT-GST1", groups=("Group 1", "Both"), batches=("All Batches",)):
    """Exactly what the dashboard authoring form writes for the live GST tests."""
    return {
        "_id": tid, "testId": tid, "title": "GST test 1", "kind": "paper-test", "subject": "GST",
        "chapters": ["Module 1 · Ch 2 — Supply under GST"], "published": True,
        "test_date": "2026-12-12", "batch": "All Batches", "batches": list(batches),
        "group": "All Groups" if len(groups) > 1 else groups[0], "groups": list(groups),
        "exclusiveGroup": False, "total_marks": 9,
    }


def _entry(sid, tid="MT-GST1", name="", pct=80):
    return {"studentId": sid, "studentName": name or sid, "testId": tid, "title": "GST test 1",
            "kind": "paper-test", "subject": "GST", "score": pct, "total": 100, "scorePct": pct,
            "selfMarks": True, "at": "2026-12-14T05:00:00Z"}


def _one(tid="MT-GST1"):
    groups = asyncio.run(test_history.build_test_groups(get_db()))
    return next(g for g in groups if g["testId"] == tid)


# --------------------------------------------------------------------------- #
# the reported bug
# --------------------------------------------------------------------------- #
def test_group1_plus_both_covers_every_matching_student_in_every_batch(db):
    """"Group 1 + Both" over all batches = 6 students, not the 3 'Both' ones."""
    db.seed(accounts=_accounts(), tests=[_gst_test()])
    g = _one()
    assert g["audienceSize"] == 6, "Group 1 + Both across 3 batches: 2 buckets x 3 batches"
    assert g["totalStudents"] == 0
    missing = {row["studentId"] for row in g["notSubmitted"]}
    # Group 1 and Both students owe it ...
    assert missing == {"UMP1001", "UMP1003", "UMP1004", "UMP1006", "UMP1007", "UMP1009"}
    # ... and a Group 2 student was never in this test.
    assert not missing & {"UMP1002", "UMP1005", "UMP1008"}


def test_both_alone_is_still_only_the_both_bucket(db):
    """"Both" is a bucket of its own - it never expands into Group 1 + Group 2."""
    db.seed(accounts=_accounts(), tests=[_gst_test(groups=("Both",))])
    g = _one()
    assert {row["studentId"] for row in g["notSubmitted"]} == {"UMP1003", "UMP1006", "UMP1009"}
    assert g["audienceBuckets"] == ["Both"] and g["audienceLabel"] == "Both"


def test_all_groups_reaches_every_student_in_the_selected_batches(db):
    db.seed(accounts=_accounts(), tests=[_gst_test(groups=("All Groups",))])
    g = _one()
    assert g["audienceSize"] == 9
    assert {row["studentId"] for row in g["notSubmitted"]} == set(PEOPLE)
    assert g["unknownScope"] == []


def test_multiple_batches_are_actually_multiple(db):
    """Ticking Batch 1 + Batch 2 must not fall back to 'All Batches'."""
    db.seed(accounts=_accounts(), tests=[_gst_test(groups=("Group 1",), batches=(BATCH_A, BATCH_B))])
    g = _one()
    assert {row["studentId"] for row in g["notSubmitted"]} == {"UMP1001", "UMP1004"}
    assert g["audienceBatches"] == [BATCH_A, BATCH_B]
    assert g["audienceBatchLabel"] == f"{BATCH_A}, {BATCH_B}"


def test_audience_batches_empty_means_the_whole_program(db):
    db.seed(accounts=_accounts(), tests=[_gst_test(groups=("Group 2",), batches=())])
    g = _one()
    assert g["audienceBatches"] == []
    assert {row["studentId"] for row in g["notSubmitted"]} == {"UMP1002", "UMP1005", "UMP1008"}


# --------------------------------------------------------------------------- #
# batch x group breakdown
# --------------------------------------------------------------------------- #
def test_breakdown_splits_every_test_by_batch_and_group(db):
    db.seed(
        accounts=_accounts(),
        tests=[_gst_test()],
        entries=[_entry("UMP1001", name="G1 A1", pct=9), _entry("UMP1006", name="Both B1", pct=6)],
    )
    g = _one()
    cells = {(item["batch"], item["bucket"]): item for item in g["breakdown"]}
    assert set(cells) == {
        (BATCH_A, "Group 1"), (BATCH_A, "Both"),
        (BATCH_B, "Group 1"), (BATCH_B, "Both"),
        (BATCH_C, "Group 1"), (BATCH_C, "Both"),
    }
    # No Group 2 row: the test never went to Group 2.
    assert all(bucket != "Group 2" for _batch, bucket in cells)
    assert cells[(BATCH_A, "Group 1")]["submittedCount"] == 1
    assert cells[(BATCH_A, "Group 1")]["pendingCount"] == 0
    assert cells[(BATCH_A, "Both")]["pendingCount"] == 1
    assert cells[(BATCH_B, "Both")]["submittedCount"] == 1
    for cell in cells.values():
        assert cell["audienceSize"] == cell["submittedCount"] + cell["pendingCount"]
    assert g["batchLabels"] == sorted([BATCH_A, BATCH_B, BATCH_C])


def test_breakdown_rows_add_up_to_the_roster(db):
    db.seed(accounts=_accounts(), tests=[_gst_test()], entries=[_entry("UMP1003")])
    g = _one()
    assert sum(c["submittedCount"] for c in g["breakdown"]) == g["totalStudents"] == 1
    assert sum(c["pendingCount"] for c in g["breakdown"]) == len(g["notSubmitted"]) == 5
    assert sum(c["audienceSize"] for c in g["breakdown"]) == g["audienceSize"] == 6


def test_breakdown_marks_the_group_a_student_is_actually_in(db):
    """Each cell carries its own students, so a mentor can read one batch at a time."""
    db.seed(accounts=_accounts(), tests=[_gst_test()])
    g = _one()
    cell = next(c for c in g["breakdown"] if c["batch"] == BATCH_C and c["bucket"] == "Both")
    assert [row["studentId"] for row in cell["notSubmitted"]] == ["UMP1009"]


# --------------------------------------------------------------------------- #
# the audience chip must repeat what the mentor picked
# --------------------------------------------------------------------------- #
def test_audience_label_is_the_mentors_own_wording(db):
    db.seed(accounts=_accounts(), tests=[_gst_test(groups=("Group 1", "Both"))])
    g = _one()
    assert g["audienceLabel"] == "Group 1, Both"
    assert g["audienceBuckets"] == ["Group 1", "Both"]
    assert g["audienceBatchLabel"] == "All Batches"


def test_legacy_single_value_documents_still_work(db):
    """Tests created before the multi-select form only have batch/group strings."""
    legacy = {"_id": "MT-LEGACY", "testId": "MT-LEGACY", "title": "Old law test",
              "kind": "paper-test", "subject": "Law", "test_date": "2026-11-06",
              "batch": BATCH_A, "group": "Group 1", "published": True}
    db.seed(accounts=_accounts(), tests=[legacy])
    g = _one("MT-LEGACY")
    assert g["audienceBatches"] == [BATCH_A]
    assert {row["studentId"] for row in g["notSubmitted"]} == {"UMP1001"}


def test_unreadable_group_value_is_flagged_not_widened(db):
    odd = _gst_test(groups=("Sr. Team",))
    db.seed(accounts=_accounts(), tests=[odd])
    g = _one()
    assert g["audienceGroupUnreadable"] is True
    assert g["audienceUnreadable"] == ["Sr. Team"]
    assert g["audienceSize"] == 9  # cannot place it: the batch is listed, flagged in the UI


# --------------------------------------------------------------------------- #
# contact numbers on the roster (owner, 14-Dec-2026)
# --------------------------------------------------------------------------- #
def test_roster_rows_carry_the_contact_number(db, monkeypatch):
    """Every name in a submissions list carries the number to call.

    The mentor reads these rows to chase submissions. The number lives in the account's
    phone/whatsapp cell, else in the contact information form (Student ID -> latest valid
    WhatsApp number). Falling back by Student ID only - never by name - is the existing
    rule in student_auth.lookup_contact_phones.
    """
    db.seed(
        accounts=[
            {"studentId": "UMP1001", "studentName": "G1 A1", "batch": BATCH_A, "group": "Group 1",
             "removedAt": None, "accessEnabled": True, "phone": "9876543210"},
            {"studentId": "UMP1003", "studentName": "Both A1", "batch": BATCH_A, "group": "Both",
             "removedAt": None, "accessEnabled": True, "whatsapp": "9812345678"},
        ] + [a for a in _accounts() if a["studentId"] not in ("UMP1001", "UMP1003")],
        tests=[_gst_test()],
        entries=[_entry("UMP1001", name="G1 A1", pct=9)],
    )

    async def fake_lookup(ids):
        return {"UMP1004": "9765432100"}  # only the contact form knows this one

    monkeypatch.setattr(student_auth, "lookup_contact_phones", fake_lookup)
    g = _one()

    by_id = {r["studentId"]: r["phone"] for r in g["submitted"] + g["notSubmitted"]}
    assert by_id["UMP1001"] == "9876543210"   # account phone wins
    assert by_id["UMP1003"] == "9812345678"   # whatsapp cell counts as a phone
    assert by_id["UMP1004"] == "9765432100"   # contact information form fallback
    assert by_id["UMP1006"] == ""             # nothing anywhere: blank, never guessed
    assert "UMP1002" not in by_id             # Group 2 was never in this test


def test_breakdown_cells_carry_the_same_numbers(db, monkeypatch):
    db.seed(accounts=_accounts(), tests=[_gst_test()])

    async def fake_lookup(ids):
        return {"UMP1009": "9000011111"}

    monkeypatch.setattr(student_auth, "lookup_contact_phones", fake_lookup)
    g = _one()
    cell = next(c for c in g["breakdown"] if c["batch"] == BATCH_C and c["bucket"] == "Both")
    assert cell["notSubmitted"][0]["phone"] == "9000011111"


def test_a_slow_contact_sheet_never_blanks_the_roster(db, monkeypatch):
    """A Google hiccup must degrade to 'no number', not to an empty submissions page."""
    db.seed(accounts=_accounts(), tests=[_gst_test()])

    async def boom(ids):
        raise RuntimeError("Sheets is down")

    monkeypatch.setattr(student_auth, "lookup_contact_phones", boom)
    g = _one()
    assert g["audienceSize"] == 6
    assert all(r["phone"] == "" for r in g["notSubmitted"])
