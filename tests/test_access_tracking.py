import os
import unittest
from datetime import datetime, timedelta

# Configure an isolated environment BEFORE importing app modules (config.py
# validates env at import time). Mirrors tests/test_bearer_auth.py.
os.environ.setdefault("DEV_MODE", "true")
os.environ.setdefault("JWT_SECRET_KEY", "test-secret-key-at-least-32-characters-long-xx")

from app.services.access_tracking import (
    DIRECTION_ENTRY,
    DIRECTION_EXIT,
    FLAG_ESCORT_SUSPECTED,
    FLAG_STATE_CONFLICT,
    DirectionDecision,
    PreviousScan,
    decide_direction,
)

NOW = datetime(2026, 10, 22, 8, 0, 0)  # naive UTC
WINDOW_SECONDS = 15


def _scan(direction, seconds_ago):
    return PreviousScan(direction=direction, timestamp=NOW - timedelta(seconds=seconds_ago))


class DecideDirectionTests(unittest.TestCase):
    def test_first_ever_scan_inferred_entry(self):
        decision = decide_direction(None, None, 0, WINDOW_SECONDS, now=NOW)
        self.assertEqual(decision.direction, DIRECTION_ENTRY)
        self.assertEqual(decision.flags, ())
        self.assertIsNone(decision.flags_csv)

    def test_alternates_entry_to_exit(self):
        decision = decide_direction(_scan(DIRECTION_ENTRY, 3600), None, 2, WINDOW_SECONDS, now=NOW)
        self.assertEqual(decision.direction, DIRECTION_EXIT)
        self.assertEqual(decision.flags, ())

    def test_alternates_exit_to_entry(self):
        decision = decide_direction(_scan(DIRECTION_EXIT, 3600), None, 1, WINDOW_SECONDS, now=NOW)
        self.assertEqual(decision.direction, DIRECTION_ENTRY)
        self.assertEqual(decision.flags, ())

    def test_same_user_rescan_within_window_is_state_conflict(self):
        decision = decide_direction(_scan(DIRECTION_ENTRY, 5), None, 1, WINDOW_SECONDS, now=NOW)
        self.assertEqual(decision.direction, DIRECTION_EXIT)
        self.assertEqual(decision.flags, (FLAG_STATE_CONFLICT,))
        self.assertEqual(decision.flags_csv, FLAG_STATE_CONFLICT)

    def test_exit_with_zero_occupancy_is_state_conflict(self):
        # 系統認為室內沒人，卻出現離開 → 之前有人沒刷卡進去（被代開放行）
        decision = decide_direction(_scan(DIRECTION_ENTRY, 3600), None, 0, WINDOW_SECONDS, now=NOW)
        self.assertEqual(decision.direction, DIRECTION_EXIT)
        self.assertEqual(decision.flags, (FLAG_STATE_CONFLICT,))

    def test_other_user_within_window_is_escort_suspected(self):
        decision = decide_direction(
            _scan(DIRECTION_EXIT, 3600),
            _scan(DIRECTION_ENTRY, 4),
            1,
            WINDOW_SECONDS,
            now=NOW,
        )
        self.assertEqual(decision.direction, DIRECTION_ENTRY)
        self.assertEqual(decision.flags, (FLAG_ESCORT_SUSPECTED,))

    def test_both_flags_when_own_and_other_within_window(self):
        decision = decide_direction(
            _scan(DIRECTION_ENTRY, 3),
            _scan(DIRECTION_ENTRY, 6),
            1,
            WINDOW_SECONDS,
            now=NOW,
        )
        self.assertEqual(decision.direction, DIRECTION_EXIT)
        self.assertEqual(decision.flags, (FLAG_STATE_CONFLICT, FLAG_ESCORT_SUSPECTED))
        self.assertEqual(decision.flags_csv, f"{FLAG_STATE_CONFLICT},{FLAG_ESCORT_SUSPECTED}")

    def test_window_boundary_is_inclusive(self):
        decision = decide_direction(
            None,
            _scan(DIRECTION_ENTRY, WINDOW_SECONDS),
            0,
            WINDOW_SECONDS,
            now=NOW,
        )
        self.assertEqual(decision.flags, (FLAG_ESCORT_SUSPECTED,))

    def test_outside_window_has_no_flags(self):
        decision = decide_direction(
            _scan(DIRECTION_ENTRY, WINDOW_SECONDS + 1),
            _scan(DIRECTION_ENTRY, WINDOW_SECONDS + 1),
            2,
            WINDOW_SECONDS,
            now=NOW,
        )
        self.assertEqual(decision.direction, DIRECTION_EXIT)
        self.assertEqual(decision.flags, ())


class DirectionDecisionTests(unittest.TestCase):
    def test_flags_csv_roundtrip(self):
        decision = DirectionDecision(direction=DIRECTION_ENTRY, flags=(FLAG_ESCORT_SUSPECTED,))
        self.assertEqual(decision.flags_csv, FLAG_ESCORT_SUSPECTED)


if __name__ == "__main__":
    unittest.main()
