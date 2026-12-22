"""
Unit tests for OptionOmega framework services:
- MarketDataService (reference counting, quotes, spread calculation)
- EntryScheduler (calendar, floating entry window, atomic daily latch)
- BrokerExitOrders (GTC PT/SL with broker OCA)
- LimitChaser (bounded entry chase, bounded soft exit chase)
- PositionMonitor (deadline calculation, exit coordination)
"""

import asyncio
from datetime import datetime, timezone
import logging
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch
import pytz
from ib_async import CommissionReport, Contract, Execution, Fill, IB, LimitOrder, OrderStatus, Ticker, Trade

from bots.optionomega.config import (
    EntryConfig,
    ExitConfig,
    ExitExecutionConfig,
    FloatingEntryConfig,
    FrequencyConfig,
    ProfitTargetConfig,
    StopLossConfig,
)
from framework.broker_exits import BrokerExitOrders
from framework.entry_scheduler import EntryScheduler, NY_TZ
from framework.limit_chaser import LimitChaser
from framework.market_data_service import MarketDataService
from framework.order_service import OrderService, ROLE_OPEN, ROLE_STOP_LOSS, ROLE_TAKE_PROFIT
from framework.position_manager import PositionManager, VirtualPosition
from framework.position_monitor import PositionMonitor


class TestMarketDataService(unittest.TestCase):

    def setUp(self):
        self.ib = MagicMock()
        self.logger = logging.getLogger("test_market_data")
        self.service = MarketDataService(self.ib, self.logger)

    def test_reference_counting(self):
        c = Contract(conId=12345, symbol="SPY")
        t1 = self.service.subscribe(c)
        self.ib.reqMktData.assert_called_once()
        self.assertEqual(self.service._ref_counts[12345], 1)

        t2 = self.service.subscribe(c)
        self.assertEqual(self.ib.reqMktData.call_count, 1)  # Reused
        self.assertEqual(self.service._ref_counts[12345], 2)

        self.service.unsubscribe(c)
        self.assertEqual(self.service._ref_counts[12345], 1)
        self.ib.cancelMktData.assert_not_called()

        self.service.unsubscribe(c)
        self.assertNotIn(12345, self.service._ref_counts)
        self.ib.cancelMktData.assert_called_once_with(c)

    def test_resubscribes_active_contracts_on_reconnect(self):
        ib = IB()
        ib.reqMktData = MagicMock()
        service = MarketDataService(ib, self.logger)
        c1, c2 = Contract(conId=1, symbol="SPY"), Contract(conId=2, symbol="QQQ")
        service.subscribe(c1, "106")
        service.subscribe(c2)
        service.unsubscribe(c2)  # no longer active, must not come back
        ib.reqMktData.reset_mock()
        new_ticker = Ticker(contract=c1)
        ib.reqMktData.return_value = new_ticker

        ib.connectedEvent.emit()

        ib.reqMktData.assert_called_once_with(c1, "106", False, False)
        self.assertIs(service._tickers[1], new_ticker)
        self.assertNotIn(2, service._tickers)

    def test_quote_validation(self):
        c = Contract(conId=100, symbol="SPY")
        ticker = Ticker(contract=c)
        self.service._tickers[100] = ticker

        # Missing quotes
        snap = self.service.get_quote(c)
        self.assertFalse(snap.is_valid)
        self.assertIn("Missing bid", snap.invalidation_reason)

        # Crossed market
        ticker.bid = 10.50
        ticker.ask = 10.20
        snap = self.service.get_quote(c)
        self.assertFalse(snap.is_valid)
        self.assertIn("Crossed market", snap.invalidation_reason)

        # Valid quote
        ticker.bid = 10.00
        ticker.ask = 10.20
        snap = self.service.get_quote(c)
        self.assertTrue(snap.is_valid)
        self.assertAlmostEqual(snap.mid, 10.10)

        # Max width violation
        snap = self.service.get_quote(c, max_bid_ask_width=0.10)
        self.assertFalse(snap.is_valid)
        self.assertIn("width", snap.invalidation_reason)


class TestEntryScheduler(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "sched.db")
        self.logger = logging.getLogger("test_sched")
        self.pm = PositionManager(self.db_path, self.logger)

    def tearDown(self):
        self.tmp.cleanup()

    def test_scheduled_days_and_blackouts(self):
        entry_cfg = EntryConfig(
            frequency=FrequencyConfig(type="weekly", days=["Mon", "Wed", "Fri"]),
            blackout_dates=["2026-11-06"],
            execution={"order_type": "limit", "mid_sampling_seconds": 0, "price_increment": 0.01, "wait_seconds": 1, "max_attempts": 1, "max_adverse_price_change": 0.05},
        )
        scheduler = EntryScheduler("bot1", entry_cfg, self.pm, self.logger)

        # 2026-11-02 is Monday -> True
        mon = NY_TZ.localize(datetime(2026, 11, 2, 11, 0, 0))
        self.assertTrue(scheduler.is_scheduled_day(mon))

        # 2026-11-03 is Tuesday -> False
        tue = NY_TZ.localize(datetime(2026, 11, 3, 11, 0, 0))
        self.assertFalse(scheduler.is_scheduled_day(tue))

        # 2026-11-06 is Friday, but is blacked out -> False
        fri_blackout = NY_TZ.localize(datetime(2026, 11, 6, 11, 0, 0))
        self.assertFalse(scheduler.is_scheduled_day(fri_blackout))

    def test_floating_window_and_atomic_latch(self):
        entry_cfg = EntryConfig(
            frequency=FrequencyConfig(type="daily"),
            floating_entry=FloatingEntryConfig(enabled=True, min_time="10:00", max_time="14:00"),
            execution={"order_type": "limit", "mid_sampling_seconds": 0, "price_increment": 0.01, "wait_seconds": 1, "max_attempts": 1, "max_adverse_price_change": 0.05},
        )
        scheduler = EntryScheduler("bot1", entry_cfg, self.pm, self.logger)

        early = NY_TZ.localize(datetime(2026, 11, 2, 9, 30, 0))
        can_enter, reason = scheduler.can_attempt_entry(early)
        self.assertFalse(can_enter)
        self.assertIn("outside floating window", reason)

        inside = NY_TZ.localize(datetime(2026, 11, 2, 10, 30, 0))
        can_enter, reason = scheduler.can_attempt_entry(inside)
        self.assertTrue(can_enter)

        # Consume latch
        self.assertTrue(scheduler.consume_latch("Triggered", dt=inside))

        # Second attempt is rejected because already latched
        can_enter, reason = scheduler.can_attempt_entry(inside)
        self.assertFalse(can_enter)
        self.assertIn("already consumed/latched", reason)

    def test_every_fixed_time_is_its_own_entry(self):
        entry_cfg = EntryConfig(
            frequency=FrequencyConfig(type="daily"),
            times=["13:35", "13:40", "13:45"],
            execution={"order_type": "limit", "mid_sampling_seconds": 0, "price_increment": 0.01, "wait_seconds": 1, "max_attempts": 1, "max_adverse_price_change": 0.05},
        )
        scheduler = EntryScheduler("bot1", entry_cfg, self.pm, self.logger)

        first = NY_TZ.localize(datetime(2026, 11, 2, 13, 35, 0))
        self.assertTrue(scheduler.can_attempt_entry(first)[0])
        self.assertTrue(scheduler.consume_latch("Triggered", dt=first))

        # The same time is used up, the next listed time is still available
        can_enter, reason = scheduler.can_attempt_entry(first)
        self.assertFalse(can_enter)
        self.assertIn("already consumed/latched", reason)
        second = NY_TZ.localize(datetime(2026, 11, 2, 13, 40, 0))
        self.assertTrue(scheduler.can_attempt_entry(second)[0])
        # A cycle that crosses the minute boundary after the match still consumes the matched slot
        late = NY_TZ.localize(datetime(2026, 11, 2, 13, 40, 2))
        self.assertTrue(scheduler.consume_latch("Triggered", dt=late))
        self.assertFalse(scheduler.consume_latch("Again", dt=second))
        self.assertFalse(scheduler.can_attempt_entry(second)[0])

        # A time that is not listed never enters
        self.assertFalse(scheduler.can_attempt_entry(NY_TZ.localize(datetime(2026, 11, 2, 13, 41, 0)))[0])

        # The next trading day starts with all times free again
        next_day = NY_TZ.localize(datetime(2026, 11, 3, 13, 35, 0))
        self.assertTrue(scheduler.can_attempt_entry(next_day)[0])


class TestBrokerExitOrders(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "exits.db")
        self.logger = logging.getLogger("test_broker_exits")
        self.pm = PositionManager(self.db_path, self.logger)
        self.order_service = OrderService(self.pm, self.logger)
        self.exits = BrokerExitOrders(self.order_service, self.logger)
        self.ib = MagicMock()
        self.order_service.attach(self.ib)

    def tearDown(self):
        self.tmp.cleanup()

    def test_protective_orders_placed_with_oca_and_gtc(self):
        # Create a position
        pos = self.order_service.create_position("bot1", {"dte": 0}, "SPY", quantity=1)
        contract = Contract(conId=999, symbol="SPY")

        pt_cfg = ProfitTargetConfig(type="percent", value=50)
        sl_cfg = StopLossConfig(type="percent", value=50, order_type="stop")

        # Mock ib.placeOrder
        def mock_place(c, o):
            return Trade(c, o, OrderStatus(orderId=o.orderId, status="Submitted"))
        self.ib.placeOrder.side_effect = mock_place

        pt_trade, sl_trade = self.exits.place_protective_exits(
            ib=self.ib,
            position_id=pos.position_id,
            contract=contract,
            entry_price=2.00,  # Debit entry 2.00: PT 50% = 3.00, SL 50% = 1.00
            filled_quantity=1,
            profit_target_cfg=pt_cfg,
            stop_loss_cfg=sl_cfg,
        )

        self.assertIsNotNone(pt_trade)
        self.assertIsNotNone(sl_trade)
        self.assertEqual(pt_trade.order.action, "SELL")
        self.assertEqual(sl_trade.order.action, "SELL")
        self.assertAlmostEqual(pt_trade.order.lmtPrice, 3.00)
        self.assertAlmostEqual(sl_trade.order.auxPrice, 1.00)
        self.assertEqual(pt_trade.order.tif, "GTC")
        self.assertEqual(sl_trade.order.tif, "GTC")
        self.assertEqual(pt_trade.order.ocaGroup, sl_trade.order.ocaGroup)
        self.assertTrue(pt_trade.order.ocaGroup.startswith("OCA_"))
        self.assertEqual(sl_trade.order.triggerMethod, 0)

    def test_stop_trigger_method_is_set_and_validated(self):
        pos = self.order_service.create_position("bot1", {"dte": 0}, "SPY", quantity=1)
        self.ib.placeOrder.side_effect = lambda c, o: Trade(c, o, OrderStatus(orderId=o.orderId, status="Submitted"))

        _, sl_trade = self.exits.place_protective_exits(
            ib=self.ib, position_id=pos.position_id, contract=Contract(conId=999, symbol="SPY"),
            entry_price=2.00, filled_quantity=1, profit_target_cfg=None,
            stop_loss_cfg=StopLossConfig(type="percent", value=50, trigger_method="last"),
        )
        self.assertEqual(sl_trade.order.triggerMethod, 2)

        with self.assertRaises(ValueError):
            StopLossConfig(type="percent", value=50, trigger_method="bogus")



class TestLimitChaserAsync(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "chaser.db")
        self.logger = logging.getLogger("test_chaser")
        self.pm = PositionManager(self.db_path, self.logger)
        self.order_service = OrderService(self.pm, self.logger)
        self.chaser = LimitChaser(self.order_service, self.logger)
        self.ib = MagicMock()
        self.order_service.attach(self.ib)

    async def asyncTearDown(self):
        self.tmp.cleanup()

    async def test_entry_chase_bounded_by_adverse_change(self):
        pos = self.order_service.create_position("bot1", {"dte": 0}, "SPY", quantity=1)
        contract = Contract(conId=100, symbol="SPY")

        active_trade = None
        def mock_place(c, o):
            nonlocal active_trade
            active_trade = Trade(c, o, OrderStatus(orderId=o.orderId, status="Submitted"))
            return active_trade

        self.ib.placeOrder.side_effect = mock_place

        # Run chase with short wait_seconds (0.01)
        # anchor = 2.00, starting offset = 0.00, increment = 0.02, budget = 0.05
        # 1st limit = 2.00, 2nd = 2.02, 3rd = 2.04, 4th = 2.05 (capped by budget 2.05!)
        result = await self.chaser.chase_entry(
            ib=self.ib,
            position_id=pos.position_id,
            contract=contract,
            quantity=1,
            anchor_mid=2.00,
            price_increment=0.02,
            wait_seconds=0.01,
            max_attempts=4,
            max_adverse_price_change=0.05,
        )

        self.assertFalse(result.success)
        self.ib.cancelOrder.assert_called()
        # IB rejects an empty time in force on a combo (error 10052)
        self.assertEqual(active_trade.order.tif, "DAY")

    async def test_soft_exit_bounded_by_natural_bid(self):
        pos = self.order_service.create_position("bot1", {"dte": 0}, "SPY", quantity=1)
        contract = Contract(conId=100, symbol="SPY")

        placed = []

        def mock_place(c, o):
            placed.append(o)
            return Trade(c, o, OrderStatus(orderId=o.orderId, status="Submitted"))

        self.ib.placeOrder.side_effect = mock_place

        # mid = 1.00, natural_bid = 0.95, increment = 0.03
        # Attempt 1: 1.00. Attempt 2: 0.97. Attempt 3: 0.95 (bounded by natural bid, never below it!)
        result = await self.chaser.chase_soft_exit(
            ib=self.ib,
            position_id=pos.position_id,
            contract=contract,
            quantity=1,
            current_mid=1.00,
            natural_bid=0.95,
            price_increment=0.03,
            wait_seconds=0.01,
            max_attempts=3,
        )

        self.assertFalse(result.success)
        self.ib.cancelOrder.assert_called()
        self.assertEqual(placed[0].tif, "DAY")

    async def test_entry_chase_with_unset_status_numbers(self):
        """ib_async 3.x: a Filled status without numbers; price and size come from trade.fills."""
        pos = self.order_service.create_position("bot1", {"dte": 0}, "SPY", quantity=1)
        contract = Contract(conId=100, symbol="SPY")

        def mock_place(c, o):
            trade = Trade(c, o, OrderStatus(orderId=o.orderId, status="Filled"))
            trade.fills.append(Fill(
                contract, Execution(execId="X1", shares=1, price=2.01),
                CommissionReport(), datetime(2026, 7, 2, 17, 0, tzinfo=timezone.utc)))
            return trade

        self.ib.placeOrder.side_effect = mock_place
        result = await self.chaser.chase_entry(
            ib=self.ib, position_id=pos.position_id, contract=contract, quantity=1,
            anchor_mid=2.00, price_increment=0.02, wait_seconds=0.01, max_attempts=2,
            max_adverse_price_change=0.05,
        )
        self.assertTrue(result.success)
        self.assertEqual(result.filled_quantity, 1)
        self.assertEqual(result.avg_fill_price, 2.01)

    async def test_chase_ended_without_fill_and_unset_numbers(self):
        pos = self.order_service.create_position("bot1", {"dte": 0}, "SPY", quantity=1)
        contract = Contract(conId=100, symbol="SPY")
        self.ib.placeOrder.side_effect = lambda c, o: Trade(
            c, o, OrderStatus(orderId=o.orderId, status="Cancelled"))

        entry = await self.chaser.chase_entry(
            ib=self.ib, position_id=pos.position_id, contract=contract, quantity=1,
            anchor_mid=2.00, price_increment=0.02, wait_seconds=0.01, max_attempts=2,
            max_adverse_price_change=0.05,
        )
        self.assertFalse(entry.success)
        self.assertEqual((entry.filled_quantity, entry.avg_fill_price), (0, None))

        exit_ = await self.chaser.chase_soft_exit(
            ib=self.ib, position_id=pos.position_id, contract=contract, quantity=1,
            current_mid=1.00, natural_bid=0.95, price_increment=0.03, wait_seconds=0.01,
            max_attempts=2,
        )
        self.assertFalse(exit_.success)
        self.assertEqual((exit_.filled_quantity, exit_.avg_fill_price), (0, None))

    async def test_chase_timeout_with_unset_numbers(self):
        pos = self.order_service.create_position("bot1", {"dte": 0}, "SPY", quantity=1)
        contract = Contract(conId=100, symbol="SPY")
        self.ib.placeOrder.side_effect = lambda c, o: Trade(
            c, o, OrderStatus(orderId=o.orderId, status="Submitted"))

        result = await self.chaser.chase_soft_exit(
            ib=self.ib, position_id=pos.position_id, contract=contract, quantity=1,
            current_mid=1.00, natural_bid=0.95, price_increment=0.03, wait_seconds=0.01,
            max_attempts=2,
        )
        self.assertFalse(result.success)
        self.assertEqual((result.filled_quantity, result.avg_fill_price), (0, None))


class TestPositionMonitor(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "mon.db")
        self.logger = logging.getLogger("test_mon")
        self.pm = PositionManager(self.db_path, self.logger)
        self.order_service = OrderService(self.pm, self.logger)
        self.market_data = MagicMock()
        self.chaser = MagicMock()

    def tearDown(self):
        self.tmp.cleanup()

    def test_deadline_detection(self):
        exit_cfg = ExitConfig(
            close_full_position_before_first_leg_expires=True,
            close_full_position_before_first_leg_expires_minutes=20,
            execution=ExitExecutionConfig(price_increment=0.01, wait_seconds=5, max_attempts=3),
        )
        monitor = PositionMonitor(
            "bot1", exit_cfg, self.order_service, self.pm, self.market_data, self.chaser, self.logger
        )

        # Create position with leg expiring at 16:00 NY
        legs = [{
            "leg_id": "front",
            "con_id": 1,
            "ratio": 1,
            "action": "BUY",
            "right": "CALL",
            "strike": 100.0,
            "last_trade_cutoff": "2026-11-03T16:00:00",
        }]
        pos = self.order_service.create_position("bot1", {"dte": 0}, "SPY", legs=legs, quantity=1)

        # 30 mins before cutoff -> False (outside 20 min window)
        now_30m = NY_TZ.localize(datetime(2026, 11, 3, 15, 30, 0))
        should_close, _ = monitor.should_close_for_deadline(pos, now_30m)
        self.assertFalse(should_close)

        # 15 mins before cutoff -> True (within 20 min window)
        now_15m = NY_TZ.localize(datetime(2026, 11, 3, 15, 45, 0))
        should_close, reason = monitor.should_close_for_deadline(pos, now_15m)
        self.assertTrue(should_close)
        self.assertIn("deadline window", reason)


if __name__ == "__main__":
    unittest.main()

