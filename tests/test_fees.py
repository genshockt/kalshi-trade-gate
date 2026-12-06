"""Fee math."""
import unittest

from tests.helpers import ROOT  # noqa: F401  (sets sys.path)
from trade_gate import fees


class TestFees(unittest.TestCase):
    def test_taker_quadratic(self):
        m = fees.FeeModel("quadratic", 1.0, "STD")
        self.assertAlmostEqual(m.order_fee(50, 100, True), 1.75)
        self.assertAlmostEqual(m.order_fee(50, 1, True), 0.0175)  # centicent rounding, not whole cents

    def test_maker_free_on_plain_quadratic(self):
        self.assertEqual(fees.FeeModel("quadratic", 1.0).order_fee(50, 100, False), 0.0)

    def test_maker_fee_types(self):
        mk = fees.FeeModel("quadratic_with_maker_fees", 1.0)
        self.assertAlmostEqual(mk.order_fee(50, 100, False), 0.4375)
        self.assertAlmostEqual(mk.order_fee(67, 100, True), 1.5477)
        combo = fees.FeeModel("quadratic_with_combo_maker_fees", 1.0)
        self.assertAlmostEqual(combo.order_fee(50, 100, False), 0.875)

    def test_multiplier(self):
        half = fees.FeeModel("quadratic_with_maker_fees", 0.5)
        self.assertAlmostEqual(half.order_fee(50, 100, True), 0.875)
        self.assertAlmostEqual(half.order_fee(50, 100, False), 0.2188)  # 0.21875 rounds UP

    def test_fee_free_series(self):
        self.assertEqual(fees.FeeModel("quadratic", 0.0).order_fee(50, 100, True), 0.0)

    def test_missing_fee_data_is_never_zero(self):
        m = fees.model_from_series({"ticker": "X"})
        self.assertEqual(m.source, "fallback")
        self.assertAlmostEqual(m.order_fee(50, 100, False), 1.75)  # maker charged as taker
        self.assertAlmostEqual(m.order_fee(50, 100, True), 1.75)

    def test_flat_type_uses_conservative_formula(self):
        m = fees.model_from_series({"ticker": "X", "fee_type": "flat", "fee_multiplier": 1})
        self.assertAlmostEqual(m.order_fee(50, 100, False), 1.75)

    def test_degenerate_inputs(self):
        m = fees.FeeModel("quadratic", 1.0)
        self.assertEqual(m.order_fee(0, 10), 0.0)
        self.assertEqual(m.order_fee(100, 10), 0.0)
        self.assertEqual(m.order_fee(50, 0), 0.0)


if __name__ == "__main__":
    unittest.main()
