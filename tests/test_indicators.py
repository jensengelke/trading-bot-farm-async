"""Unit tests for framework.indicators (TradingView definitions)."""

import unittest

from framework.indicators import ema, rsi, sma

# Wilder's classic RSI(14) example (StockCharts "RSI" article).
WILDER_CLOSES = [
    44.3389, 44.0902, 44.1497, 43.6124, 44.3278, 44.8264, 45.0955, 45.4245, 45.8433, 46.0826,
    45.8931, 46.0328, 45.6140, 46.2820, 46.2820, 46.0028, 46.0328, 46.4116, 46.2222, 45.6439,
]


class TestSma(unittest.TestCase):
    def test_last_period_values(self):
        self.assertAlmostEqual(sma([1, 2, 3, 4, 5], 3), 4.0)

    def test_not_enough_values(self):
        self.assertIsNone(sma([1, 2], 3))

    def test_invalid_period(self):
        with self.assertRaises(ValueError):
            sma([1, 2, 3], 0)


class TestEma(unittest.TestCase):
    def test_seed_is_sma_of_first_period(self):
        self.assertAlmostEqual(ema([1, 2, 3], 3), 2.0)

    def test_recursion_after_seed(self):
        # period 3: alpha 0.5, seed sma(1,2,3)=2, then 0.5*4 + 0.5*2 = 3, then 0.5*5 + 0.5*3 = 4
        self.assertAlmostEqual(ema([1, 2, 3, 4, 5], 3), 4.0)

    def test_not_enough_values(self):
        self.assertIsNone(ema([1, 2], 3))


class TestRsi(unittest.TestCase):
    def test_wilder_example_first_value(self):
        self.assertAlmostEqual(rsi(WILDER_CLOSES[:15], 14), 70.53, places=2)

    def test_wilder_example_second_value(self):
        self.assertAlmostEqual(rsi(WILDER_CLOSES[:16], 14), 66.32, places=2)

    def test_wilder_example_fifth_value(self):
        self.assertAlmostEqual(rsi(WILDER_CLOSES[:20], 14), 57.97, places=2)

    def test_needs_period_plus_one_values(self):
        self.assertIsNone(rsi(WILDER_CLOSES[:14], 14))

    def test_only_gains_is_100(self):
        self.assertEqual(rsi(list(range(1, 20)), 14), 100.0)

    def test_only_losses_is_0(self):
        self.assertEqual(rsi(list(range(20, 1, -1)), 14), 0.0)

    def test_flat_series_is_100_like_tradingview(self):
        self.assertEqual(rsi([5.0] * 20, 14), 100.0)


if __name__ == "__main__":
    unittest.main()
