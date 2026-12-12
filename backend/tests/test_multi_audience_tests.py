from routers.mentor_tests import apply_patch, build_document
from routers.student_tests import matches_target
from push import matches_audience


def test_created_multi_audience_is_persisted_and_matches_student_and_push():
    doc = build_document({
        "chapters": ["Chapter 1"],
        "batches": ["Before Result Batch 1", "After Result Batch 1"],
        "groups": ["Group 1", "Group 2"],
    }, test_id="MT-test", now_ms=1)

    assert doc["batches"] == ["Before Result Batch 1", "After Result Batch 1"]
    assert doc["groups"] == ["Group 1", "Group 2"]
    assert doc["batch"] == "All Batches"
    assert doc["group"] == "All Groups"
    for batch in doc["batches"]:
        for group in doc["groups"]:
            student = {"batch": batch, "group": group}
            assert matches_target(doc, student)
            assert matches_audience(doc, student)
    assert not matches_target(doc, {"batch": "Unselected Batch", "group": "Group 1"})
    assert not matches_audience(doc, {"batch": "Before Result Batch 1", "group": "Unselected Group"})
    assert not matches_target(doc, {"batch": "Before Result Batch 1", "group": "Both"})
    assert not matches_audience(doc, {"batch": "Before Result Batch 1", "group": "Both"})


def test_group_one_audience_excludes_group_two_and_both_sentinel():
    doc = build_document({
        "chapters": ["Chapter 1"],
        "batch": "Before Result Batch 1",
        "group": "Group 1",
    }, test_id="MT-group-one", now_ms=1)

    assert doc["groups"] == ["Group 1"]
    assert doc["group"] == "Group 1"
    for matcher in (matches_target, matches_audience):
        assert matcher(doc, {"batch": "Before Result Batch 1", "group": "Group 1"})
        assert not matcher(doc, {"batch": "Before Result Batch 1", "group": "Group 2"})
        assert not matcher(doc, {"batch": "Before Result Batch 1", "group": "Both"})


def test_both_alias_does_not_widen_an_explicit_two_group_audience():
    doc = build_document({
        "chapters": ["Chapter 1"],
        "groups": ["Group 1", "Group 2", "Both"],
    }, test_id="MT-two-groups", now_ms=1)
    assert doc["groups"] == ["Group 1", "Group 2"]
    assert doc["group"] == "All Groups"
    for matcher in (matches_target, matches_audience):
        assert matcher(doc, {"group": "Group 1"})
        assert matcher(doc, {"group": "Group 2"})
        assert not matcher(doc, {"group": "Both"})


def test_editing_multi_audience_replaces_both_arrays_and_legacy_fields():
    original = build_document({
        "chapters": ["Chapter 1"],
        "batches": ["Before Result Batch 1", "After Result Batch 1"],
        "groups": ["Group 1", "Group 2"],
    }, test_id="MT-test", now_ms=1)
    edited = apply_patch(original, {
        "batches": ["After Result Batch 1"],
        "groups": ["Group 2"],
    }, now_ms=2)

    assert edited["batches"] == ["After Result Batch 1"]
    assert edited["groups"] == ["Group 2"]
    assert edited["batch"] == "After Result Batch 1"
    assert edited["group"] == "Group 2"
    assert matches_target(edited, {"batch": "After Result Batch 1", "group": "Group 2"})
    assert not matches_target(edited, {"batch": "Before Result Batch 1", "group": "Group 2"})


def test_create_and_edit_endpoints_persist_multi_audience(client, mentor_headers):
    created = client.post("/api/mentor/tests", headers=mentor_headers, json={
        "title": "Multi audience regression",
        "kind": "paper-test",
        "chapters": ["Chapter 1"],
        "batches": ["Before Result Batch 1", "After Result Batch 1"],
        "groups": ["Group 1", "Group 2"],
    })
    assert created.status_code == 201, created.text
    test_id = created.json()["test"]["testId"]
    assert created.json()["test"]["batches"] == ["Before Result Batch 1", "After Result Batch 1"]
    assert created.json()["test"]["groups"] == ["Group 1", "Group 2"]
    listed = client.get("/api/mentor/tests?batch=Before%20Result%20Batch%201", headers=mentor_headers)
    assert test_id in {item["testId"] for item in listed.json()["items"]}

    updated = client.patch(f"/api/mentor/tests/{test_id}", headers=mentor_headers, json={
        "batches": ["After Result Batch 1"],
        "groups": ["Group 2"],
    })
    assert updated.status_code == 200, updated.text
    assert updated.json()["test"]["batches"] == ["After Result Batch 1"]
    assert updated.json()["test"]["groups"] == ["Group 2"]


def test_editing_legacy_exclusive_test_to_multiple_groups_clears_stale_flag(client, mentor_headers):
    created = client.post("/api/mentor/tests", headers=mentor_headers, json={
        "title": "Legacy exclusive test",
        "kind": "paper-test",
        "chapters": ["Chapter 1"],
        "batch": "Before Result Batch 1",
        "group": "Group 1",
        "exclusiveGroup": True,
    })
    assert created.status_code == 201, created.text
    test_id = created.json()["test"]["testId"]
    assert created.json()["test"]["exclusiveGroup"] is True

    updated = client.patch(f"/api/mentor/tests/{test_id}", headers=mentor_headers, json={
        "batches": ["Before Result Batch 1"],
        "groups": ["Group 1", "Group 2"],
        "exclusiveGroup": True,
    })
    assert updated.status_code == 200, updated.text
    test = updated.json()["test"]
    assert test["groups"] == ["Group 1", "Group 2"]
    assert test["exclusiveGroup"] is False
    assert matches_target(test, {"batch": "Before Result Batch 1", "group": "Group 1"})
    assert matches_target(test, {"batch": "Before Result Batch 1", "group": "Group 2"})
