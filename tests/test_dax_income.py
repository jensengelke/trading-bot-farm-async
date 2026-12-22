"""
Unit tests for the DAX Income bot: strategy rules (pure functions) and the Telegram / order flow.

IB is simulated like in test_order_service.py: a real ``IB`` object is used for its events only
and ``placeOrder`` is mocked, so no gateway and no Telegram access is needed.
"""

import logging
import os
import tempfile
import unittest
from datetime import date, datetime
from unittest.mock import AsyncMock, MagicMock, patch

from ib_async import IB, Contract, OrderStatus, Trade

from bots.dax_income.bot import Bot, Proposal
from bots.dax_income.config import DaxIncomeConfig
from bots.dax_income.logic import (
    Candidate,
    EntryCheck,
    Hedge,
    contracts_for_nav,
    friday_expirations,
    hedge_strikes,
    is_hedge_legs,
    nearest_expiry,
    round_to_tick,
    score_candidates,
    strike_points,
    trade_string,
    vix_alarm,
)
from framework.daily_closes import DailyCloseSeries
from framework.market_data_service import QuoteSnapshot
from framework.order_service import OrderService, ROLE_OPEN, ROLE_TAKE_PROFIT
from framework.position_manager import PositionManager

CHAT_ID = "456"


def cand(expiry, short, credit=12.0, width=1.0, oi=None) -> Candidate:
    return Candidate(expiry=expiry, short_strike=short, long_strike=short - 250, credit=credit,
                     bid_ask_width=width, open_interest=oi)


class TestRules(unittest.TestCase):
    def test_friday_expirations_need_seven_days(self):
        # Tuesday 2026-12-22: Friday 12-25 is only 3 days away
        fridays = friday_expirations(date(2026, 12, 22), min_dte=7, max_weeks=4)
        self.assertEqual(fridays, [date(2027, 1, 1), date(2027, 1, 8), date(2027, 1, 15), date(2027, 1, 22)])

    def test_next_friday_allowed_when_seven_days_away(self):
        # Friday 2026-12-18: next Friday 12-25 is exactly 7 days away, today (0 days) is not
        fridays = friday_expirations(date(2026, 12, 18), min_dte=7, max_weeks=4)
        self.assertEqual(fridays[0], date(2026, 12, 25))
        self.assertEqual(len(fridays), 4)

    def test_strike_points(self):
        self.assertEqual(strike_points(24500), 3)   # divisible by 250
        self.assertEqual(strike_points(24450), 1)   # only by 50
        self.assertEqual(strike_points(24475), 0)

    def test_score_term_points_and_ranking(self):
        a = cand("20270108", 24500)   # shortest: term 3, strike 3 -> 6
        b = cand("20270115", 24500)   # term 2, strike 3 -> 5
        c = cand("20270122", 24450)   # longest: term 1, strike 1 -> 2
        ranked = score_candidates([c, b, a], min_credit=11.6, max_candidates=5)
        self.assertEqual([x.score for x in ranked], [6, 5, 2])
        self.assertEqual((a.term_points, a.strike_points), (3, 3))
        self.assertEqual((c.term_points, c.strike_points), (1, 1))

    def test_open_tranche_on_the_same_expiry_costs_one_point_each(self):
        a = cand("20270108", 24500)   # term 2, strike 3 = 5, two open tranches here -> 3
        b = cand("20270115", 24500)   # term 1, strike 3 = 4, none open -> 4
        ranked = score_candidates([a, b], 11.6, 5, open_expiries=["20270108", "20270108", "20270122"])
        self.assertEqual([x.score for x in ranked], [4, 3])
        self.assertEqual(ranked[0], b)
        self.assertEqual((a.same_expiry_points, b.same_expiry_points), (-2, 0))

    def test_term_points_count_expiries_below_min_credit_too(self):
        cheap = cand("20270108", 24500, credit=9.0)
        ok = cand("20270115", 24500, credit=12.0)
        ranked = score_candidates([cheap, ok], min_credit=11.6, max_candidates=5)
        self.assertEqual(ranked, [ok])
        self.assertEqual(ok.term_points, 1)   # the shorter expiry still takes the top term points

    def test_no_candidate_reaches_min_credit(self):
        self.assertEqual(score_candidates([cand("20270108", 24500, credit=11.5)], 11.6, 5), [])
        self.assertEqual(score_candidates([cand("20270108", 24500, credit=None)], 11.6, 5), [])

    def test_ties_prefer_smaller_width_then_open_interest(self):
        wide = cand("20270108", 24500, width=2.0, oi=900)
        tight = cand("20270108", 24750, width=1.0, oi=10)   # same score: both strikes divisible by 250
        ranked = score_candidates([wide, tight], 11.6, 5)
        self.assertEqual(ranked[0], tight)
        deep = cand("20270108", 25000, width=1.0, oi=500)
        shallow = cand("20270108", 24500, width=1.0, oi=100)
        ranked = score_candidates([shallow, deep], 11.6, 5)
        self.assertEqual(ranked[0], deep)

    def test_max_candidates(self):
        many = [cand("20270108", 24500 + 250 * i) for i in range(8)]
        self.assertEqual(len(score_candidates(many, 11.6, 5)), 5)

    def test_contracts_for_nav(self):
        self.assertEqual(contracts_for_nav(105_432.5, 25_000), 4)
        self.assertEqual(contracts_for_nav(24_999.0, 25_000), 0)

    def test_hedge_strikes_round_down_to_step(self):
        atm, short, long = hedge_strikes(26030.8, 50, 5.0, 8.0)
        self.assertEqual(atm, 26000.0)
        self.assertEqual(short, 24700.0)   # 5 % below = 24729.26
        self.assertEqual(long, 23900.0)    # 8 % below = 23948.34

    def test_nearest_expiry_to_30_dte(self):
        today = date(2026, 12, 22)
        fridays = [date(2027, 1, 15), date(2027, 1, 22), date(2027, 1, 29)]   # 24, 31, 38 days
        self.assertEqual(nearest_expiry(fridays, today, 30), date(2027, 1, 22))
        self.assertIsNone(nearest_expiry([], today, 30))

    def test_round_to_tick(self):
        self.assertEqual(round_to_tick(11.64, 0.1), 11.6)
        self.assertEqual(round_to_tick(11.66, 0.1), 11.7)

    def test_vix_alarm_needs_strictly_above(self):
        self.assertTrue(vix_alarm(21.0, 20.5))
        self.assertFalse(vix_alarm(20.5, 20.5))
        self.assertFalse(vix_alarm(19.0, 20.5))

    def test_trade_string_uses_the_tool_syntax(self):
        legs = [(True, "20270122", 24400.0, 3, 72.1), (False, "20270122", 24150.0, 3, 59.0)]
        self.assertEqual(trade_string("DAX", legs), "DAX:-270122P24400x3@72.1,270122P24150x3@59")
        self.assertEqual(trade_string("DAX", [(False, "20270122", 24150.0, 1, 187.20000000000002)]),
                         "DAX:270122P24150x1@187.2")
        self.assertIsNone(trade_string("DAX", [(True, "20270122", 24400.0, 3, None)]))

    def test_hedge_has_three_legs(self):
        self.assertTrue(is_hedge_legs([{}, {}, {}]))
        self.assertFalse(is_hedge_legs([{}, {}]))

    def test_entry_check_needs_every_row(self):
        self.assertTrue(EntryCheck([("a", True), ("b", True)]).ok)
        check = EntryCheck([("a", True), ("b", False)])
        self.assertFalse(check.ok)
        self.assertEqual(check.failures, ["b"])
        self.assertFalse(EntryCheck().ok)


class TestConfig(unittest.TestCase):
    def test_defaults_follow_the_spec(self):
        cfg = DaxIncomeConfig(type="dax_income")
        self.assertEqual((cfg.delta_min, cfg.delta_max, cfg.wing_width, cfg.min_credit), (0.095, 0.11, 250.0, 11.60))
        self.assertEqual((cfg.max_tranches, cfg.nav_per_contract, cfg.accept_valid_seconds), (4, 25000.0, 300.0))

    def test_rejects_bad_time_and_unknown_keys(self):
        with self.assertRaises(ValueError):
            DaxIncomeConfig(type="dax_income", proposal_time="25:00")
        with self.assertRaises(ValueError):
            DaxIncomeConfig(type="dax_income", unknown=1)

    def test_main_config_is_valid(self):
        import yaml
        with open("config/main/dax_income.yaml", encoding="utf-8") as f:
            cfg = DaxIncomeConfig(**yaml.safe_load(f))
        self.assertEqual(cfg.connection, "dax_strategy")


class BotTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        logger = logging.getLogger("test_dax_income")
        self.pm = PositionManager(os.path.join(self.tmp.name, "positions.db"), logger)
        self.service = OrderService(self.pm, logger)
        self.ib = IB()
        self.next_order_id = 100

        def fake_place_order(contract, order):
            order.orderId = self.next_order_id
            self.next_order_id += 1
            trade = Trade(contract, order, OrderStatus(orderId=order.orderId, status="PendingSubmit"))
            self.ib.wrapper.trades[order.orderId] = trade
            return trade

        self.ib.placeOrder = MagicMock(side_effect=fake_place_order)
        self.ib.cancelOrder = MagicMock()
        self.ib.isConnected = MagicMock(return_value=True)
        self.service.attach(self.ib)

        sys_config = MagicMock()
        sys_config.get.side_effect = lambda k, d=None: {
            "telegram.connections.dax_strategy": {"token": "123:ABC", "chat_id": CHAT_ID},
            "connection.selected_account": "U1",
        }.get(k, d)
        with patch("framework.bot_base.get_bot_logger") as mock_logger:
            mock_logger.return_value = MagicMock()
            self.bot = Bot("dax_income", {"type": "dax_income", "connection": "dax_strategy"}, sys_config, MagicMock())
        self.bot._order_service = self.service
        self.bot.ib = self.ib
        self.bot.market_data = MagicMock()
        tg = self.bot.telegram_client
        tg.send_message = AsyncMock(return_value=True)
        tg.send_message_with_id = AsyncMock(return_value=77)
        tg.edit_message_text = AsyncMock(return_value=True)
        tg.answer_callback_query = AsyncMock(return_value=True)
        self.tg = tg

    def tearDown(self):
        self.tmp.cleanup()

    # -- helpers -----------------------------------------------------------

    @staticmethod
    def option(con_id, strike, expiry="20270108") -> Contract:
        return Contract(conId=con_id, secType="OPT", symbol="DAX", strike=float(strike),
                        right="P", lastTradeDateOrContractMonth=expiry)

    def tranche_proposal(self, credit=11.7, age=0.0) -> Proposal:
        candidate = Candidate(
            expiry="20270108", short_strike=24500, long_strike=24250, credit=credit, short_delta=-0.1,
            short_contract=self.option(11, 24500), long_contract=self.option(12, 24250),
            term_points=3, strike_points=3,
        )
        proposal = Proposal(
            kind="tranche", day=datetime.now(self.bot._tz).date(), quantity=4, spot=26000.0,
            net_liquidation=105_000.0, check=EntryCheck([("VDAX 18 < 30", True)]), candidates=[candidate],
        )
        proposal.refreshed_at = asyncio_time() - age
        self.bot._proposals[77] = proposal
        return proposal

    def hedge_proposal(self) -> Proposal:
        hedge = Hedge(
            expiry="20270122", atm_strike=26000, short_strike=24700, long_strike=23900,
            contracts=[self.option(21, 26000, "20270122"), self.option(22, 24700, "20270122"),
                       self.option(23, 23900, "20270122")],
            debit=48.3,
        )
        proposal = Proposal(kind="hedge", day=datetime.now(self.bot._tz).date(), quantity=1, spot=26000.0,
                            hedge=hedge, tranche_contracts=4)
        proposal.refreshed_at = asyncio_time()
        self.bot._proposals[77] = proposal
        return proposal

    def tap(self, data, sender=CHAT_ID, chat=CHAT_ID, message_id=77):
        return {"id": "q1", "from": {"id": int(sender)}, "data": data,
                "message": {"message_id": message_id, "chat": {"id": int(chat)}}}

    def create_open_tranche(self, filled=True):
        legs = [
            self.bot._leg("short_put", self.option(11, 24500), 1, "SELL"),
            self.bot._leg("long_put", self.option(12, 24250), 1, "BUY"),
        ]
        position, trade = self.bot._place_open(legs, 4, -11.7)
        if filled:
            position = self.pm.get_position(position.position_id)
            position.status = "OPEN"
            position.signed_entry_price = -11.7
            self.pm.update_position(position)
        return position


def asyncio_time() -> float:
    import asyncio
    return asyncio.get_running_loop().time()


class TestButtons(BotTestCase):
    async def test_foreign_sender_or_chat_is_ignored(self):
        self.tranche_proposal()
        await self.bot._handle_callback(self.tap("accept:1", sender="999"))
        await self.bot._handle_callback(self.tap("accept:1", chat="999"))
        self.tg.answer_callback_query.assert_not_called()
        self.tg.edit_message_text.assert_not_called()
        self.ib.placeOrder.assert_not_called()

    async def test_unknown_message_is_outdated(self):
        await self.bot._handle_callback(self.tap("accept:1", message_id=5))
        self.tg.answer_callback_query.assert_awaited_once_with("q1", "Outdated proposal")
        self.ib.placeOrder.assert_not_called()

    async def test_accept_after_300_seconds_needs_refresh(self):
        proposal = self.tranche_proposal(age=301.0)
        await self.bot._handle_callback(self.tap("accept:1"))
        self.tg.answer_callback_query.assert_awaited_once_with("q1", "Expired, press Refresh", show_alert=True)
        self.ib.placeOrder.assert_not_called()
        self.assertFalse(proposal.used)

    async def test_accept_places_credit_order_at_mid(self):
        proposal = self.tranche_proposal()
        self.bot._requote = AsyncMock()   # prices stay as prepared (credit 11.7)
        await self.bot._handle_callback(self.tap("accept:1"))

        order = self.ib.placeOrder.call_args.args[1]
        contract = self.ib.placeOrder.call_args.args[0]
        self.assertEqual((order.action, order.orderType, order.totalQuantity, order.tif), ("BUY", "LMT", 4, "DAY"))
        self.assertAlmostEqual(float(order.lmtPrice), -11.7)
        self.assertEqual(contract.secType, "BAG")
        self.assertEqual([(l.conId, l.action, l.ratio) for l in contract.comboLegs], [(11, "SELL", 1), (12, "BUY", 1)])
        self.assertTrue(proposal.used)
        positions = self.pm.get_open_positions("dax_income")
        self.assertEqual(len(positions), 1)
        self.assertEqual(positions[0].status, "ENTRY_PENDING")
        self.assertEqual(self.pm.get_orders_for_position(positions[0].position_id)[0]["role"], ROLE_OPEN)
        # buttons are removed after the decision
        self.assertIsNone(self.tg.edit_message_text.await_args.kwargs.get("reply_markup"))

    async def test_accept_below_minimum_credit_places_no_order(self):
        proposal = self.tranche_proposal(credit=11.0)
        self.bot._requote = AsyncMock()
        await self.bot._handle_callback(self.tap("accept:1"))
        self.ib.placeOrder.assert_not_called()
        self.assertFalse(proposal.used)
        self.assertIsNotNone(self.tg.edit_message_text.await_args.kwargs.get("reply_markup"))
        self.assertIn("below the minimum", self.tg.edit_message_text.await_args.args[1])

    async def test_a_used_proposal_cannot_be_accepted_twice(self):
        self.tranche_proposal()
        self.bot._requote = AsyncMock()
        await self.bot._handle_callback(self.tap("accept:1"))
        await self.bot._handle_callback(self.tap("accept:1"))
        self.assertEqual(self.ib.placeOrder.call_count, 1)

    async def test_reject_ends_the_proposal(self):
        proposal = self.tranche_proposal()
        await self.bot._handle_callback(self.tap("reject"))
        self.assertTrue(proposal.used)
        self.ib.placeOrder.assert_not_called()

    async def test_refresh_requotes_and_keeps_buttons(self):
        proposal = self.tranche_proposal(age=250.0)
        self.bot._requote = AsyncMock()
        await self.bot._handle_callback(self.tap("refresh"))
        self.bot._requote.assert_awaited_once_with(proposal.candidates)
        self.assertLess(asyncio_time() - proposal.refreshed_at, 5.0)
        self.assertIsNotNone(self.tg.edit_message_text.await_args.kwargs.get("reply_markup"))

    async def test_accept_hedge_places_butterfly_debit_order(self):
        self.hedge_proposal()
        self.bot._requote_hedge = AsyncMock()
        await self.bot._handle_callback(self.tap("accept:1"))
        order = self.ib.placeOrder.call_args.args[1]
        contract = self.ib.placeOrder.call_args.args[0]
        self.assertEqual((order.action, order.totalQuantity, order.tif), ("BUY", 1, "DAY"))
        self.assertAlmostEqual(float(order.lmtPrice), 48.3)
        self.assertEqual([(l.conId, l.action, l.ratio) for l in contract.comboLegs],
                         [(21, "BUY", 1), (22, "SELL", 2), (23, "BUY", 1)])
        self.assertEqual(len(self.bot._exposed_hedges()), 1)


class TestFollowUp(BotTestCase):
    async def test_take_profit_is_placed_once_after_the_fill(self):
        self.create_open_tranche(filled=False)
        await self.bot._ensure_take_profits()
        self.assertEqual(self.ib.placeOrder.call_count, 1)   # only the opening order, not filled yet

        self.create_open_tranche(filled=True)
        self.ib.placeOrder.reset_mock()
        await self.bot._ensure_take_profits()
        order = self.ib.placeOrder.call_args.args[1]
        self.assertEqual((order.action, order.orderType, order.tif, order.totalQuantity), ("SELL", "LMT", "GTC", 4))
        self.assertAlmostEqual(float(order.lmtPrice), -1.0)

        self.ib.placeOrder.reset_mock()
        await self.bot._ensure_take_profits()
        self.ib.placeOrder.assert_not_called()
        roles = [o["role"] for p in self.pm.get_open_positions("dax_income")
                 for o in self.pm.get_orders_for_position(p.position_id)]
        self.assertEqual(roles.count(ROLE_TAKE_PROFIT), 1)

    async def test_fill_and_lapsed_orders_are_reported_once(self):
        filled = self.create_open_tranche(filled=True)
        self.bot._pending[filled.position_id] = "Tranche A"
        lapsed = self.create_open_tranche(filled=False)
        position = self.pm.get_position(lapsed.position_id)
        position.status = "CANCELLED"
        self.pm.update_position(position)
        # IB reports a lapsed DAY order as Cancelled; an order still working is not reported
        trade = next(t for t in self.ib.wrapper.trades.values() if t.order.orderRef == position.opening_order_ref)
        trade.orderStatus.status = "Cancelled"
        self.bot._pending[lapsed.position_id] = "Tranche B"

        await self.bot._check_pending()
        texts = [c.args[0] for c in self.tg.send_message.await_args_list]
        self.assertEqual(len(texts), 2)
        self.assertTrue(any("Filled" in t and "Tranche A" in t for t in texts))
        self.assertTrue(any("Not filled" in t and "Tranche B" in t for t in texts))
        self.tg.send_message.reset_mock()
        await self.bot._check_pending()
        self.tg.send_message.assert_not_called()


class TestAlarmAndProposal(BotTestCase):
    def series(self, last_day: date, close: float) -> DailyCloseSeries:
        return DailyCloseSeries([last_day], [close])

    def evening(self) -> datetime:
        return datetime(2026, 12, 22, 22, 45, tzinfo=self.bot._tz)

    async def test_alarm_message_when_vix9d_closes_above_vix(self):
        self.create_open_tranche()
        today = self.evening().date()
        closes = {"VIX": self.series(today, 20.0), "VIX9D": self.series(today, 22.0)}
        self.bot._closes = AsyncMock(side_effect=lambda name, d: closes[name])
        await self.bot._check_vix_alarm(self.evening())
        self.tg.send_message.assert_awaited_once()
        self.assertIn("close all your open positions at tomorrow's open", self.tg.send_message.await_args.args[0])
        # once per day
        await self.bot._check_vix_alarm(self.evening())
        self.tg.send_message.assert_awaited_once()

    async def test_no_alarm_when_vix9d_is_below_or_before_the_alarm_time_or_without_positions(self):
        today = self.evening().date()
        self.bot._closes = AsyncMock(side_effect=lambda name, d: self.series(today, 20.0 if name == "VIX" else 18.0))
        self.create_open_tranche()
        await self.bot._check_vix_alarm(self.evening())
        await self.bot._check_vix_alarm(datetime(2026, 12, 23, 21, 0, tzinfo=self.bot._tz))
        self.tg.send_message.assert_not_called()

        self.bot._alarm_day = None
        self.bot._closes = AsyncMock(side_effect=lambda name, d: self.series(today, 20.0 if name == "VIX" else 22.0))
        for position in self.pm.get_open_positions("dax_income"):
            self.pm.update_position_status(position.position_id, "CLOSED")
        await self.bot._check_vix_alarm(self.evening())
        self.tg.send_message.assert_not_called()

    async def test_no_alarm_on_a_day_without_vix_close(self):
        self.create_open_tranche()
        today = self.evening().date()
        stale = date(2026, 12, 18)
        self.bot._closes = AsyncMock(side_effect=lambda name, d: self.series(stale, 20.0 if name == "VIX" else 22.0))
        await self.bot._check_vix_alarm(self.evening())
        self.tg.send_message.assert_not_called()
        self.assertEqual(self.bot._alarm_day, today)

    async def test_failed_conditions_send_nothing_and_are_not_repeated(self):
        now = datetime(2026, 12, 22, 10, 5, tzinfo=self.bot._tz)
        self.bot._check_entry = AsyncMock(return_value=EntryCheck([("RSI 75 between 30 and 70", False)]))
        await self.bot._propose_tranche(now)
        self.tg.send_message_with_id.assert_not_called()
        self.assertEqual(self.bot._proposal_day, now.date())

    async def test_proposal_is_sent_with_buttons_and_stored(self):
        now = datetime(2026, 12, 22, 10, 5, tzinfo=self.bot._tz)
        candidate = Candidate(expiry="20270108", short_strike=24500, long_strike=24250, credit=11.7,
                              short_delta=-0.1, term_points=3, strike_points=3)
        self.bot._check_entry = AsyncMock(return_value=EntryCheck([("VDAX 18.00 < 30", True)]))
        self.bot._net_liquidation = AsyncMock(return_value=105_000.0)
        self.bot._index_level = AsyncMock(return_value=26000.0)
        self.bot._find_candidates = AsyncMock(return_value=[candidate])
        await self.bot._propose_tranche(now)

        self.tg.send_message_with_id.assert_awaited_once()
        text = self.tg.send_message_with_id.await_args.args[0]
        keyboard = self.tg.send_message_with_id.await_args.kwargs["reply_markup"]["inline_keyboard"]
        self.assertIn("20270108 P 24500/24250", text)
        self.assertIn("Contracts: 4", text)
        self.assertEqual([b["callback_data"] for b in keyboard[0]], ["accept:1"])
        self.assertEqual([b["callback_data"] for b in keyboard[1]], ["refresh", "reject"])
        self.assertEqual(self.bot._proposals[77].quantity, 4)

    async def test_no_contract_fits_net_liquidation(self):
        now = datetime(2026, 12, 22, 10, 5, tzinfo=self.bot._tz)
        self.bot._check_entry = AsyncMock(return_value=EntryCheck([("ok", True)]))
        self.bot._net_liquidation = AsyncMock(return_value=10_000.0)
        await self.bot._propose_tranche(now)
        self.tg.send_message_with_id.assert_not_called()
        self.tg.send_message.assert_awaited_once()

    async def test_only_one_tranche_per_day(self):
        self.create_open_tranche()
        now = datetime.now(self.bot._tz)
        self.bot._check_entry = AsyncMock()
        await self.bot._propose_tranche(now)
        self.bot._check_entry.assert_not_called()

    async def test_hedge_is_proposed_only_for_an_open_tranche_without_hedge(self):
        now = datetime(2026, 12, 22, 10, 5, tzinfo=self.bot._tz)
        hedge = Hedge("20270122", 26000, 24700, 23900, debit=48.3)
        self.bot._index_level = AsyncMock(return_value=26000.0)
        self.bot._find_hedge = AsyncMock(return_value=hedge)

        await self.bot._propose_hedge(now)                       # no tranche yet
        self.tg.send_message_with_id.assert_not_called()

        self.create_open_tranche(filled=False)                   # not filled yet
        await self.bot._propose_hedge(now)
        self.tg.send_message_with_id.assert_not_called()

        self.create_open_tranche(filled=True)
        await self.bot._propose_hedge(now)
        self.tg.send_message_with_id.assert_awaited_once()
        self.assertIn("Put butterfly", self.tg.send_message_with_id.await_args.args[0])


class QuotedBotTestCase(BotTestCase):
    """A bot whose option qualification and quotes are simulated."""

    def setUp(self):
        super().setUp()
        self.max_batch = 0

        async def qualify(expiry, strikes):
            return {k: self.option(int(k), k, expiry) for k in strikes}

        async def snapshots(contracts, need_delta):
            self.max_batch = max(self.max_batch, len(contracts))
            snaps = {}
            for c in contracts:
                mid = (c.strike - 20000) * 0.048          # spreads 250 points apart are worth 12.00
                delta = -(0.10 + (c.strike - 24510) / 10000)
                snaps[c.conId] = QuoteSnapshot(contract=c, bid=mid - 0.5, ask=mid + 0.5, mid=mid, delta=delta,
                                               is_valid=True)
            return snaps, {c.conId: 100.0 for c in contracts}

        self.bot._qualify_puts = qualify
        self.bot._snapshots = snapshots


class TestSearch(QuotedBotTestCase):
    """The delta-band search and the entry conditions, with simulated quotes."""

    async def test_band_search_finds_all_strikes_inside_the_delta_band(self):
        strikes = [23000.0 + 25 * i for i in range(121)]       # 23000 .. 26000 in steps of 25
        found = await self.bot._band_for_expiry("20270108", 26000.0, strikes)

        self.assertEqual([c.short_strike for c in found], [24475, 24500, 24525, 24550, 24575, 24600])
        for c in found:
            self.assertEqual(c.long_strike, c.short_strike - 250)
            self.assertAlmostEqual(c.credit, 12.0)
            self.assertAlmostEqual(c.bid_ask_width, 2.0)
            self.assertLess(c.short_delta, 0)
        self.assertLessEqual(self.max_batch, 40)                # stays far below the market data line limit

    async def test_spread_is_skipped_when_the_long_strike_is_not_listed(self):
        strikes = [k for k in (23000.0 + 25 * i for i in range(121)) if k != 24250.0]
        found = await self.bot._band_for_expiry("20270108", 26000.0, strikes)
        self.assertNotIn(24500, [c.short_strike for c in found])
        self.assertIn(24475, [c.short_strike for c in found])

    async def test_no_candidates_when_no_strike_has_a_delta(self):
        async def no_delta(contracts, need_delta):
            return {c.conId: QuoteSnapshot(contract=c) for c in contracts}, {}
        self.bot._snapshots = no_delta
        self.assertEqual(await self.bot._band_for_expiry("20270108", 26000.0, [24500.0, 24600.0]), [])

    async def test_entry_conditions(self):
        today = date(2026, 12, 22)
        series = {
            "DAX": DailyCloseSeries([today], [26000.0]),
            "VIX": DailyCloseSeries([today], [16.0]),
            "VIX9D": DailyCloseSeries([today], [15.0]),
        }
        self.bot._closes = AsyncMock(side_effect=lambda name, d: series[name])
        self.bot._index_level = AsyncMock(return_value=18.0)
        with patch("bots.dax_income.bot.rsi", return_value=55.0), \
                patch("bots.dax_income.bot.ema", side_effect=lambda values, period: 26000.0 if period == 50 else 25000.0):
            check = await self.bot._check_entry(today, open_tranches=1)
            self.assertTrue(check.ok, check.failures)
            self.assertEqual(len(check.rows), 5)

            self.assertFalse((await self.bot._check_entry(today, open_tranches=4)).ok)
            self.bot._index_level = AsyncMock(return_value=31.0)
            self.assertFalse((await self.bot._check_entry(today, open_tranches=1)).ok)
            self.bot._index_level = AsyncMock(return_value=18.0)
            series["VIX9D"] = DailyCloseSeries([today], [17.0])
            self.assertFalse((await self.bot._check_entry(today, open_tranches=1)).ok)

        with patch("bots.dax_income.bot.rsi", return_value=72.0), \
                patch("bots.dax_income.bot.ema", side_effect=lambda values, period: 26000.0 if period == 50 else 25000.0):
            series["VIX9D"] = DailyCloseSeries([today], [15.0])
            self.assertFalse((await self.bot._check_entry(today, open_tranches=1)).ok)

        with patch("bots.dax_income.bot.rsi", return_value=55.0), \
                patch("bots.dax_income.bot.ema", side_effect=lambda values, period: 24000.0 if period == 50 else 25000.0):
            self.assertFalse((await self.bot._check_entry(today, open_tranches=1)).ok)

        with patch("bots.dax_income.bot.rsi", return_value=None):
            self.assertIsNone(await self.bot._check_entry(today, open_tranches=1))


class TestOrchestration(QuotedBotTestCase):
    async def test_candidates_are_searched_only_in_listed_fridays_at_least_7_days_out(self):
        chain = MagicMock(strikes={24500.0}, expirations={"20261225", "20261230", "20270101", "20270108", "20270115"})
        self.bot._get_chain = AsyncMock(return_value=chain)
        asked = []

        async def band(expiry, spot, strikes):
            asked.append(expiry)
            return [cand(expiry, 24500)]
        self.bot._band_for_expiry = band
        ranked = await self.bot._find_candidates(date(2026, 12, 22), 26000.0)
        self.assertEqual(asked, ["20270101", "20270108", "20270115"])   # no 12-25 (3 days), no Wednesday 12-30
        self.assertEqual(ranked[0].expiry, "20270101")                   # shortest expiry scores highest

    async def test_hedge_butterfly_uses_the_friday_nearest_to_30_dte(self):
        strikes = {float(k) for k in range(23000, 27001, 50)}
        chain = MagicMock(strikes=strikes, expirations={"20270115", "20270122", "20270129", "20270121"})
        self.bot._get_chain = AsyncMock(return_value=chain)
        hedge = await self.bot._find_hedge(date(2026, 12, 22), 26030.8)
        self.assertEqual((hedge.expiry, hedge.atm_strike, hedge.short_strike, hedge.long_strike),
                         ("20270122", 26000.0, 24700.0, 23900.0))
        self.assertAlmostEqual(hedge.debit, 24.0)          # 288.0 - 2 * 225.6 + 187.2

    async def test_proposal_shows_the_copyable_trade_string_after_pricing(self):
        proposal = self.tranche_proposal()
        self.assertNotIn("<code>", self.bot._render(proposal))          # not priced yet
        await self.bot._requote(proposal.candidates)                      # mids 216 and 204
        self.assertIn("<code>DAX:-270108P24500x4@216,270108P24250x4@204</code>", self.bot._render(proposal))

    async def test_hedge_proposal_shows_the_copyable_trade_string(self):
        proposal = self.hedge_proposal()
        await self.bot._requote_hedge(proposal.hedge)
        self.assertIn("<code>DAX:270122P26000x1@288,-270122P24700x2@225.6,270122P23900x1@187.2</code>",
                      self.bot._render(proposal))

    async def test_polling_confirms_old_updates_and_dispatches_taps(self):
        calls = []
        taps = {"id": "q", "data": "refresh"}

        async def get_updates(offset=None, poll_timeout=30, allowed_updates=None):
            calls.append(offset)
            if len(calls) == 1:
                return [{"update_id": 5, "callback_query": {"id": "old"}}]
            if len(calls) == 2:
                return [{"update_id": 6, "callback_query": taps}, {"update_id": 7, "message": {}}]
            self.bot._running = False
            return []
        self.tg.get_updates = get_updates
        self.bot._handle_callback = AsyncMock()
        self.bot._running = True
        await self.bot._poll_loop()
        self.assertEqual(calls, [None, 6, 8])
        self.bot._handle_callback.assert_awaited_once_with(taps)   # the tap from before the start is dropped


if __name__ == "__main__":
    unittest.main()
