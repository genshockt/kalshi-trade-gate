"""Risk rules, one behaviour per test, all against mock data."""
import unittest

from tests.helpers import EXPIRE_BEFORE_CLOSE, NOW, RULES, has, run, snap
from trade_gate import checks

GAME = "KXDEMOGAME-10DEC26-HOME"        # closes 9 h after NOW, yes ask 82c, bid 80c
LATER = "KXDEMOGAME-20DEC26-HOME"       # closes 11 days after NOW


class TestApproval(unittest.TestCase):
    def test_good_order_passes(self):
        r = run(GAME)
        self.assertEqual(r["decision"], "APPROVE", r["reasons"])

    def test_rulebook_values(self):
        n, lr = RULES["types"]["normal"], RULES["types"]["learning"]
        self.assertEqual((n["max_stake_frac"], n["min_win_chance"], n["min_score"], n["max_hours_to_settle"]),
                         (0.05, 0.8, 8.0, 36))
        self.assertEqual((lr["weekly_budget_usd"], lr["max_per_trade_usd"]), (40.0, 5.0))
        self.assertEqual(RULES["drawdown"]["limit_frac"], 0.15)


class TestSizingAndConfidence(unittest.TestCase):
    def test_max_5_percent_of_cash_per_trade(self):
        # cash is $1000, so the cap is $50. 70 x 82c = $57.40 + fee is over it; 50 x 82c = $41 + fee is fine.
        self.assertTrue(has(run(GAME, count=70), "% of cash"))
        self.assertEqual(run(GAME, count=50)["decision"], "APPROVE")

    def test_win_chance_floor(self):
        self.assertTrue(has(run(GAME, win=0.79), "win chance"))
        self.assertFalse(has(run(GAME, win=0.95), "win chance"))

    def test_score_floor(self):
        self.assertTrue(has(run(GAME, score=7.9), "score 7.9"))

    def test_percent_style_win_chance_is_normalised(self):
        self.assertEqual(run(GAME, win=95)["decision"], "APPROVE")

    def test_expected_return_floor(self):
        # 85% chance at an 82c price is a thin edge after fees.
        self.assertTrue(has(run(GAME, win=0.85), "expected ROI"))


class TestTiming(unittest.TestCase):
    def test_must_settle_within_36_hours(self):
        self.assertTrue(has(run(LATER), "settles in"))

    def test_closed_market_rejected(self):
        sn = snap(GAME)
        sn.market["status"] = "closed"
        order = checks.Order(GAME, "yes", 10, 82, "normal", None, 0.95, 9.0, "official data (test)")
        r = checks.evaluate(order, sn, RULES, NOW)
        self.assertTrue(has(r, "not open"))


class TestLimitOrders(unittest.TestCase):
    def test_price_must_be_integer_cents_1_to_99(self):
        for bad in (0, 100, -5):
            r = run(GAME, price=bad)
            self.assertEqual(r["decision"], "REJECT")
            self.assertTrue(has(r, "limit orders only"))

    def test_resting_bid_needs_expiry(self):
        self.assertTrue(has(run(GAME, price=75), "need an expiry"))

    def test_resting_bid_with_expiry_ok(self):
        r = run(GAME, price=75, expire=EXPIRE_BEFORE_CLOSE)
        self.assertFalse(has(r, "need an expiry"))

    def test_expiry_must_be_before_close(self):
        r = run(GAME, price=75, expire=int(NOW.timestamp()) + 11 * 3600)
        self.assertTrue(has(r, "after market close"))


class TestPaperOnlyWeather(unittest.TestCase):
    W = "KXHIGHDEMO-10DEC26-T50"

    def test_live_weather_order_rejected(self):
        r = run(self.W)
        self.assertEqual(r["decision"], "REJECT")
        self.assertTrue(has(r, "paper-only"))

    def test_paper_flag_runs_other_checks_only(self):
        r = run(self.W, paper=True)
        self.assertFalse(has(r, "paper-only"))

    def test_human_approval_cannot_override(self):
        appr = {"a1": {"ticker": self.W, "side": "yes", "count": 10, "price": 82, "source": "test",
                       "expires_at": "2099-01-01T00:00:00Z"}}
        r = run(self.W, approvals=appr, approval_id="a1")
        self.assertTrue(has(r, "paper-only"))


class TestBlockedMarkets(unittest.TestCase):
    P = "KXDEMOSENATE-10DEC26-YES"

    def test_blocked_category_rejected(self):
        r = run(self.P)
        self.assertEqual(r["decision"], "REJECT")
        self.assertTrue(has(r, "blocked"))


class TestDrawdown(unittest.TestCase):
    def test_pause_trips_at_15_percent_and_blocks_new_buys(self):
        state = {"recorded_peak": 1200.0, "net_deposits_at_peak": 0.0}
        r = run(GAME, drawdown_state=state, net_deposits=0.0)  # 1000 vs peak 1200 = 16.7% down
        self.assertTrue(has(r, "drawdown pause"))

    def test_under_limit_is_ok(self):
        state = {"recorded_peak": 1100.0, "net_deposits_at_peak": 0.0}  # 9.1% down
        self.assertFalse(has(run(GAME, drawdown_state=state, net_deposits=0.0), "drawdown pause"))

    def test_pause_is_sticky_after_recovery(self):
        state = {"recorded_peak": 1000.0, "net_deposits_at_peak": 0.0, "paused": True}
        self.assertTrue(has(run(GAME, drawdown_state=state, net_deposits=0.0), "drawdown pause"))

    def test_deposit_does_not_mask_a_loss(self):
        # peak 1200 at 0 deposits; user adds 200; value is 1000 + ... compare: loss is 400 vs 1400 = 28%.
        state = {"recorded_peak": 1200.0, "net_deposits_at_peak": 0.0}
        self.assertTrue(has(run(GAME, drawdown_state=state, net_deposits=200.0), "drawdown pause"))

    def test_deposit_does_not_trip_the_pause(self):
        state = {"recorded_peak": 1000.0, "net_deposits_at_peak": 0.0}
        r = run(GAME, balance={"balance": 150000, "portfolio_value": 0}, drawdown_state=state, net_deposits=500.0)
        self.assertFalse(has(r, "drawdown pause"))


class TestLearningBudget(unittest.TestCase):
    L = dict(otype="learning", side="no", win=0.6, score=6.0, count=5, price=20)  # buys NO at 20c (crosses)

    def test_ok_when_budget_is_free(self):
        r = run(GAME, **self.L)
        self.assertEqual(r["decision"], "APPROVE", r["reasons"])

    def test_per_bet_cap(self):
        self.assertTrue(has(run(GAME, **dict(self.L, count=30)), "per learning trade"))

    def test_weekly_cap(self):
        ledger = {"orders": [{"ts": "2026-12-08T12:00:00+00:00", "type": "learning", "placed": True, "max_cost": 39.5}]}
        self.assertTrue(has(run(GAME, ledger=ledger, **self.L), "learning budget"))

    def test_budget_resets_monday(self):
        old = {"orders": [{"ts": "2026-12-06T12:00:00+00:00", "type": "learning", "placed": True, "max_cost": 39.5}]}
        self.assertFalse(has(run(GAME, ledger=old, **self.L), "learning budget"))

    def test_pause_below_account_floor(self):
        r = run(GAME, balance={"balance": 15000, "portfolio_value": 0}, **dict(self.L, count=1))
        self.assertTrue(has(r, "learning paused"))


class TestApprovalIds(unittest.TestCase):
    def test_unknown_approval_id_rejected(self):
        r = run(GAME, count=70, approval_id="nope")
        self.assertTrue(has(r, "approval id not found"))

    def test_matching_approval_overrides_soft_rule_only(self):
        appr = {"a1": {"ticker": GAME, "side": "yes", "count": 70, "price": 82, "source": "recorded by a person",
                       "expires_at": "2099-01-01T00:00:00Z"}}
        r = run(GAME, count=70, approvals=appr, approval_id="a1")
        self.assertEqual(r["decision"], "APPROVE", r["reasons"])
        self.assertTrue(r["overridden_by_approval"])

    def test_approval_for_a_different_order_does_not_match(self):
        appr = {"a1": {"ticker": GAME, "side": "yes", "count": 70, "price": 82, "source": "x",
                       "expires_at": "2099-01-01T00:00:00Z"}}
        self.assertTrue(has(run(GAME, count=71, approvals=appr, approval_id="a1"), "approval id not found"))

    def test_expired_approval(self):
        appr = {"a1": {"ticker": GAME, "side": "yes", "count": 70, "price": 82, "source": "x",
                       "expires_at": "2020-01-01T00:00:00Z"}}
        self.assertTrue(has(run(GAME, count=70, approvals=appr, approval_id="a1"), "approval id not found"))


class TestHeldPositions(unittest.TestCase):
    POS = [{"ticker": GAME, "position_fp": "5", "market_exposure_dollars": "4.00"}]

    def test_closing_a_held_position_needs_approval(self):
        r = run(GAME, side="no", price=20, expire=EXPIRE_BEFORE_CLOSE, positions=self.POS)
        self.assertTrue(has(r, "needs human approval"))

    def test_no_repeat_buys_in_held_market(self):
        self.assertTrue(has(run(GAME, positions=self.POS), "already holding"))


if __name__ == "__main__":
    unittest.main()
