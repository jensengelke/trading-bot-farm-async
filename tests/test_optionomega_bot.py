"""
Unit tests for OptionOmega Bot instantiation, lifecycle and the entry / exit orchestration.
"""

from datetime import datetime, timedelta
import logging
import os
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch
import yaml
from ib_async import Contract

from bots.optionomega.bot import Bot, NY_TZ
from bots.optionomega.selection import SelectionError
from framework.config.system_config import SystemConfig
from framework.limit_chaser import ChaseResult


class TestOptionOmegaBotLifecycle(unittest.IsolatedAsyncioTestCase):

    def setUp(self):
        fixture_path = Path("docs/fixtures/optionomega_calendar_example.yaml")
        with open(fixture_path, "r", encoding="utf-8") as f:
            self.bot_config = yaml.safe_load(f)

        self.system_config = MagicMock()
        self.system_config.get.side_effect = lambda k, default=None: {
            "connection.host": "127.0.0.1",
            "connection.port": 7497,
            "connection.client_id": 1,
            "database.path": ":memory:",
        }.get(k, default)

        self.ib_conn_mgr = MagicMock()
        self.mock_ib = MagicMock()
        self.mock_ib.trades.return_value = []
        self.ib_conn_mgr.connect = AsyncMock(return_value=self.mock_ib)

    @patch("framework.decorators.get_bot_logger")
    @patch("framework.bot_base.get_bot_logger")
    async def test_bot_instantiation_and_lifecycle(self, mock_base_logger, mock_dec_logger):
        test_logger = logging.getLogger("test_oo_bot")
        mock_base_logger.return_value = test_logger
        mock_dec_logger.return_value = test_logger
        bot = Bot(
            bot_id="oo_calendar_test",
            config=self.bot_config,
            system_config=self.system_config,
            ib_connection_manager=self.ib_conn_mgr,
        )
        self.assertEqual(bot.bot_id, "oo_calendar_test")
        self.assertEqual(bot.validated_config.name, "SPY illustrative calendar")

        # Stop immediately so start doesn't loop forever
        bot._stop_requested = True
        await bot.start()

        self.ib_conn_mgr.connect.assert_called_once()
        self.assertIsNotNone(bot.scheduler)
        self.assertIsNotNone(bot.position_monitor)
        self.assertIsNotNone(bot.broker_exits)
        self.assertIsNotNone(bot.limit_chaser)

        await bot.stop()
        self.assertIsNone(bot.ib)





class OptionOmegaBotTestCase(unittest.IsolatedAsyncioTestCase):
    """Builds a bot on a temporary database with a mocked IB connection."""

    def setUp(self):
        with open(Path("docs/fixtures/optionomega_calendar_example.yaml"), "r", encoding="utf-8") as f:
            self.bot_config = yaml.safe_load(f)
        self.bot_config["test_mode"] = False
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = os.path.join(self.tmp.name, "oo.db")
        test_logger = logging.getLogger("test_oo_bot")
        for target in ("framework.decorators.get_bot_logger", "framework.bot_base.get_bot_logger"):
            patcher = patch(target, return_value=test_logger)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def make_bot(self) -> Bot:
        system_config = MagicMock()
        system_config.get.side_effect = lambda k, default=None: {
            "connection.host": "127.0.0.1",
            "connection.port": 7497,
            "connection.client_id": 1,
            "database.path": self.db_path,
        }.get(k, default)
        mock_ib = MagicMock()
        mock_ib.trades.return_value = []
        mock_ib.positions.return_value = []
        ib_conn_mgr = MagicMock()
        ib_conn_mgr.connect = AsyncMock(return_value=mock_ib)
        ib_conn_mgr.is_connected.return_value = True

        bot = Bot("oo_test", self.bot_config, system_config, ib_conn_mgr)
        bot._stop_requested = True
        await bot.start()
        bot._stop_requested = False
        return bot

    def option(self, con_id, strike, expiry="20261106", right="C") -> Contract:
        return Contract(
            conId=con_id, symbol="SPY", secType="OPT", strike=strike, right=right,
            lastTradeDateOrContractMonth=expiry, multiplier="100", localSymbol=f"SPY {strike}{right}",
        )

    def create_open_position(self, bot, **fields):
        position = bot.order_service.create_position(
            "oo_test", bot.config, "SPY",
            legs=[
                {"leg_id": "front", "con_id": 11, "ratio": 1, "action": "SELL", "right": "C",
                 "strike": 118.0, "expiry": "20261106"},
                {"leg_id": "back", "con_id": 22, "ratio": 1, "action": "BUY", "right": "C",
                 "strike": 118.0, "expiry": "20261211"},
            ],
            quantity=1,
        )
        bot.position_manager.update_position_status(position.position_id, "OPEN", **fields)
        return bot.position_manager.get_position(position.position_id)


    async def entry_bot(self, conditions_met=True, anchor=2.00):
        bot = await self.make_bot()
        self.front = self.option(11, 118.0, "20261106")
        self.back = self.option(22, 118.0, "20261211")
        cutoff = NY_TZ.localize(datetime(2026, 11, 6, 16, 0))
        bot._get_underlying = AsyncMock(return_value=Contract(conId=1, symbol="SPY"))
        bot._get_underlying_price = AsyncMock(return_value=100.0)
        bot._condition_evaluator = MagicMock(evaluate_all=AsyncMock(return_value=conditions_met))
        bot.scheduler = MagicMock()
        bot.scheduler.can_attempt_entry.return_value = (True, "inside window")
        bot.scheduler.consume_latch.return_value = True
        bot._select_legs = AsyncMock(side_effect=self.select_legs(bot))
        bot._combo_min_tick = AsyncMock(return_value=0.01)
        bot._first_expiry_cutoffs = AsyncMock(return_value={11: cutoff})
        bot._sample_combo = AsyncMock(return_value=(anchor, anchor - 0.05, anchor + 0.05, "OK"))
        bot._contract_for = AsyncMock(side_effect=lambda con_id: self.option(con_id, 118.0))
        bot.broker_exits = MagicMock()
        bot.limit_chaser = MagicMock(chase_entry=AsyncMock(side_effect=self.fill(bot)))
        return bot

    def select_legs(self, bot):
        async def select(underlying, price):
            self.latch_consumed_before_selection = bot.scheduler.consume_latch.called
            legs = {leg.id: leg for leg in bot.validated_config.legs}
            return [(legs["front"], self.front), (legs["back"], self.back)]
        return select

    def fill(self, bot):
        async def chase(**kwargs):
            # What the OrderService does for a filled opening order
            bot.position_manager.update_position_status(
                kwargs["position_id"], "OPEN", signed_entry_price=2.01, quantity=kwargs["quantity"]
            )
            return ChaseResult(True, None, kwargs["quantity"], 2.01, "Filled", "filled")
        return chase


class TestStrikeSelection(OptionOmegaBotTestCase):

    def chain(self, expiry, strikes):
        return SimpleNamespace(
            tradingClass="SPY", exchange="SMART", multiplier="100",
            expirations={expiry}, strikes=set(strikes),
        )

    async def prepare(self, bot, back_strikes):
        today = datetime.now(NY_TZ).date()
        front_expiry = (today + timedelta(days=7)).strftime("%Y%m%d")
        back_expiry = (today + timedelta(days=35)).strftime("%Y%m%d")
        bot.ib.reqSecDefOptParamsAsync = AsyncMock(return_value=[
            self.chain(front_expiry, [float(s) for s in range(90, 131)]),
            self.chain(back_expiry, back_strikes),
        ])

        async def qualify(option):
            option.conId = int(option.strike) * 1000 + int(option.lastTradeDateOrContractMonth[-2:])
            return [option]
        bot.ib.qualifyContractsAsync = AsyncMock(side_effect=qualify)

        def subscribe(contract, generic_ticks=None):
            delta = max(0.01, min(0.99, 1 - (contract.strike - 90) / 40))
            return SimpleNamespace(modelGreeks=SimpleNamespace(delta=delta))
        bot.market_data = MagicMock()
        bot.market_data.subscribe.side_effect = subscribe
        return front_expiry, back_expiry

    async def test_delta_leg_is_bisected_and_exact_offset_follows_it(self):
        bot = await self.make_bot()
        front_expiry, back_expiry = await self.prepare(bot, [float(s) for s in range(90, 131)])

        selected = await bot._select_legs(Contract(conId=1, symbol="SPY"), 100.0)

        (front_leg, front), (back_leg, back) = selected
        self.assertEqual((front_leg.id, back_leg.id), ("front", "back"))
        self.assertEqual((front.strike, front.lastTradeDateOrContractMonth), (118.0, front_expiry))
        self.assertEqual((back.strike, back.lastTradeDateOrContractMonth), (118.0, back_expiry))
        # A bisection needs a handful of lookups, not one per strike (41 strikes)
        self.assertLess(bot.market_data.subscribe.call_count, 10)

    async def test_exact_offset_missing_in_back_expiry_rejects_entry(self):
        bot = await self.make_bot()
        await self.prepare(bot, [float(s) for s in range(90, 131) if s != 118])

        with self.assertRaises(SelectionError):
            await bot._select_legs(Contract(conId=1, symbol="SPY"), 100.0)

    async def test_strikes_without_greeks_are_skipped(self):
        bot = await self.make_bot()
        await self.prepare(bot, [float(s) for s in range(90, 131)])
        good_subscribe = bot.market_data.subscribe.side_effect

        def subscribe(contract, generic_ticks=None):
            if contract.strike == 118.0:
                return SimpleNamespace(modelGreeks=None)
            return good_subscribe(contract)
        bot.market_data.subscribe.side_effect = subscribe

        with patch("bots.optionomega.bot.GREEKS_WAIT_SECONDS", 0.0):
            # 118 has no greeks: a neighbouring strike is used (117: delta 0.325, 119: 0.275)
            front = (await bot._select_legs(Contract(conId=1, symbol="SPY"), 100.0))[0][1]
        self.assertIn(front.strike, (117.0, 119.0))


class TestEntryFlow(OptionOmegaBotTestCase):

    async def test_entry_creates_position_chases_and_protects(self):
        bot = await self.entry_bot()

        await bot._evaluate_entry()

        self.assertTrue(self.latch_consumed_before_selection)
        position = bot.position_manager.get_open_positions("oo_test")[0]
        self.assertEqual(position.status, "OPEN")
        self.assertEqual(position.underlying_entry_price, 100.0)
        self.assertTrue(position.close_before_first_expiry)
        self.assertIn("2026-11-06T16:00:00", position.first_expiry_cutoff)
        legs = {leg["leg_id"]: leg for leg in position.legs}
        self.assertEqual((legs["front"]["action"], legs["front"]["con_id"], legs["front"]["expiry"]), ("SELL", 11, "20261106"))
        self.assertEqual((legs["back"]["action"], legs["back"]["con_id"]), ("BUY", 22))
        self.assertIn("2026-11-06T16:00:00", legs["front"]["last_trade_cutoff"])
        self.assertIsNone(legs["back"]["last_trade_cutoff"])

        chase = bot.limit_chaser.chase_entry.call_args.kwargs
        self.assertEqual(chase["anchor_mid"], 2.00)
        self.assertEqual((chase["max_attempts"], chase["wait_seconds"]), (5, 20))
        self.assertEqual(chase["tick_size"], 0.01)
        self.assertEqual(
            [(l.conId, l.action) for l in chase["contract"].comboLegs], [(11, "SELL"), (22, "BUY")]
        )

        exits = bot.broker_exits.place_protective_exits.call_args.kwargs
        self.assertEqual((exits["entry_price"], exits["filled_quantity"]), (2.01, 1))
        self.assertEqual(exits["position_id"], position.position_id)
        self.assertEqual(exits["profit_target_cfg"].value, 50)
        self.assertEqual(
            sorted((l.conId, l.action) for l in exits["contract"].comboLegs), [(11, "SELL"), (22, "BUY")]
        )

    async def test_conditions_not_met_do_not_consume_the_latch(self):
        bot = await self.entry_bot(conditions_met=False)

        await bot._evaluate_entry()

        bot.scheduler.consume_latch.assert_not_called()
        bot._select_legs.assert_not_awaited()

    async def test_missing_underlying_price_cannot_fire(self):
        bot = await self.entry_bot()
        bot._get_underlying_price = AsyncMock(return_value=None)

        await bot._evaluate_entry()

        bot._condition_evaluator.evaluate_all.assert_not_awaited()
        bot.scheduler.consume_latch.assert_not_called()

    async def test_anchor_outside_premium_limits_skips_entry_but_uses_the_day(self):
        bot = await self.entry_bot(anchor=5.00)  # max_debit_for_open is 3.00

        await bot._evaluate_entry()

        bot.scheduler.consume_latch.assert_called_once()
        bot.limit_chaser.chase_entry.assert_not_awaited()
        self.assertEqual(bot.position_manager.get_active_position_count("oo_test"), 0)

    async def test_no_quote_skips_entry(self):
        bot = await self.entry_bot()
        bot._sample_combo = AsyncMock(return_value=(None, None, None, "Missing bid"))

        await bot._evaluate_entry()

        bot.limit_chaser.chase_entry.assert_not_awaited()

    async def test_test_mode_selects_but_places_nothing(self):
        self.bot_config["test_mode"] = True
        bot = await self.entry_bot()

        await bot._evaluate_entry()

        bot._select_legs.assert_awaited_once()
        bot.limit_chaser.chase_entry.assert_not_awaited()
        self.assertEqual(bot.position_manager.get_active_position_count("oo_test"), 0)

    async def test_unsent_entry_does_not_leave_a_pending_position(self):
        bot = await self.entry_bot()
        bot.limit_chaser.chase_entry = AsyncMock(side_effect=ValueError("no valid first limit"))

        await bot._evaluate_entry()

        self.assertEqual(bot.position_manager.get_active_position_count("oo_test"), 0)

    async def test_unfilled_entry_places_no_protection(self):
        bot = await self.entry_bot()
        bot.limit_chaser.chase_entry = AsyncMock(
            return_value=ChaseResult(False, None, 0, None, "Cancelled", "not filled")
        )

        await bot._evaluate_entry()

        bot.broker_exits.place_protective_exits.assert_not_called()

    async def test_max_open_positions_blocks_entry(self):
        bot = await self.entry_bot()
        self.create_open_position(bot, signed_entry_price=2.0)

        await bot._evaluate_entry()

        bot.scheduler.can_attempt_entry.assert_not_called()


class TestPositionMonitoring(OptionOmegaBotTestCase):

    async def test_protection_is_placed_for_open_position_without_working_orders(self):
        bot = await self.entry_bot()
        position = self.create_open_position(bot, signed_entry_price=2.0)

        await bot._evaluate_positions()

        exits = bot.broker_exits.place_protective_exits.call_args.kwargs
        self.assertEqual((exits["position_id"], exits["entry_price"], exits["filled_quantity"]),
                         (position.position_id, 2.0, 1))

    async def test_protection_is_not_duplicated(self):
        bot = await self.entry_bot()
        position = self.create_open_position(bot, signed_entry_price=2.0)
        working = [{"role": "takeprofit", "status": "Submitted"}, {"role": "stoploss", "status": "PreSubmitted"}]

        with patch.object(bot.position_manager, "get_orders_for_position", return_value=working):
            await bot._ensure_protection(position)

        bot.broker_exits.place_protective_exits.assert_not_called()

    async def test_protection_failure_halts_entries(self):
        bot = await self.entry_bot()
        position = self.create_open_position(bot, signed_entry_price=2.0)
        bot.broker_exits.place_protective_exits.side_effect = ValueError("infeasible stop")

        await bot._ensure_protection(position)

        self.assertTrue(bot._protection_failed)
        bot._evaluate_entry = AsyncMock()
        await bot._run_cycle()
        bot._evaluate_entry.assert_not_awaited()

    async def test_protection_rejection_of_another_bot_is_ignored(self):
        bot = await self.make_bot()
        bot._on_protection_rejected("p1", "strategy_demo:p1:stoploss", 201, "rejected")
        self.assertFalse(bot._protection_failed)
        bot._on_protection_rejected("p2", "oo_test:p2:stoploss", 201, "rejected")
        self.assertTrue(bot._protection_failed)

    async def test_deadline_closes_the_position_with_the_soft_exit_chaser(self):
        bot = await self.entry_bot()
        position = self.create_open_position(bot, signed_entry_price=2.0)
        bot.position_monitor = MagicMock(
            should_close_for_deadline=MagicMock(return_value=(True, "inside deadline window")),
            execute_managed_exit=AsyncMock(return_value=True),
        )
        bot._sample_combo = AsyncMock(return_value=(1.50, 1.45, 1.55, "OK"))

        await bot._evaluate_positions()

        args = bot.position_monitor.execute_managed_exit.call_args.args
        self.assertEqual(args[1].position_id, position.position_id)
        self.assertEqual(sorted((l.conId, l.action) for l in args[2].comboLegs), [(11, "SELL"), (22, "BUY")])
        self.assertEqual((args[3], args[4]), (1.50, 1.45))
        self.assertIn("deadline", args[5])
        bot.broker_exits.place_protective_exits.assert_not_called()

    async def test_deadline_close_without_quote_is_postponed(self):
        bot = await self.entry_bot()
        self.create_open_position(bot, signed_entry_price=2.0)
        bot.position_monitor = MagicMock(
            should_close_for_deadline=MagicMock(return_value=(True, "inside deadline window")),
            execute_managed_exit=AsyncMock(return_value=True),
        )
        bot._sample_combo = AsyncMock(return_value=(None, None, None, "Missing bid"))

        await bot._evaluate_positions()

        bot.position_monitor.execute_managed_exit.assert_not_awaited()

    async def test_unfilled_exit_returns_to_open_and_partial_exit_needs_reconciliation(self):
        bot = await self.entry_bot()
        position = self.create_open_position(bot, signed_entry_price=2.0)

        bot.position_manager.update_position_status(position.position_id, "EXIT_WORKING")
        bot._after_failed_exit(position)
        self.assertEqual(bot.position_manager.get_position(position.position_id).status, "OPEN")

        bot.position_manager.update_position_status(position.position_id, "EXIT_WORKING")
        with patch.object(
            bot.position_manager, "get_orders_for_position",
            return_value=[{"role": "close", "filled_quantity": 1}],
        ):
            bot._after_failed_exit(position)
        self.assertEqual(bot.position_manager.get_position(position.position_id).status, "NEEDS_RECONCILIATION")


if __name__ == "__main__":
    unittest.main()
