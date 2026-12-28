"""Calendar and release-hygiene tests for v7.1.2.

Two things this release fixes:

* the 2026 list was missing NSE's 12 January 2026 addendum date (15-Jan-2026);
* from 1 January 2027 the desk would have refused to trade with no way to run at all.
  NSE had not published the 2027 list when this was written, so 2027 is covered by an
  explicit, opt-in provisional floor of fixed-date holidays only — never by guessed
  festival dates.
"""
from __future__ import annotations

import os
import unittest
from datetime import date

os.environ.setdefault("PAPER_ONLY", "true")
os.environ.setdefault("PAPER_WEBHOOK_SECRET", "ci_test_webhook_secret_key_987654")


class Published2026CalendarTests(unittest.TestCase):
    """The 2026 set must match NSE's published list exactly."""

    NSE_PUBLISHED_2026 = {
        date(2026, 1, 15),   # Municipal Corporation Election, Maharashtra (addendum)
        date(2026, 1, 26),
        date(2026, 3, 3),
        date(2026, 3, 26),
        date(2026, 3, 31),
        date(2026, 4, 3),
        date(2026, 4, 14),
        date(2026, 5, 1),
        date(2026, 5, 28),
        date(2026, 6, 26),
        date(2026, 9, 14),
        date(2026, 10, 2),
        date(2026, 10, 20),
        date(2026, 11, 10),
        date(2026, 11, 24),
        date(2026, 12, 25),
    }

    def test_set_matches_the_published_circular(self) -> None:
        from nse_desk.guards import NSE_HOLIDAYS_2026

        self.assertEqual(NSE_HOLIDAYS_2026, self.NSE_PUBLISHED_2026)

    def test_addendum_date_is_a_holiday(self) -> None:
        from nse_desk.guards import is_trading_holiday

        self.assertTrue(is_trading_holiday(date(2026, 1, 15)))
        self.assertFalse(is_trading_holiday(date(2026, 1, 16)))

    def test_2026_is_covered(self) -> None:
        from nse_desk.guards import calendar_covers, calendar_status

        self.assertTrue(calendar_covers(date(2026, 12, 22)))
        self.assertIn("OK", calendar_status(date(2026, 12, 22)))


class Provisional2027Tests(unittest.TestCase):
    """2027 has no published list, so the desk fails closed unless the operator opts in."""

    def setUp(self) -> None:
        self._saved = os.environ.get("ALLOW_PROVISIONAL_CALENDAR")

    def tearDown(self) -> None:
        if self._saved is None:
            os.environ.pop("ALLOW_PROVISIONAL_CALENDAR", None)
        else:
            os.environ["ALLOW_PROVISIONAL_CALENDAR"] = self._saved

    def test_2027_is_blocked_by_default(self) -> None:
        os.environ.pop("ALLOW_PROVISIONAL_CALENDAR", None)
        from nse_desk.guards import calendar_covers, is_trading_holiday

        self.assertFalse(calendar_covers(date(2027, 1, 27)))
        # Every day of 2027 is closed until the list is added.
        self.assertTrue(is_trading_holiday(date(2027, 1, 27)))

    def test_status_explains_how_to_unblock(self) -> None:
        os.environ.pop("ALLOW_PROVISIONAL_CALENDAR", None)
        from nse_desk.guards import calendar_status

        status = calendar_status(date(2027, 1, 27))
        self.assertIn("PROVISIONAL_CALENDAR_BLOCKED", status)
        self.assertIn("ALLOW_PROVISIONAL_CALENDAR", status)

    def test_opt_in_trades_the_fixed_date_floor(self) -> None:
        os.environ["ALLOW_PROVISIONAL_CALENDAR"] = "true"
        from nse_desk.guards import is_trading_holiday

        # Fixed-date holidays that fall on a weekday in 2027.
        self.assertTrue(is_trading_holiday(date(2027, 1, 26)))   # Republic Day, Tuesday
        self.assertTrue(is_trading_holiday(date(2027, 3, 26)))   # Good Friday
        self.assertTrue(is_trading_holiday(date(2027, 4, 14)))   # Ambedkar Jayanti, Wednesday
        # An ordinary weekday opens.
        self.assertFalse(is_trading_holiday(date(2027, 1, 27)))
        # Weekends stay closed regardless.
        self.assertTrue(is_trading_holiday(date(2027, 1, 30)))

    def test_status_is_loud_about_what_is_missing(self) -> None:
        os.environ["ALLOW_PROVISIONAL_CALENDAR"] = "true"
        from nse_desk.guards import calendar_status

        status = calendar_status(date(2027, 1, 27))
        self.assertIn("PROVISIONAL_CALENDAR", status)
        self.assertIn("festival dates", status)
        self.assertIn("may trade on them", status)

    def test_provisional_set_holds_only_fixed_dates(self) -> None:
        from nse_desk.guards import NSE_HOLIDAYS_2027_PROVISIONAL

        self.assertEqual(
            NSE_HOLIDAYS_2027_PROVISIONAL,
            {date(2027, 1, 26), date(2027, 3, 26), date(2027, 4, 14)},
        )

    def test_unknown_year_still_fails_closed_with_the_flag_on(self) -> None:
        os.environ["ALLOW_PROVISIONAL_CALENDAR"] = "true"
        from nse_desk.guards import is_trading_holiday

        self.assertTrue(is_trading_holiday(date(2031, 6, 10)))


class CalendarWiringTests(unittest.TestCase):
    """Expiry maths and the guard must read the same calendar."""

    def test_expiry_rolls_over_a_known_2026_holiday(self) -> None:
        from nse_desk.stabilizer import get_nse_monthly_expiry

        # 24 November 2026 is a holiday, so the November expiry is 23 November.
        self.assertEqual(get_nse_monthly_expiry(2026, 11), date(2026, 11, 23))

    def test_2027_expiry_rolls_over_the_provisional_floor(self) -> None:
        from nse_desk.stabilizer import get_nse_monthly_expiry

        # 26 January 2027 is the last Tuesday and a holiday: the contract expires on the
        # previous trading day, Monday the 25th.
        self.assertEqual(get_nse_monthly_expiry(2027, 1), date(2027, 1, 25))


class ReleaseHygieneTests(unittest.TestCase):
    """Runtime state must not be part of a release."""

    def test_no_lifecycle_state_file_is_shipped(self) -> None:
        from pathlib import Path

        app_dir = Path(__file__).resolve().parents[1]
        self.assertFalse((app_dir / "data" / "lifecycle_state.json").exists())
        self.assertFalse((app_dir / "paper_desk.db").exists())

    def test_ignore_rules_cover_runtime_state(self) -> None:
        from pathlib import Path

        app_dir = Path(__file__).resolve().parents[1]
        app_ignore = (app_dir / ".gitignore").read_text(encoding="utf-8")
        root_ignore = (app_dir.parent / ".gitignore").read_text(encoding="utf-8")
        for rule in ("*.db", "lifecycle_state.json", "*_state.json"):
            self.assertIn(rule, app_ignore)
            self.assertIn(rule, root_ignore)


if __name__ == "__main__":
    unittest.main()
