"""
Tests for calculate_position_greeks (framework/exit_conditions.py).
"""

import logging
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from ib_async import Contract

from framework import exit_conditions
from framework.exit_conditions import calculate_position_greeks


def greeks(delta):
    return SimpleNamespace(delta=delta, gamma=0.01, theta=-0.1, vega=0.2)


class TestCalculatePositionGreeks(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        patcher = patch.object(exit_conditions.asyncio, "sleep", new=AsyncMock())
        patcher.start()
        self.addCleanup(patcher.stop)
        self.logger = logging.getLogger("test_exit_conditions")
        self.ib = MagicMock()
        self.ib.qualifyContractsAsync = AsyncMock(side_effect=lambda c: [c])

    async def test_sums_the_signed_leg_greeks_by_con_id(self):
        self.ib.reqMktData.side_effect = [
            SimpleNamespace(modelGreeks=greeks(-0.30)), SimpleNamespace(modelGreeks=greeks(-0.10)),
        ]
        legs = {"short": {"con_id": 1, "ratio": -1}, "long": {"con_id": 2, "ratio": 1}}

        result = await calculate_position_greeks(self.ib, legs, self.logger)

        self.assertAlmostEqual(result["delta"], 0.20)
        self.assertIsInstance(self.ib.qualifyContractsAsync.call_args_list[0].args[0], Contract)
        self.assertEqual(self.ib.qualifyContractsAsync.call_args_list[0].args[0].conId, 1)
        self.assertEqual(self.ib.cancelMktData.call_count, 2)

    async def test_none_when_a_leg_has_no_greeks_yet(self):
        self.ib.reqMktData.side_effect = [
            SimpleNamespace(modelGreeks=greeks(-0.30)), SimpleNamespace(modelGreeks=None),
        ]
        legs = {"short": {"con_id": 1, "ratio": -1}, "long": {"con_id": 2, "ratio": 1}}

        self.assertIsNone(await calculate_position_greeks(self.ib, legs, self.logger))
        self.assertEqual(self.ib.cancelMktData.call_count, 2)

    async def test_none_when_a_leg_cannot_be_qualified(self):
        self.ib.qualifyContractsAsync = AsyncMock(return_value=[])

        legs = {"short": {"con_id": 1, "ratio": -1}}

        self.assertIsNone(await calculate_position_greeks(self.ib, legs, self.logger))


if __name__ == "__main__":
    unittest.main()
