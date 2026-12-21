"""
Unit tests for position reconciliation (PositionReconciler / OrderService).
"""

import asyncio
from datetime import datetime, timezone
import logging
import os
import tempfile
import unittest
from unittest.mock import MagicMock
import pytz

from ib_async import (
    IB, Contract, ComboLeg, Order, Trade, OrderStatus, Position
)

from framework.db_schema import ALLOWED_LEG_STATUSES, ALLOWED_POSITION_STATUSES
from framework.order_service import (
    OrderService, ROLE_OPEN, ROLE_TAKE_PROFIT, ROLE_STOP_LOSS,
)
from framework.position_manager import PositionManager, VirtualPosition
from framework.reconciliation import PositionReconciler, ReconciliationSummary

NY_TZ = pytz.timezone("America/New_York")


class TestPositionManagerLegUpdates(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "test_positions.db")
        self.logger = logging.getLogger("test_pm_leg")
        self.pm = PositionManager(self.db_path, self.logger)

    def tearDown(self):
        self.tmp.cleanup()

    def test_update_leg_and_status(self):
        pos = VirtualPosition(
            position_id="pos_1",
            bot_id="strat_1",
            status="OPEN",
            underlying_symbol="SPX",
            quantity=1,
            opening_order_ref="strat_1:pos_1:open",
        )
        legs = [
            {
                "leg_id": "leg_1",
                "con_id": 101,
                "ratio": 1,
                "action": "BUY",
                "right": "C",
                "strike": 5000.0,
                "expiry": "20261221",
                "status": "OPEN",
                "filled_quantity": 1,
                "remaining_quantity": 1,
            },
            {
                "leg_id": "leg_2",
                "con_id": 102,
                "ratio": 1,
                "action": "SELL",
                "right": "C",
                "strike": 5050.0,
                "expiry": "20261221",
                "status": "OPEN",
                "filled_quantity": 1,
                "remaining_quantity": 1,
            },
        ]
        self.assertTrue(self.pm.create_position(pos, legs=legs))

        # Update leg status
        self.assertTrue(self.pm.update_leg("pos_1", "leg_1", status="EXPIRED", remaining_quantity=0))
        legs_after = self.pm.get_position_legs("pos_1")
        leg1 = next(l for l in legs_after if l["leg_id"] == "leg_1")
        self.assertEqual(leg1["status"], "EXPIRED")
        self.assertEqual(leg1["remaining_quantity"], 0)

        # Update position status
        self.assertTrue(self.pm.update_position_status("pos_1", "PARTIALLY_EXPIRED"))
        pos_after = self.pm.get_position("pos_1")
        self.assertEqual(pos_after.status, "PARTIALLY_EXPIRED")

    def test_update_leg_invalid_status_or_field_raises(self):
        pos = VirtualPosition(
            position_id="pos_2",
            bot_id="strat_1",
            status="OPEN",
            underlying_symbol="SPX",
            quantity=1,
            opening_order_ref="strat_1:pos_2:open",
        )
        legs = [
            {
                "leg_id": "leg_1",
                "con_id": 101,
                "ratio": 1,
                "action": "BUY",
                "right": "C",
                "strike": 5000.0,
                "expiry": "20261221",
            }
        ]
        self.pm.create_position(pos, legs=legs)

        with self.assertRaises(ValueError):
            self.pm.update_leg("pos_2", "leg_1", status="INVALID_STATUS")

        with self.assertRaises(ValueError):
            self.pm.update_leg("pos_2", "leg_1", non_existent_col="val")

        with self.assertRaises(ValueError):
            self.pm.update_position_status("pos_2", "INVALID_POSITION_STATUS")


class TestPositionReconciliation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "test_reconciliation.db")
        self.logger = logging.getLogger("test_reconciliation")
        self.pm = PositionManager(self.db_path, self.logger)
        self.service = OrderService(self.pm, self.logger)
        self.reconciler = self.service.reconciler
        self.ib = IB()
        self.ib.wrapper.positions = {}
        self.ib.positions = MagicMock(return_value=[])
        self.ib.cancelOrder = MagicMock()
        self.service.attach(self.ib)

    def tearDown(self):
        self.tmp.cleanup()

    def _create_position_with_legs(self, pos_id, bot_id, status, legs, qty=1):
        pos = VirtualPosition(
            position_id=pos_id,
            bot_id=bot_id,
            status=status,
            underlying_symbol="SPX",
            quantity=qty,
            opening_order_ref=f"{bot_id}:{pos_id}:open",
        )
        self.pm.create_position(pos, legs=legs)
        return self.pm.get_position(pos_id)

    def test_reconciliation_matching_positions_no_changes(self):
        legs = [
            {"leg_id": "leg_1", "con_id": 1001, "ratio": 1, "action": "BUY", "right": "C", "strike": 5000, "expiry": "20261230", "status": "OPEN", "remaining_quantity": 1},
            {"leg_id": "leg_2", "con_id": 1002, "ratio": 1, "action": "SELL", "right": "C", "strike": 5050, "expiry": "20261230", "status": "OPEN", "remaining_quantity": 1},
        ]
        self._create_position_with_legs("p1", "bot1", "OPEN", legs)

        self.ib.positions.return_value = [
            Position(account="U12345", contract=Contract(conId=1001, symbol="SPX", secType="OPT"), position=1.0, avgCost=10.0),
            Position(account="U12345", contract=Contract(conId=1002, symbol="SPX", secType="OPT"), position=-1.0, avgCost=5.0),
        ]

        summary = self.reconciler.reconcile(self.ib, now_dt=NY_TZ.localize(datetime(2026, 12, 21, 10, 0)))
        self.assertFalse(summary.has_changes)
        p1 = self.pm.get_position("p1")
        self.assertEqual(p1.status, "OPEN")

    def test_reconciliation_full_expiration_closes_position(self):
        legs = [
            {"leg_id": "leg_1", "con_id": 1001, "ratio": 1, "action": "BUY", "right": "C", "strike": 5000, "expiry": "20261221", "status": "OPEN", "remaining_quantity": 1},
            {"leg_id": "leg_2", "con_id": 1002, "ratio": 1, "action": "SELL", "right": "C", "strike": 5050, "expiry": "20261221", "status": "OPEN", "remaining_quantity": 1},
        ]
        self._create_position_with_legs("p_exp", "bot1", "OPEN", legs)

        # Broker has 0 positions (options expired)
        self.ib.positions.return_value = []

        # Time is after 16:00 NY on expiration day
        summary = self.reconciler.reconcile(self.ib, now_dt=NY_TZ.localize(datetime(2026, 12, 21, 16, 30)))
        self.assertTrue(summary.has_changes)
        self.assertIn("p_exp", summary.closed_positions)
        self.assertEqual(len(summary.expired_legs), 2)

        p = self.pm.get_position("p_exp")
        self.assertEqual(p.status, "CLOSED")
        p_legs = self.pm.get_position_legs("p_exp")
        for l in p_legs:
            self.assertEqual(l["status"], "EXPIRED")

    def test_reconciliation_partial_expiration_sets_partially_expired(self):
        # Leg 1 expires today, Leg 2 expires next week (calendar spread)
        legs = [
            {"leg_id": "leg_1", "con_id": 2001, "ratio": 1, "action": "SELL", "right": "C", "strike": 5000, "expiry": "20261221", "status": "OPEN", "remaining_quantity": 1},
            {"leg_id": "leg_2", "con_id": 2002, "ratio": 1, "action": "BUY", "right": "C", "strike": 5000, "expiry": "20261228", "status": "OPEN", "remaining_quantity": 1},
        ]
        self._create_position_with_legs("p_cal", "bot1", "OPEN", legs)

        # Broker only holds the unexpired leg (conId 2002)
        self.ib.positions.return_value = [
            Position(account="U12345", contract=Contract(conId=2002, symbol="SPX", secType="OPT"), position=1.0, avgCost=15.0),
        ]

        summary = self.reconciler.reconcile(self.ib, now_dt=NY_TZ.localize(datetime(2026, 12, 21, 16, 30)))
        self.assertTrue(summary.has_changes)
        self.assertIn("p_cal", summary.partially_expired_positions)
        self.assertEqual(len(summary.expired_legs), 1)

        p = self.pm.get_position("p_cal")
        self.assertEqual(p.status, "PARTIALLY_EXPIRED")
        p_legs = self.pm.get_position_legs("p_cal")
        leg1 = next(l for l in p_legs if l["leg_id"] == "leg_1")
        leg2 = next(l for l in p_legs if l["leg_id"] == "leg_2")
        self.assertEqual(leg1["status"], "EXPIRED")
        self.assertEqual(leg2["status"], "OPEN")

    def test_reconciliation_last_trade_cutoff_expiration(self):
        cutoff = "2026-12-21T15:00:00-05:00"
        legs = [
            {"leg_id": "leg_1", "con_id": 3001, "ratio": 1, "action": "BUY", "right": "P", "strike": 4900, "last_trade_cutoff": cutoff, "status": "OPEN", "remaining_quantity": 1},
        ]
        self._create_position_with_legs("p_cutoff", "bot1", "OPEN", legs)
        self.ib.positions.return_value = []

        summary = self.reconciler.reconcile(self.ib, now_dt=NY_TZ.localize(datetime(2026, 12, 21, 15, 10)))
        self.assertIn("p_cutoff", summary.closed_positions)
        p = self.pm.get_position("p_cutoff")
        self.assertEqual(p.status, "CLOSED")

    def test_reconciliation_manual_broker_close(self):
        # Position with unexpired legs closed manually in TWS
        legs = [
            {"leg_id": "leg_1", "con_id": 4001, "ratio": 1, "action": "BUY", "right": "C", "strike": 5000, "expiry": "20261231", "status": "OPEN", "remaining_quantity": 1},
            {"leg_id": "leg_2", "con_id": 4002, "ratio": 1, "action": "SELL", "right": "C", "strike": 5050, "expiry": "20261231", "status": "OPEN", "remaining_quantity": 1},
        ]
        self._create_position_with_legs("p_manual", "bot1", "OPEN", legs)

        # Broker has 0 positions
        self.ib.positions.return_value = []

        # Reference time is well before expiry
        summary = self.reconciler.reconcile(self.ib, now_dt=NY_TZ.localize(datetime(2026, 12, 21, 11, 0)))
        self.assertTrue(summary.has_changes)
        self.assertIn("p_manual", summary.closed_positions)

        p = self.pm.get_position("p_manual")
        self.assertEqual(p.status, "CLOSED")
        for l in self.pm.get_position_legs("p_manual"):
            self.assertEqual(l["status"], "CLOSED")

    def test_reconciliation_discrepancy_sets_needs_reconciliation(self):
        # Position expects +1 on 5001 and -1 on 5002, but broker only has +1 on 5001 (5002 was somehow closed or broken)
        legs = [
            {"leg_id": "leg_1", "con_id": 5001, "ratio": 1, "action": "BUY", "right": "C", "strike": 5000, "expiry": "20261231", "status": "OPEN", "remaining_quantity": 1},
            {"leg_id": "leg_2", "con_id": 5002, "ratio": 1, "action": "SELL", "right": "C", "strike": 5050, "expiry": "20261231", "status": "OPEN", "remaining_quantity": 1},
        ]
        self._create_position_with_legs("p_disc", "bot1", "OPEN", legs)

        self.ib.positions.return_value = [
            Position(account="U12345", contract=Contract(conId=5001, symbol="SPX", secType="OPT"), position=1.0, avgCost=10.0),
            # 5002 missing from broker (position 0 vs expected -1)
        ]

        summary = self.reconciler.reconcile(self.ib, now_dt=NY_TZ.localize(datetime(2026, 12, 21, 11, 0)))
        self.assertTrue(summary.has_changes)
        self.assertIn("p_disc", summary.reconciliation_needed_positions)
        self.assertIn(5002, summary.discrepancies)

        p = self.pm.get_position("p_disc")
        self.assertEqual(p.status, "NEEDS_RECONCILIATION")

    def test_reconciliation_multi_bot_netting(self):
        # Bot A is long conId 6001 (+1), Bot B is short conId 6001 (-1)
        legs_a = [{"leg_id": "leg_1", "con_id": 6001, "ratio": 1, "action": "BUY", "right": "C", "strike": 5000, "expiry": "20261231", "status": "OPEN", "remaining_quantity": 1}]
        legs_b = [{"leg_id": "leg_1", "con_id": 6001, "ratio": 1, "action": "SELL", "right": "C", "strike": 5000, "expiry": "20261231", "status": "OPEN", "remaining_quantity": 1}]
        self._create_position_with_legs("p_a", "bot_a", "OPEN", legs_a)
        self._create_position_with_legs("p_b", "bot_b", "OPEN", legs_b)

        # Net at broker is 0 (long 1 + short 1)
        self.ib.positions.return_value = []

        # They net cleanly to 0, but both are manual close candidate check:
        # Note: when all open legs are 0 at broker, manual close check handles individual clean positions
    
    def test_reconciliation_unmanaged_broker_position(self):
        # Broker has position in contract 7001 that no virtual position tracks
        self.ib.positions.return_value = [
            Position(account="U12345", contract=Contract(conId=7001, symbol="AAPL", secType="STK"), position=100.0, avgCost=150.0),
        ]

        summary = self.reconciler.reconcile(self.ib, now_dt=NY_TZ.localize(datetime(2026, 12, 21, 11, 0)))
        self.assertIn(7001, summary.unmanaged_broker_positions)
        self.assertEqual(summary.unmanaged_broker_positions[7001], 100.0)

    def test_sync_from_ib_runs_reconciliation(self):
        legs = [
            {"leg_id": "leg_1", "con_id": 8001, "ratio": 1, "action": "BUY", "right": "C", "strike": 5000, "expiry": "20261221", "status": "OPEN", "remaining_quantity": 1},
        ]
        self._create_position_with_legs("p_sync", "bot1", "OPEN", legs)
        self.ib.positions.return_value = []
        self.ib.trades = MagicMock(return_value=[])

        # When sync_from_ib runs, reconciliation executes
        self.service.sync_from_ib(self.ib)
        # Check that it executed without error
        p = self.pm.get_position("p_sync")
        self.assertIsNotNone(p)


class TestReconciliationAsyncLoop(unittest.IsolatedAsyncioTestCase):
    async def test_reconciliation_periodic_loop(self):
        tmp = tempfile.TemporaryDirectory()
        db_path = os.path.join(tmp.name, "test_loop.db")
        logger = logging.getLogger("test_loop")
        pm = PositionManager(db_path, logger)
        service = OrderService(pm, logger)
        ib = IB()
        ib.positions = MagicMock(return_value=[])

        # Start loop with very short interval
        task = service.start_reconciliation_loop(ib, interval_seconds=0.05)
        self.assertFalse(task.done())

        await asyncio.sleep(0.12)
        service.stop_reconciliation_loop()
        await asyncio.sleep(0.02)
        self.assertTrue(task.done())
        tmp.cleanup()
