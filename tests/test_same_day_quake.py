"""Same-day quake rule: no resting / post-only bids on an earthquake market on the day it closes."""
import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

from tests.helpers import RULES, EXPIRE_BEFORE_CLOSE, has, run
from trade_gate import checks

ET = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 9, 10, 0, tzinfo=ET)
CLOSE_TODAY = datetime(2026, 12, 9, 18, 59, tzinfo=ET)
CLOSE_MONTH = datetime(2026, 12, 31, 18, 59, tzinfo=ET)


def reason(**kw):
    d = dict(ticker="KXBIGGESTQUAKE-09DEC26-6.0", series_ticker="KXBIGGESTQUAKE", close_dt=CLOSE_TODAY,
             would_cross=False, expire=EXPIRE_BEFORE_CLOSE, now=NOW)
    d.update(kw)
    return checks.same_day_quake_reason(RULES, **d)


class TestIsQuakeSeries(unittest.TestCase):
    def test_daily_and_monthly(self):
        self.assertTrue(checks.is_quake_series(RULES, "KXBIGGESTQUAKE-09DEC26-6.0", "KXBIGGESTQUAKE"))
        self.assertTrue(checks.is_quake_series(RULES, "KXBIGGESTQUAKEMONTH-31DEC26-7.6", ""))

    def test_regex_catches_similar_series(self):
        self.assertTrue(checks.is_quake_series(RULES, "KXSOMEQUAKE-09DEC26-5.0", "KXSOMEQUAKE"))

    def test_non_quake(self):
        self.assertFalse(checks.is_quake_series(RULES, "KXDEMOGAME-10DEC26-HOME", "KXDEMOGAME"))


class TestSameDayQuakeReason(unittest.TestCase):
    def test_rejects_resting_bid_same_day(self):
        self.assertIn("resting", reason(would_cross=False))

    def test_rejects_resting_without_expiry(self):
        self.assertIsNotNone(reason(would_cross=False, expire=None))

    def test_allows_crossing_limit_with_no_expiry(self):
        self.assertIsNone(reason(would_cross=True, expire=None))

    def test_rejects_crossing_post_only(self):
        self.assertIn("post-only", reason(would_cross=True, expire=EXPIRE_BEFORE_CLOSE))

    def test_allows_resting_on_monthly_before_close_day(self):
        self.assertIsNone(reason(ticker="KXBIGGESTQUAKEMONTH-31DEC26-7.6", series_ticker="KXBIGGESTQUAKEMONTH",
                                 close_dt=CLOSE_MONTH))

    def test_rejects_monthly_on_its_close_day(self):
        self.assertIsNotNone(reason(ticker="KXBIGGESTQUAKEMONTH-09DEC26-7.6", series_ticker="KXBIGGESTQUAKEMONTH"))

    def test_non_quake_same_day_resting_allowed(self):
        self.assertIsNone(reason(ticker="KXDEMOGAME-10DEC26-HOME", series_ticker="KXDEMOGAME"))

    def test_missing_close_time_fails_closed_for_resting(self):
        self.assertIn("close time missing", reason(close_dt=None))

    def test_missing_close_time_still_allows_fill_now(self):
        self.assertIsNone(reason(close_dt=None, would_cross=True, expire=None))

    def test_disabled_flag(self):
        self.assertIsNone(reason(enabled=False))


class TestThroughFullGate(unittest.TestCase):
    """Same rule, exercised end to end with mock market data."""

    def test_resting_quake_bid_is_rejected_and_cannot_be_overridden(self):
        r = run("KXBIGGESTQUAKE-09DEC26-6.0", side="no", count=5, price=78, otype="learning", win=0.8, score=6,
                expire=EXPIRE_BEFORE_CLOSE)
        self.assertEqual(r["decision"], "REJECT")
        self.assertTrue(has(r, "same-day quake"))

    def test_crossing_quake_buy_passes_the_quake_rule(self):
        r = run("KXBIGGESTQUAKE-09DEC26-6.0", side="no", count=5, price=83, otype="learning", win=0.9, score=7)
        self.assertFalse(has(r, "same-day quake"))

    def test_monthly_quake_resting_bid_passes_the_quake_rule(self):
        r = run("KXBIGGESTQUAKEMONTH-31DEC26-7.6", side="no", count=5, price=78, otype="learning", win=0.9, score=7,
                expire=EXPIRE_BEFORE_CLOSE)
        self.assertFalse(has(r, "same-day quake"))


if __name__ == "__main__":
    unittest.main()
