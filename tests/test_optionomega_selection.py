"""
Unit tests for the OptionOmega selection helpers (expiration, strikes, legs, combo,
entry-condition adapter, trading session close).
"""

from datetime import date
import unittest

from bots.optionomega.config import ConditionConfig, LegConfig
from bots.optionomega.selection import (
    SelectionError,
    build_combo,
    conditions_to_evaluator_config,
    delta_target,
    filter_strikes,
    order_legs,
    parse_session_close,
    round_strike,
    select_expiration,
    snap_strike,
)


class TestExpirationAndStrikes(unittest.TestCase):

    def test_nearest_expiration_ignores_past_and_prefers_earlier_on_tie(self):
        expirations = ["20261102", "20261106", "20261110", "20261120"]
        today = date(2026, 11, 4)
        self.assertEqual(select_expiration(expirations, today, 3, exact=False), "20261106")
        # 20261106 and 20261110 are both 2 days from the target 20261108: the earlier one wins
        self.assertEqual(select_expiration(expirations, today, 4, exact=False), "20261106")
        self.assertEqual(select_expiration(expirations, today, 0, exact=False), "20261106")

    def test_exact_expiration(self):
        expirations = ["20261106", "20261110"]
        today = date(2026, 11, 4)
        self.assertEqual(select_expiration(expirations, today, 6, exact=True), "20261110")
        with self.assertRaises(SelectionError):
            select_expiration(expirations, today, 5, exact=True)

    def test_no_future_expiration(self):
        with self.assertRaises(SelectionError):
            select_expiration(["20261101"], date(2026, 11, 4), 0, exact=False)

    def test_snap_strike(self):
        strikes = [100.0, 105.0, 110.0]
        self.assertEqual(snap_strike(107.0, strikes, exact=False), 105.0)
        self.assertEqual(snap_strike(110.0, strikes, exact=True), 110.0)
        with self.assertRaises(SelectionError):
            snap_strike(107.0, strikes, exact=True)
        with self.assertRaises(SelectionError):
            snap_strike(107.0, [], exact=False)

    def test_rounding_and_filter(self):
        self.assertEqual(round_strike(102.4, 5.0), 100.0)
        self.assertEqual(round_strike(102.6, 5.0), 105.0)
        self.assertEqual(round_strike(102.6, None), 102.6)
        self.assertEqual(filter_strikes([101.0, 100.0, 105.0, 107.5], 5.0), [100.0, 105.0])
        self.assertEqual(filter_strikes([105.0, 100.0], None), [100.0, 105.0])

    def test_delta_target_accepts_percent_and_fraction(self):
        self.assertAlmostEqual(delta_target(30), 0.30)
        self.assertAlmostEqual(delta_target(0.30), 0.30)
        self.assertAlmostEqual(delta_target(-30), 0.30)


class TestLegOrderAndCombo(unittest.TestCase):

    def _leg(self, leg_id, strike):
        return LegConfig(id=leg_id, action="buy", right="call", dte=7, strike=strike)

    def test_parents_are_resolved_first(self):
        child = self._leg("child", {"type": "offset", "parent": "root", "value": 5})
        grandchild = self._leg("grandchild", {"type": "offset", "parent": "child", "value": 5})
        root = self._leg("root", {"type": "delta", "value": 30})
        ordered = [leg.id for leg in order_legs([grandchild, child, root])]
        self.assertEqual(ordered, ["root", "child", "grandchild"])

    def test_build_combo(self):
        combo = build_combo("SPY", "USD", [(11, 1, "sell"), (22, 2, "BUY")])
        self.assertEqual(combo.secType, "BAG")
        self.assertEqual(combo.symbol, "SPY")
        self.assertEqual([(l.conId, l.ratio, l.action) for l in combo.comboLegs], [(11, 1, "SELL"), (22, 2, "BUY")])


class TestConditionAdapter(unittest.TestCase):

    def test_intraday_move_percent_becomes_fraction_and_operator(self):
        up, down = conditions_to_evaluator_config([
            ConditionConfig(type="underlying_intraday_move", direction="up", unit="percent", threshold=0.5),
            ConditionConfig(type="underlying_intraday_move", direction="down", threshold=0.5),
        ])
        self.assertEqual((up["threshold"], up["operator"]), (0.005, ">="))
        self.assertEqual((down["threshold"], down["operator"]), (-0.005, "<="))

    def test_sma_and_vix(self):
        sma, vix = conditions_to_evaluator_config([
            ConditionConfig(type="SMA", direction="up", period=20, timeframe="daily"),
            ConditionConfig(type="VIX", direction="down", threshold=25),
        ])
        self.assertEqual((sma["period"], sma["operator"]), (20, ">"))
        self.assertEqual((vix["threshold"], vix["operator"]), (25, "<="))

    def test_unsupported_or_incomplete_conditions_are_rejected(self):
        bad = [
            ConditionConfig(type="underlying_intraday_move", direction="up", unit="points", threshold=5),
            ConditionConfig(type="underlying_intraday_move", threshold=0.5),
            ConditionConfig(type="SMA", direction="up"),
            ConditionConfig(type="SMA", direction="up", period=5, timeframe="minute"),
            ConditionConfig(type="VIX", direction="up"),
            ConditionConfig(type="RSI", direction="up"),
        ]
        for cond in bad:
            with self.subTest(cond=cond):
                with self.assertRaises(ValueError):
                    conditions_to_evaluator_config([cond])


class TestSessionClose(unittest.TestCase):

    HOURS = "20261125:0930-20261125:1600;20261126:CLOSED;20261127:0930-20261127:1300"

    def test_regular_close_and_early_close(self):
        regular = parse_session_close(self.HOURS, "US/Eastern", "20261125")
        self.assertEqual((regular.hour, regular.minute), (16, 0))
        self.assertEqual(regular.utcoffset().total_seconds(), -5 * 3600)
        early = parse_session_close(self.HOURS, "US/Eastern", "20261127")
        self.assertEqual((early.hour, early.minute), (13, 0))

    def test_unlisted_closed_or_unknown_zone_gives_none(self):
        self.assertIsNone(parse_session_close(self.HOURS, "US/Eastern", "20261201"))
        self.assertIsNone(parse_session_close(self.HOURS, "US/Eastern", "20261126"))
        self.assertIsNone(parse_session_close(self.HOURS, "Nowhere/Land", "20261125"))
        self.assertIsNone(parse_session_close("", "US/Eastern", "20261125"))


if __name__ == "__main__":
    unittest.main()
