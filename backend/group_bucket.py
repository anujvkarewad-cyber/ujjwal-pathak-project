"""The three group buckets, from the Students sheet's own words.

Shared by the submissions roster (routers/test_history.py) and the group leaderboards, so
a student can never be in one board for one purpose and another board for another.

The rule the owner set on 17-Oct-2026: the sheet's Group cell is one of three mutually
exclusive buckets - Group 1, Group 2, Both. `Both` is its own bucket, never the union, and
a student is never shown as "Group 1 + Group 2". Anything the sheet cannot place is "" -
which means "not established", never "everyone".

The authoring form, however, lets the owner tick several values at once ("Group 1" +
"Both", every batch, ...). Those selections are stored as the arrays ``batches`` and
``groups`` next to the legacy scalar ``batch`` / ``group``. ``resolve_test_audience`` below is the ONE reader of those two shapes, so the
published-audience chip and the missing-submission roster - and any future caller - agree
on who a test was aimed at.
"""

from __future__ import annotations

GROUP_BUCKETS = ("Group 1", "Group 2", "Both")

# The form's own sentinels. They mean "every value", never a literal bucket name.
ALL_BATCH_TOKENS = {"all", "all batches", "allbatches", "everyone", "both"}
ALL_GROUP_TOKENS = {"all", "all groups", "allgroups", "everyone"}


def bucket_of(raw) -> str:
    """Which bucket a sheet value (or a test's audience) belongs to. "" = not establishable.

    Deliberately narrow: anything that is not clearly one of the three values returns "" so
    it matches nothing rather than matching everything, and the UI can say "group not set in
    the sheet" instead of inventing an audience.
    """
    text = str(raw or "").strip().casefold().replace("/", " ").replace("+", " ")
    flat = text.replace(" ", "")
    if not flat:
        return ""
    if "both" in flat or "combined" in flat or flat in ("all", "allgroups", "group1group2"):
        return "Both"
    has1 = "group1" in flat or flat in ("1", "one", "g1", "brb1")
    has2 = "group2" in flat or flat in ("2", "two", "g2", "brb2")
    if has1 and has2:
        return "Both"
    if has1:
        return "Group 1"
    if has2:
        return "Group 2"
    return ""


def group_text_of(raw) -> str:
    """How a student's group is DISPLAYED: the sheet's own words, never an expansion."""
    return str(raw or "").strip()


def bucket_label(bucket: str) -> str:
    """The label a board is titled with."""
    return {"Both": "Both Groups"}.get(bucket, bucket or "no group set")


# --------------------------------------------------------------------------- #
# audience: one reader for the legacy scalar + the multi-select arrays
# --------------------------------------------------------------------------- #
def _as_list(values, legacy) -> list[str]:
    """`groups`/`batches` when it is a list, otherwise the legacy single string."""
    if isinstance(values, list):
        return [str(value).strip() for value in values if str(value or "").strip()]
    text = str(legacy or "").strip()
    return [text] if text else []


def resolve_test_audience(doc: dict) -> dict:
    """The audience a mentor_test / roster row points at, read once and read the same way.

    Returns::

        {
          "batches":   ["After Result Batch 1", ...],   # [] = every batch
          "allBatches": bool,
          "buckets":   ["Group 1", "Both"],              # [] = every group
          "allGroups": bool,
          "groupText": "Group 1, Both",                  # exactly what the chip should say
          "unreadable": [...],                           # values the app cannot map to a bucket
        }

    ``Both`` is a bucket of its own here, exactly as in the Students sheet: ticking
    "Group 1" and "Both" means the Group 1 students *and* the Both students owe the test -
    never the Group 2 students, and never the whole batch.
    """
    batches = _as_list(doc.get("batches"), doc.get("batch") or doc.get("audience"))
    groups = _as_list(doc.get("groups"), doc.get("group"))

    all_batches = not batches or any(value.casefold() in ALL_BATCH_TOKENS for value in batches)
    all_groups = not groups or any(value.casefold() in ALL_GROUP_TOKENS for value in groups)

    buckets: list[str] = []
    unreadable: list[str] = []
    for value in groups:
        if value.casefold() in ALL_GROUP_TOKENS:
            continue
        bucket = bucket_of(value)
        if not bucket:
            unreadable.append(value)
        elif bucket not in buckets:
            buckets.append(bucket)

    if all_groups:
        # "All Groups" is the form's word for every bucket; the order is the sheet's.
        ordered = list(GROUP_BUCKETS)
        label = "All Groups"
    else:
        ordered = [bucket for bucket in GROUP_BUCKETS if bucket in buckets]
        # Spell it the way the mentor picked it ("Both" stays "Both"), not as an expansion.
        label = ", ".join(ordered) if ordered else ""

    return {
        "batches": [] if all_batches else list(dict.fromkeys(batches)),
        "allBatches": all_batches,
        "buckets": ordered,
        "allGroups": all_groups,
        "groupText": label,
        "unreadable": unreadable,
    }


def batch_matches(want: list[str] | str | None, have: str) -> bool:
    """Does a student's batch belong to the wanted list? A missing/all value = everyone."""
    if isinstance(want, list):
        wanted = {str(value or "").strip().casefold() for value in want if str(value or "").strip()}
        if not wanted or wanted & ALL_BATCH_TOKENS:
            return True
    else:
        wanted = {str(want or "").strip().casefold()} if str(want or "").strip() else set()
        if not wanted or wanted & ALL_BATCH_TOKENS:
            return True
    return str(have or "").strip().casefold() in wanted


def bucket_matches(buckets: list[str] | str, have_bucket: str) -> bool:
    """Is this student's bucket one the test was published to?

    ``buckets`` empty means every group. A student the sheet gives no bucket to never
    matches a group-targeted test - they are reported as "group not set", not accused.
    """
    if isinstance(buckets, str):
        buckets = [buckets] if buckets.strip() else []
    if not buckets:
        return True
    target = str(have_bucket or "").strip()
    return bool(target) and target in buckets
