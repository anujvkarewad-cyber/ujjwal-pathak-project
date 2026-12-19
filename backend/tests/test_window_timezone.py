"""Mentor datetime-local test windows are entered in India Standard Time."""
from datetime import datetime, timezone

from routers.student_tests import window_state
from routers.access_events import as_utc


def _ms(value: str) -> int:
    return int(datetime.fromisoformat(value).replace(tzinfo=timezone.utc).timestamp() * 1000)


def test_naive_mentor_window_is_interpreted_as_india_local_time():
    test = {"window_start": "2026-12-18T19:30", "window_end": "2026-12-18T20:30"}
    assert window_state(test, _ms("2026-12-18T13:20")) == "upcoming"  # 18:50 IST
    assert window_state(test, _ms("2026-12-18T14:08")) == "open"      # 19:38 IST
    assert window_state(test, _ms("2026-12-18T15:05")) == "closed"    # 20:35 IST


def test_explicit_iso_offset_is_honored_and_legacy_naive_shift_stays_local():
    aware = {"window_start": "2026-12-18T14:00:00+00:00", "window_end": "2026-12-18T15:00:00+00:00"}
    assert window_state(aware, _ms("2026-12-18T14:08")) == "open"
    assert as_utc("2026-12-18T19:30") == datetime(2026, 12, 18, 14, 0, tzinfo=timezone.utc)
