"""
Tests for the strategy bot's behaviour across a lost IB connection (bots/strategy/bot.py).

Only the reconnect handling is covered here; the trading logic is exercised through
tests/test_order_service.py.
"""

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from ib_async import Contract

from bots.strategy import bot as strategy_bot
from bots.strategy.bot import Bot
from bots.strategy.config import StrategyLegConfig


def make_config(**overrides):
    config = {
        "type": "strategy",
        "underlying_type": "Index",
        "underlying_symbol": "SPX",
        "underlying_exchange": "CBOE",
        "dte": 0,
        "entry_days": ["Monday"],
        "entry_times": ["10:00"],
        "legs": [
            {"name": "short_put", "right": "put", "ratio": -1,
             "strike_selection": "underlying_offset", "strike_offset": -50},
            {"name": "long_put", "right": "put", "ratio": 1,
             "strike_selection": "leg_offset", "strike_selection_parent": "short_put",
             "strike_offset": -10},
        ],
        "max_price_adjustments": 2,
        "price_adjustment_wait_seconds": 1,
        "takeprofit_factor": 0.5,
    }
    config.update(overrides)
    return config


def make_trade(order_ref="strategy_x:pos1:open", status="Submitted", avg_fill=0.0, fills=()):
    order = SimpleNamespace(orderRef=order_ref, lmtPrice=-1.5)
    return SimpleNamespace(
        order=order,
        contract=Contract(secType="BAG", symbol="SPX"),
        orderStatus=SimpleNamespace(
            status=status, avgFillPrice=avg_fill, filled=1.0 if avg_fill else 0.0
        ),
        fills=list(fills),
    )


def make_fill(sec_type, price, shares=1):
    return SimpleNamespace(
        contract=Contract(secType=sec_type, symbol="SPX"),
        execution=SimpleNamespace(shares=shares, price=price),
    )


class StrategyBotTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        for target in ("framework.bot_base.get_bot_logger", "framework.decorators.get_bot_logger"):
            patcher = patch(target)
            patcher.start().return_value = MagicMock()
            self.addCleanup(patcher.stop)
        # no real waiting: polls and the fill wait return at once
        for name, value in (("CONNECTION_POLL_SECONDS", 0.0), ("ENTRY_CONNECTION_WAIT_SECONDS", 2.0)):
            patcher = patch.object(strategy_bot, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

        self.conn_mgr = MagicMock()
        self.conn_mgr.is_connected.return_value = True
        self.bot = Bot("strategy_x", make_config(), MagicMock(), self.conn_mgr)
        self.ib = MagicMock()
        self.ib.trades.return_value = []
        self.bot.ib = self.ib
        self.bot._order_service = MagicMock()


class TestWaitForConnection(StrategyBotTestCase):
    async def test_returns_at_once_when_connected(self):
        self.assertTrue(await self.bot._wait_for_connection())
        self.assertTrue(await self.bot._wait_for_connection(5))

    async def test_waits_until_the_reconnect_succeeded(self):
        self.conn_mgr.is_connected.side_effect = [False, False, False, True]
        self.assertTrue(await self.bot._wait_for_connection())
        self.assertEqual(self.conn_mgr.is_connected.call_count, 4)

    async def test_timeout_when_the_connection_stays_down(self):
        self.conn_mgr.is_connected.return_value = False
        # polls of 0 s: the waited counter never advances, so use a poll that does
        with patch.object(strategy_bot, "CONNECTION_POLL_SECONDS", 1.0), \
                patch.object(strategy_bot.asyncio, "sleep", new=AsyncMock()):
            self.assertFalse(await self.bot._wait_for_connection(3))

    async def test_stop_request_ends_the_wait(self):
        self.conn_mgr.is_connected.return_value = False
        self.bot._stop_requested = True
        self.assertFalse(await self.bot._wait_for_connection())


class TestCurrentTrade(StrategyBotTestCase):
    async def test_same_trade_when_the_connection_never_dropped(self):
        trade = make_trade()
        self.ib.trades.return_value = [make_trade("other:ref:open"), trade]
        self.assertIs(await self.bot._current_trade(trade), trade)

    async def test_replayed_trade_replaces_the_inactive_one_after_a_reconnect(self):
        old = make_trade(status="Inactive")
        replayed = make_trade(status="Submitted")
        self.ib.trades.return_value = [replayed]
        self.assertIs(await self.bot._current_trade(old), replayed)

    async def test_waits_for_the_connection_before_looking(self):
        old = make_trade(status="Inactive")
        replayed = make_trade(status="Submitted")
        self.conn_mgr.is_connected.side_effect = [False, False, True]
        self.ib.trades.return_value = [replayed]
        self.assertIs(await self.bot._current_trade(old), replayed)

    async def test_none_when_ib_does_not_know_the_order(self):
        self.ib.trades.return_value = [make_trade("other:ref:open")]
        self.assertIsNone(await self.bot._current_trade(make_trade(status="Inactive")))

    async def test_none_when_stopping_while_disconnected(self):
        self.conn_mgr.is_connected.return_value = False
        self.bot._stop_requested = True
        self.assertIsNone(await self.bot._current_trade(make_trade()))


class TestEntryGuard(StrategyBotTestCase):
    async def test_entry_is_skipped_when_the_connection_stays_down(self):
        self.conn_mgr.is_connected.return_value = False
        self.bot._get_underlying_contract = AsyncMock()
        with patch.object(strategy_bot, "CONNECTION_POLL_SECONDS", 1.0), \
                patch.object(strategy_bot.asyncio, "sleep", new=AsyncMock()):
            await self.bot._execute_trading_logic()
        self.bot._get_underlying_contract.assert_not_awaited()

    async def test_entry_proceeds_once_the_connection_is_back(self):
        self.conn_mgr.is_connected.side_effect = [False, True]
        self.bot._get_underlying_contract = AsyncMock(return_value=None)
        await self.bot._execute_trading_logic()
        self.bot._get_underlying_contract.assert_awaited_once()

    async def test_mid_price_sampling_aborts_when_the_connection_drops(self):
        self.ib.isConnected.return_value = False
        leg = StrategyLegConfig(**make_config()["legs"][0])
        with patch.object(strategy_bot.asyncio, "sleep", new=AsyncMock()):
            self.assertIsNone(await self.bot._monitor_mid_prices([(leg, Contract(conId=1))]))


class ChaseTestCase(StrategyBotTestCase):
    def setUp(self):
        super().setUp()
        legs = [StrategyLegConfig(**raw) for raw in make_config()["legs"]]
        contracts = [
            Contract(conId=i + 1, right="P", strike=5000.0 - i * 10,
                     lastTradeDateOrContractMonth="20261221")
            for i in range(2)
        ]
        self.option_contracts = list(zip(legs, contracts))
        self.bot._order_service.create_position.return_value = SimpleNamespace(position_id="pos1")
        self.bot._place_bracket_orders = AsyncMock()
        # the fill wait does not wait
        patcher = patch.object(strategy_bot.asyncio, "sleep", new=AsyncMock())
        patcher.start()
        self.addCleanup(patcher.stop)

    async def run_chase(self):
        await self.bot._place_strategy_order(self.option_contracts, -1.5, 0.05)


class TestChaseAcrossReconnect(ChaseTestCase):
    async def test_fill_during_a_reconnect_places_brackets_with_the_replayed_fill_price(self):
        placed = make_trade(status="Submitted")
        self.bot._order_service.place_order.return_value = placed
        # the drop makes the placed Trade Inactive; IB replays the order as a new, filled Trade
        placed.orderStatus.status = "Inactive"
        filled = make_trade(status="Filled", avg_fill=-1.4)
        self.ib.trades.return_value = [filled]

        await self.run_chase()

        self.bot._place_bracket_orders.assert_awaited_once()
        self.assertEqual(self.bot._place_bracket_orders.await_args.args[2], -1.4)
        self.bot._order_service.modify_order.assert_not_called()
        self.bot._order_service.cancel_order.assert_not_called()

    async def test_still_working_order_after_a_reconnect_is_adjusted_on_the_new_trade(self):
        placed = make_trade(status="Inactive")
        self.bot._order_service.place_order.return_value = placed
        replayed = make_trade(status="Submitted")
        self.ib.trades.return_value = [replayed]

        await self.run_chase()

        modified = self.bot._order_service.modify_order.call_args_list
        self.assertTrue(modified)
        self.assertTrue(all(c.args[1] is replayed for c in modified))  # never the dead Trade
        self.bot._order_service.cancel_order.assert_called_once()
        self.assertIs(self.bot._order_service.cancel_order.call_args.args[1], replayed)

    async def test_chase_ends_when_ib_forgot_the_order(self):
        self.bot._order_service.place_order.return_value = make_trade(status="Inactive")
        self.ib.trades.return_value = []

        await self.run_chase()

        self.bot._order_service.modify_order.assert_not_called()
        self.bot._place_bracket_orders.assert_not_awaited()

    async def test_filled_order_without_a_fill_price_gets_no_brackets(self):
        self.bot._order_service.place_order.return_value = make_trade(status="Submitted")
        self.ib.trades.return_value = [make_trade(status="Filled", avg_fill=0.0)]

        await self.run_chase()

        self.bot._place_bracket_orders.assert_not_awaited()
        self.bot.logger.critical.assert_called_once()

    async def test_filled_order_without_status_price_uses_the_combo_execution_price(self):
        """Real Gateway, 2026-12-21: replayed Filled with avgFillPrice 0, price only in trade.fills."""
        self.bot._order_service.place_order.return_value = make_trade(status="Submitted")
        replayed = make_trade(
            status="Filled", avg_fill=0.0,
            fills=[make_fill("BAG", -0.22), make_fill("OPT", 1.32), make_fill("OPT", 1.54)],
        )
        self.ib.trades.return_value = [replayed]

        await self.run_chase()

        self.bot._place_bracket_orders.assert_awaited_once()
        self.assertEqual(self.bot._place_bracket_orders.await_args.args[2], -0.22)
        self.bot.logger.critical.assert_not_called()

    async def test_brackets_wait_for_the_connection(self):
        self.bot._order_service.place_order.return_value = make_trade(status="Submitted")
        self.ib.trades.return_value = [make_trade(status="Filled", avg_fill=-1.4)]
        # connected for the chase, down once before the brackets, then back
        self.conn_mgr.is_connected.side_effect = [True, False, True]

        await self.run_chase()

        self.bot._place_bracket_orders.assert_awaited_once()
        self.assertEqual(self.conn_mgr.is_connected.call_count, 3)


class TestChaseDeadline(ChaseTestCase):
    """Planned chase: 1 s wait * (2 adjustments + 1) + grace = 3 s + grace."""

    def setUp(self):
        super().setUp()
        self.bot._order_service.place_order.return_value = make_trade(status="Inactive")
        self.now = 1000.0
        self.bot._chase_clock = lambda: self.now

    def outage(self, seconds):
        """The connection comes back `seconds` after the order was placed."""
        async def sleep(_):
            self.now += seconds
        patcher = patch.object(strategy_bot.asyncio, "sleep", new=sleep)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_working_order_after_the_deadline_is_cancelled_not_chased(self):
        replayed = make_trade(status="Submitted")
        self.ib.trades.return_value = [replayed]
        self.outage(3 + strategy_bot.CHASE_DEADLINE_GRACE_SECONDS + 1)

        await self.run_chase()

        self.bot._order_service.modify_order.assert_not_called()
        self.bot._order_service.cancel_order.assert_called_once()
        self.assertIs(self.bot._order_service.cancel_order.call_args.args[1], replayed)
        self.bot._place_bracket_orders.assert_not_awaited()

    async def test_fill_after_the_deadline_still_gets_brackets(self):
        self.ib.trades.return_value = [make_trade(status="Filled", avg_fill=-1.4)]
        self.outage(3 + strategy_bot.CHASE_DEADLINE_GRACE_SECONDS + 1)

        await self.run_chase()

        self.bot._order_service.cancel_order.assert_not_called()
        self.bot._place_bracket_orders.assert_awaited_once()

    async def test_short_outage_within_the_deadline_continues_the_chase(self):
        self.ib.trades.return_value = [make_trade(status="Submitted")]
        self.outage(1)  # each round takes the planned 1 s

        await self.run_chase()

        self.assertTrue(self.bot._order_service.modify_order.called)  # still adjusting
        self.bot._order_service.cancel_order.assert_called_once()  # only the normal max-adjustments cancel


EXIT_CONDITIONS = [{"name": "delta_limit", "type": "position_delta", "operator": ">=", "threshold": 0.5}]


def make_position(position_id="pos1", status="OPEN"):
    return SimpleNamespace(
        position_id=position_id, status=status, quantity=2, signed_entry_price=-1.5,
        legs=[
            {"leg_id": "short_put", "con_id": 11, "ratio": 1, "action": "SELL", "status": "OPEN"},
            {"leg_id": "long_put", "con_id": 12, "ratio": 1, "action": "BUY", "status": "OPEN"},
        ],
    )


class ExitTestCase(StrategyBotTestCase):
    def setUp(self):
        super().setUp()
        self.bot = Bot("strategy_x", make_config(exit_conditions=EXIT_CONDITIONS), MagicMock(), self.conn_mgr)
        self.bot.ib = self.ib
        self.bot._order_service = MagicMock()
        self.position_manager = self.bot._order_service.position_manager
        patcher = patch.object(strategy_bot.asyncio, "sleep", new=AsyncMock())
        patcher.start()
        self.addCleanup(patcher.stop)


class TestCheckExitConditions(ExitTestCase):
    def setUp(self):
        super().setUp()
        self.bot._close_position = AsyncMock()
        self.position_manager.get_open_positions.return_value = [make_position()]

    async def check(self, greeks):
        with patch.object(strategy_bot, "calculate_position_greeks", new=AsyncMock(return_value=greeks)) as calc:
            await self.bot._check_exit_conditions()
        return calc

    async def test_met_conditions_close_the_position(self):
        calc = await self.check({"delta": 0.6})
        self.bot._close_position.assert_awaited_once()
        # signed ratios: SELL negative, BUY positive
        legs_data = calc.call_args.args[1]
        self.assertEqual(legs_data["short_put"], {"con_id": 11, "ratio": -1})
        self.assertEqual(legs_data["long_put"], {"con_id": 12, "ratio": 1})

    async def test_unmet_conditions_leave_the_position(self):
        await self.check({"delta": 0.1})
        self.bot._close_position.assert_not_awaited()

    async def test_unavailable_greeks_do_not_close(self):
        await self.check(None)
        self.bot._close_position.assert_not_awaited()

    async def test_position_that_is_not_open_or_still_opening_is_skipped(self):
        self.position_manager.get_open_positions.return_value = [
            make_position("pos1", "EXIT_WORKING"), make_position("pos2"),
        ]
        self.bot._opening_position_id = "pos2"
        calc = await self.check({"delta": 0.6})
        calc.assert_not_awaited()
        self.bot._close_position.assert_not_awaited()


class TestClosePosition(ExitTestCase):
    def setUp(self):
        super().setUp()
        legs = [StrategyLegConfig(**raw) for raw in make_config()["legs"]]
        contracts = [Contract(conId=11), Contract(conId=12)]
        self.bot._position_contracts = AsyncMock(return_value=list(zip(legs, contracts)))
        self.bot._monitor_mid_prices = AsyncMock(return_value=-1.52)
        self.position_manager.get_position.return_value = SimpleNamespace(status="EXIT_WORKING")

    def statuses(self):
        return [call.args[1] for call in self.position_manager.update_position_status.call_args_list]

    async def test_sells_the_combo_at_mid_and_keeps_a_filled_position_to_the_framework(self):
        self.bot._order_service.place_order.return_value = make_trade(status="Filled", avg_fill=-1.5)
        self.ib.trades.return_value = [self.bot._order_service.place_order.return_value]

        await self.bot._close_position(make_position())

        args = self.bot._order_service.place_order.call_args.args
        self.assertEqual(args[1], "pos1")
        self.assertEqual(args[2].secType, "BAG")
        self.assertEqual((args[3].action, args[3].totalQuantity, args[3].lmtPrice), ("SELL", 2, -1.5))
        self.assertEqual(args[4], "close")
        self.assertEqual(self.statuses(), ["EXIT_WORKING"])  # CLOSED comes from the order service

    async def test_unfilled_order_steps_down_then_cancels_and_reopens_the_position(self):
        trade = make_trade(status="Submitted")
        self.bot._order_service.place_order.return_value = trade
        self.ib.trades.return_value = [trade]

        await self.bot._close_position(make_position())

        prices = [call.kwargs["limit_price"] for call in self.bot._order_service.modify_order.call_args_list]
        self.assertEqual(prices, [-1.55, -1.6])  # max_price_adjustments is 2
        self.bot._order_service.cancel_order.assert_called_once()
        self.assertEqual(self.statuses(), ["EXIT_WORKING", "OPEN"])

    async def test_no_mid_price_places_no_order(self):
        self.bot._monitor_mid_prices = AsyncMock(return_value=None)

        await self.bot._close_position(make_position())

        self.bot._order_service.place_order.assert_not_called()
        self.assertEqual(self.statuses(), [])


if __name__ == "__main__":
    unittest.main()
