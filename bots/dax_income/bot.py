"""
DAX Income bot.

Put credit spread income strategy on the DAX (spec: docs/DAX_Income_strategy.md, last section
wins). The bot only acts after the user confirms by Telegram button:

- Once a day (from ``proposal_time``) it checks the entry conditions and sends ranked spread
  candidates with the buttons Accept N, Refresh and Reject.
- Accept places a limit order at the mid price (DAY, no chasing) through ``OrderService``. Once
  the tranche is filled the bot places the GTC take profit by itself.
- With an open tranche and no hedge it proposes the put butterfly hedge the same way.
- In the evening it sends an alarm message when VIX9D closed above VIX.

Exits (VIX alarm exit, hedge dissolve, roll) are not automated: the alarm is a message only.
"""

import asyncio
import math
from dataclasses import dataclass, field
from datetime import date, datetime, time as dtime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import pytz
from ib_async import ComboLeg, Contract, Index, LimitOrder, Option

from framework.account_service import fetch_account_summary
from framework.bot_base import BotBase
from framework.daily_closes import DailyCloseSeries, fetch_daily_closes
from framework.decorators import trace_all_methods
from framework.indicators import ema, rsi
from framework.market_data_service import MarketDataService, QuoteSnapshot
from framework.order_service import ROLE_OPEN, ROLE_TAKE_PROFIT
from framework.telegram_client import TelegramClient, get_telegram_client
from bots.dax_income.config import DaxIncomeConfig
from bots.dax_income.formatters import (
    format_alarm,
    format_hedge_proposal,
    format_position_line,
    format_tranche_proposal,
)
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
    vix_alarm,
)

# Coarse strike grid used to find the delta band, and the search range below the index
COARSE_STRIKE_STEP = 100.0
SEARCH_LOW_FACTOR = 0.85
SEARCH_HIGH_FACTOR = 0.99
QUOTE_TIMEOUT_SECONDS = 6.0
INDEX_LEVEL_TIMEOUT_SECONDS = 5.0
POLL_ERROR_BACKOFF_SECONDS = 5.0
POLL_TIMEOUT_SECONDS_ON_START = 0


@dataclass
class Proposal:
    """What a Telegram message offers. Held in memory, keyed by the message id."""
    kind: str                                  # "tranche" or "hedge"
    day: date
    quantity: int
    spot: Optional[float] = None
    net_liquidation: Optional[float] = None
    check: Optional[EntryCheck] = None
    candidates: List[Candidate] = field(default_factory=list)
    hedge: Optional[Hedge] = None
    tranche_contracts: int = 0
    refreshed_at: float = 0.0
    used: bool = False


@trace_all_methods
class Bot(BotBase):
    """DAX Income bot (see module docstring)."""

    def __init__(
        self,
        bot_id: str,
        config: Dict[str, Any],
        system_config: Any,
        ib_connection_manager: Any,
    ):
        super().__init__(bot_id, config, system_config, ib_connection_manager)
        self.validated_config = DaxIncomeConfig(**config)
        self.ib = None
        self.market_data: Optional[MarketDataService] = None
        self._running = False
        self._poll_task: Optional[asyncio.Task] = None
        self._tz = pytz.timezone(self.validated_config.timezone)
        self._indices: Dict[str, Contract] = {}
        self._proposals: Dict[int, Proposal] = {}
        self._update_offset: Optional[int] = None
        # Days already handled (in memory: a restart may repeat a message)
        self._proposal_day: Optional[date] = None
        self._hedge_day: Optional[date] = None
        self._alarm_day: Optional[date] = None
        # position_id -> text of an entry order whose outcome is still to be reported
        self._pending: Dict[str, str] = {}

        self.telegram_client: TelegramClient = get_telegram_client(
            self.system_config,
            connection_name=self.validated_config.connection,
            logger=self.logger,
        )
        self.logger.info(
            f"Initialized DAX Income bot '{self.bot_id}' using Telegram connection "
            f"'{self.validated_config.connection}'"
        )

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def start(self) -> None:
        self.logger.info(f"Starting DAX Income bot: {self.bot_id}")
        self._running = True
        host = self.system_config.get("connection.host")
        port = self.system_config.get("connection.port")
        client_id = self.system_config.get("connection.client_id")
        self.ib = await self.ib_connection_manager.connect(host, port, client_id)
        self.logger.info("Connected to shared IBKR connection")

        self.order_service.attach(self.ib)
        self._set_market_data_type()
        # The market data type is per connection: set it again after a reconnect
        self.ib.connectedEvent += self._set_market_data_type
        self.market_data = MarketDataService(self.ib, self.logger)

        self._poll_task = asyncio.create_task(self._poll_loop())
        while self._running:
            try:
                await self._tick()
            except Exception as e:
                self.logger.error(f"Error in DAX Income cycle: {e}", exc_info=True)
            await asyncio.sleep(self.validated_config.loop_interval_seconds)

    async def stop(self) -> None:
        self.logger.info(f"Stopping DAX Income bot: {self.bot_id}")
        self._running = False
        if self._poll_task:
            self._poll_task.cancel()
            try:
                await self._poll_task
            except (asyncio.CancelledError, Exception):
                pass
        if self.ib:
            try:
                self.ib.connectedEvent -= self._set_market_data_type
                self.order_service.cancel_unprotected_orders(self.ib, self.bot_id)
            except Exception as e:
                self.logger.error(f"Error during shutdown: {e}", exc_info=True)
        self.ib = None
        self.cleanup()

    def _set_market_data_type(self) -> None:
        try:
            self.ib.reqMarketDataType(self.validated_config.market_data_type)
        except Exception as e:
            self.logger.warning(f"Could not set market data type: {e}")

    # ------------------------------------------------------------------
    # Periodic work
    # ------------------------------------------------------------------

    def _now(self) -> datetime:
        return datetime.now(self._tz)

    @staticmethod
    def _hhmm(value: str) -> dtime:
        hour, minute = value.split(":")
        return dtime(int(hour), int(minute))

    async def _tick(self) -> None:
        if not self.ib or not self.ib.isConnected():
            return
        cfg = self.validated_config
        now = self._now()
        today = now.date()

        await self._check_pending()
        await self._ensure_take_profits()
        await self._check_vix_alarm(now)

        if now.weekday() >= 5:
            return
        if not (self._hhmm(cfg.proposal_time) <= now.time() < self._hhmm(cfg.proposal_cutoff)):
            return
        if self._proposal_day != today:
            await self._propose_tranche(now)
        if self._hedge_day != today:
            await self._propose_hedge(now)

    # ------------------------------------------------------------------
    # Positions of this bot
    # ------------------------------------------------------------------

    def _exposed_positions(self) -> list:
        return self.order_service.position_manager.get_open_positions(self.bot_id)

    def _exposed_tranches(self) -> list:
        return [p for p in self._exposed_positions() if not is_hedge_legs(p.legs)]

    def _exposed_hedges(self) -> list:
        return [p for p in self._exposed_positions() if is_hedge_legs(p.legs)]

    def _created_on(self, position: Any, day: date) -> bool:
        created = datetime.fromisoformat(position.created_at).replace(tzinfo=timezone.utc)
        return created.astimezone(self._tz).date() == day

    @staticmethod
    def _position_label(position: Any) -> str:
        legs = position.legs
        if is_hedge_legs(legs):
            strikes = sorted(float(l["strike"]) for l in legs)
            short = next(float(l["strike"]) for l in legs if str(l["action"]).upper() == "SELL")
            return f"{position.expiration} P {strikes[-1]:g}/{short:g}x2/{strikes[0]:g}"
        short = next(float(l["strike"]) for l in legs if str(l["action"]).upper() == "SELL")
        long = next(float(l["strike"]) for l in legs if str(l["action"]).upper() == "BUY")
        return f"{position.expiration} P {short:g}/{long:g}"

    def _position_lines(self) -> List[str]:
        return [
            format_position_line(
                "Hedge" if is_hedge_legs(p.legs) else "Tranche",
                self._position_label(p), p.quantity, p.status, p.signed_entry_price,
            )
            for p in self._exposed_positions()
        ]

    def _tranche_contracts(self) -> int:
        return sum(int(p.quantity) for p in self._exposed_tranches())

    # ------------------------------------------------------------------
    # Market data helpers
    # ------------------------------------------------------------------

    async def _ensure_index(self, name: str) -> Contract:
        cached = self._indices.get(name)
        if cached is not None:
            return cached
        cfg = self.validated_config
        specs = {
            "DAX": (cfg.symbol, cfg.exchange, cfg.currency),
            "VDAX": ("V1X", "EUREX", "EUR"),
            "VIX": ("VIX", "CBOE", "USD"),
            "VIX9D": ("VIX9D", "CBOE", "USD"),
        }
        symbol, exchange, currency = specs[name]
        qualified = await self.ib.qualifyContractsAsync(Index(symbol, exchange, currency))
        contract = qualified[0] if qualified else None
        if not contract or not getattr(contract, "conId", 0):
            raise RuntimeError(f"Could not qualify index {name} ({symbol} {exchange} {currency})")
        self._indices[name] = contract
        return contract

    async def _closes(self, name: str, today: date) -> DailyCloseSeries:
        contract = await self._ensure_index(name)
        return await fetch_daily_closes(self.ib, contract, today)

    async def _index_level(self, name: str, today: date) -> Optional[float]:
        """Current index level (live or delayed); the last closed day if no tick arrives."""
        contract = await self._ensure_index(name)
        ticker = self.market_data.subscribe(contract, generic_tick_list="")
        try:
            waited = 0.0
            while waited < INDEX_LEVEL_TIMEOUT_SECONDS:
                price = ticker.marketPrice()
                if price is not None and not math.isnan(price) and price > 0:
                    return float(price)
                await asyncio.sleep(0.5)
                waited += 0.5
        finally:
            self.market_data.unsubscribe(contract)
        series = await self._closes(name, today)
        return series.last_close

    async def _net_liquidation(self) -> Optional[float]:
        account = self.validated_config.account or self.system_config.get("connection.selected_account", "")
        summary = await fetch_account_summary(self.ib, account, logger=self.logger)
        item = summary.get("NetLiquidation")
        if not item:
            self.logger.error("NetLiquidation is not available")
            return None
        if item.get("currency") != self.validated_config.currency:
            self.logger.error(
                f"NetLiquidation is in {item.get('currency')}, sizing needs {self.validated_config.currency}"
            )
            return None
        return float(item["value"])

    async def _snapshots(
        self, contracts: List[Contract], need_delta: bool
    ) -> Tuple[Dict[int, QuoteSnapshot], Dict[int, Optional[float]]]:
        """Subscribe, wait until every contract has a delta (or a valid mid), return quotes and open interest."""
        for contract in contracts:
            self.market_data.subscribe(contract)
        try:
            waited = 0.0
            while True:
                snaps = {c.conId: self.market_data.get_quote(c) for c in contracts}
                ready = all((s.delta is not None) if need_delta else (s.mid is not None) for s in snaps.values())
                if ready or waited >= QUOTE_TIMEOUT_SECONDS:
                    break
                await asyncio.sleep(0.5)
                waited += 0.5
            open_interest: Dict[int, Optional[float]] = {}
            for c in contracts:
                ticker = self.market_data._tickers.get(c.conId)
                value = getattr(ticker, "putOpenInterest", None) if ticker is not None else None
                open_interest[c.conId] = float(value) if value is not None and not math.isnan(value) else None
            return snaps, open_interest
        finally:
            for contract in contracts:
                self.market_data.unsubscribe(contract)

    # ------------------------------------------------------------------
    # Option chain and candidates
    # ------------------------------------------------------------------

    async def _get_chain(self) -> Any:
        cfg = self.validated_config
        dax = await self._ensure_index("DAX")
        chains = await self.ib.reqSecDefOptParamsAsync(dax.symbol, "", dax.secType, dax.conId)
        for chain in chains:
            if chain.tradingClass == cfg.trading_class and chain.exchange == cfg.exchange:
                return chain
        raise RuntimeError(f"No option chain for {cfg.trading_class} on {cfg.exchange}")

    async def _qualify_puts(self, expiry: str, strikes: List[float]) -> Dict[float, Contract]:
        cfg = self.validated_config
        options = [
            Option(cfg.symbol, expiry, strike, "P", cfg.exchange,
                   multiplier=str(int(cfg.multiplier)), currency=cfg.currency,
                   tradingClass=cfg.trading_class)
            for strike in strikes
        ]
        if not options:
            return {}
        qualified = await self.ib.qualifyContractsAsync(*options)
        return {
            float(c.strike): c
            for c in qualified
            if isinstance(c, Contract) and getattr(c, "conId", 0)
        }

    async def _band_for_expiry(self, expiry: str, spot: float, chain_strikes: List[float]) -> List[Candidate]:
        """All spreads of one expiry whose short put is inside the delta band, priced."""
        cfg = self.validated_config
        strike_set = set(chain_strikes)

        # Pass 1: coarse grid to find where the delta band lies
        coarse = [k for k in chain_strikes
                  if spot * SEARCH_LOW_FACTOR <= k <= spot * SEARCH_HIGH_FACTOR and k % COARSE_STRIKE_STEP == 0]
        contracts = await self._qualify_puts(expiry, coarse)
        snaps, _ = await self._snapshots(list(contracts.values()), need_delta=True)
        deltas = {k: abs(snaps[c.conId].delta) for k, c in contracts.items() if snaps[c.conId].delta is not None}
        if not deltas:
            return []
        below = [k for k, d in deltas.items() if d < cfg.delta_min]
        above = [k for k, d in deltas.items() if d > cfg.delta_max]
        low = max(below) if below else min(deltas)
        high = min(above) if above else max(deltas)

        # Pass 2: every strike between the coarse neighbours of the band
        fine = [k for k in chain_strikes if low <= k <= high]
        missing = [k for k in fine if k not in contracts]
        contracts.update(await self._qualify_puts(expiry, missing))
        fine_contracts = [contracts[k] for k in fine if k in contracts]
        snaps, _ = await self._snapshots(fine_contracts, need_delta=True)
        hits = sorted(
            float(c.strike) for c in fine_contracts
            if snaps[c.conId].delta is not None and cfg.delta_min <= abs(snaps[c.conId].delta) <= cfg.delta_max
        )
        if not hits:
            return []

        # Pass 3: price short and long leg of every hit
        long_strikes = {k: k - cfg.wing_width for k in hits if (k - cfg.wing_width) in strike_set}
        long_contracts = await self._qualify_puts(expiry, sorted(set(long_strikes.values())))
        candidates: List[Candidate] = []
        for strike in hits:
            long_strike = long_strikes.get(strike)
            if long_strike is None or long_strike not in long_contracts:
                self.logger.info(f"{expiry} {strike:g}: no long leg at {strike - cfg.wing_width:g}, skipped")
                continue
            candidates.append(Candidate(
                expiry=expiry, short_strike=strike, long_strike=long_strike,
                short_contract=contracts[strike], long_contract=long_contracts[long_strike],
            ))
        await self._requote(candidates)
        return candidates

    async def _requote(self, candidates: List[Candidate]) -> None:
        """Update delta, credit (mid), bid/ask width and open interest from current quotes."""
        if not candidates:
            return
        contracts = []
        for c in candidates:
            contracts += [c.short_contract, c.long_contract]
        snaps, open_interest = await self._snapshots(contracts, need_delta=False)
        for c in candidates:
            short, long = snaps[c.short_contract.conId], snaps[c.long_contract.conId]
            c.short_delta = short.delta
            c.short_mid, c.long_mid = short.mid, long.mid
            c.open_interest = open_interest.get(c.short_contract.conId)
            if short.mid is not None and long.mid is not None:
                c.credit = short.mid - long.mid
                c.bid_ask_width = (short.ask - short.bid) + (long.ask - long.bid)
            else:
                c.credit = None
                c.bid_ask_width = None

    async def _find_candidates(self, today: date, spot: float) -> List[Candidate]:
        cfg = self.validated_config
        chain = await self._get_chain()
        chain_strikes = sorted(float(k) for k in chain.strikes)
        expiries = [
            d.strftime("%Y%m%d") for d in friday_expirations(today, cfg.min_dte, cfg.max_weeks)
            if d.strftime("%Y%m%d") in chain.expirations
        ]
        in_band: List[Candidate] = []
        for expiry in expiries:
            found = await self._band_for_expiry(expiry, spot, chain_strikes)
            self.logger.info(f"Expiry {expiry}: {len(found)} spread(s) with the short put in the delta band")
            in_band += found
        open_expiries = [p.expiration for p in self._exposed_tranches()]
        return score_candidates(in_band, cfg.min_credit, cfg.max_candidates, open_expiries)

    async def _find_hedge(self, today: date, spot: float) -> Optional[Hedge]:
        cfg = self.validated_config
        chain = await self._get_chain()
        fridays = []
        for expiry in chain.expirations:
            expiry_date = datetime.strptime(expiry, "%Y%m%d").date()
            if expiry_date.weekday() == 4:
                fridays.append(expiry_date)
        expiry_date = nearest_expiry(fridays, today, cfg.hedge_target_dte)
        if expiry_date is None:
            return None
        atm, short, long = hedge_strikes(spot, cfg.hedge_strike_step, cfg.hedge_short_pct, cfg.hedge_long_pct)
        strikes = {float(k) for k in chain.strikes}
        if not {atm, short, long} <= strikes:
            self.logger.warning(f"Hedge strikes {atm:g}/{short:g}/{long:g} are not all listed")
            return None
        expiry = expiry_date.strftime("%Y%m%d")
        found = await self._qualify_puts(expiry, [atm, short, long])
        if not {atm, short, long} <= set(found):
            return None
        hedge = Hedge(expiry=expiry, atm_strike=atm, short_strike=short, long_strike=long,
                      contracts=[found[atm], found[short], found[long]])
        await self._requote_hedge(hedge)
        return hedge

    async def _requote_hedge(self, hedge: Hedge) -> None:
        snaps, _ = await self._snapshots(hedge.contracts, need_delta=False)
        mids = [snaps[c.conId].mid for c in hedge.contracts]
        hedge.mids = mids
        if any(m is None for m in mids):
            hedge.debit = None
        else:
            hedge.debit = mids[0] - 2 * mids[1] + mids[2]

    # ------------------------------------------------------------------
    # Entry conditions and proposals
    # ------------------------------------------------------------------

    async def _check_entry(self, today: date, open_tranches: int) -> Optional[EntryCheck]:
        """Evaluate the entry conditions; None when data is missing (try again later)."""
        cfg = self.validated_config
        dax = await self._closes("DAX", today)
        vix = await self._closes("VIX", today)
        vix9d = await self._closes("VIX9D", today)
        vdax = await self._index_level("VDAX", today)
        rsi_value = rsi(dax.closes, cfg.rsi_period)
        ema_fast = ema(dax.closes, cfg.ema_fast)
        ema_slow = ema(dax.closes, cfg.ema_slow)
        if None in (vdax, rsi_value, ema_fast, ema_slow, vix.last_close, vix9d.last_close):
            self.logger.warning("Entry conditions: data missing, trying again")
            return None
        return EntryCheck(rows=[
            (f"VDAX {vdax:.2f} < {cfg.vdax_max:g}", vdax < cfg.vdax_max),
            (f"RSI({cfg.rsi_period}) {rsi_value:.1f} between {cfg.rsi_min:g} and {cfg.rsi_max:g}",
             cfg.rsi_min <= rsi_value <= cfg.rsi_max),
            (f"EMA{cfg.ema_fast} {ema_fast:,.0f} > EMA{cfg.ema_slow} {ema_slow:,.0f}", ema_fast > ema_slow),
            (f"VIX9D {vix9d.last_close:.2f} < VIX {vix.last_close:.2f} (previous close)",
             vix9d.last_close < vix.last_close),
            (f"Open tranches {open_tranches} < {cfg.max_tranches}", open_tranches < cfg.max_tranches),
        ])

    def _keyboard(self, proposal: Proposal) -> Dict[str, Any]:
        if proposal.kind == "tranche":
            accept = [(f"Accept {n}", f"accept:{n}") for n in range(1, len(proposal.candidates) + 1)]
        else:
            accept = [("Accept hedge", "accept:1")]
        return TelegramClient.inline_keyboard([accept, [("Refresh", "refresh"), ("Reject", "reject")]])

    def _render(self, proposal: Proposal, note: str = "") -> str:
        cfg = self.validated_config
        if proposal.kind == "tranche":
            return format_tranche_proposal(
                self._now(), proposal.spot, proposal.quantity, proposal.net_liquidation, proposal.check,
                proposal.candidates, cfg.min_credit, self._position_lines(), cfg.accept_valid_seconds, note,
                cfg.symbol,
            )
        return format_hedge_proposal(
            self._now(), proposal.spot, proposal.hedge, proposal.tranche_contracts,
            cfg.hedge_warn_contracts, self._position_lines(), cfg.accept_valid_seconds, note, cfg.symbol,
        )

    async def _send_proposal(self, proposal: Proposal) -> None:
        proposal.refreshed_at = asyncio.get_running_loop().time()
        message_id = await self.telegram_client.send_message_with_id(
            self._render(proposal), reply_markup=self._keyboard(proposal)
        )
        if message_id is None:
            self.logger.error("Could not send the proposal to Telegram")
            return
        self._proposals[message_id] = proposal

    async def _propose_tranche(self, now: datetime) -> None:
        today = now.date()
        tranches = self._exposed_tranches()
        if any(self._created_on(p, today) for p in tranches):
            self.logger.info("A tranche was already opened today, no proposal")
            self._proposal_day = today
            return
        check = await self._check_entry(today, len(tranches))
        if check is None:
            return
        self._proposal_day = today
        if not check.ok:
            self.logger.info(f"Entry conditions not met: {'; '.join(check.failures)}")
            return
        net_liquidation = await self._net_liquidation()
        quantity = contracts_for_nav(net_liquidation, self.validated_config.nav_per_contract) if net_liquidation else 0
        if quantity < 1:
            await self.telegram_client.send_message(
                "No DAX Income proposal: net liquidation is unavailable, not in "
                f"{self.validated_config.currency}, or below {self.validated_config.nav_per_contract:,.0f}."
            )
            return
        spot = await self._index_level("DAX", today)
        if not spot:
            self.logger.warning("No DAX level available, no proposal")
            self._proposal_day = None
            return
        candidates = await self._find_candidates(today, spot)
        if not candidates:
            self.logger.info("No spread reaches the minimum credit, no proposal")
            return
        proposal = Proposal(
            kind="tranche", day=today, quantity=quantity, spot=spot,
            net_liquidation=net_liquidation, check=check, candidates=candidates,
        )
        await self._send_proposal(proposal)

    async def _propose_hedge(self, now: datetime) -> None:
        today = now.date()
        if self._hedge_day == today:
            return
        if not any(p.status == "OPEN" for p in self._exposed_tranches()) or self._exposed_hedges():
            return
        self._hedge_day = today
        spot = await self._index_level("DAX", today)
        if not spot:
            self.logger.warning("No DAX level available, no hedge proposal")
            self._hedge_day = None
            return
        hedge = await self._find_hedge(today, spot)
        if hedge is None or hedge.debit is None:
            self.logger.warning("No priced hedge butterfly available, no hedge proposal")
            return
        proposal = Proposal(
            kind="hedge", day=today, quantity=1, spot=spot, hedge=hedge,
            tranche_contracts=self._tranche_contracts(),
        )
        await self._send_proposal(proposal)

    # ------------------------------------------------------------------
    # Telegram button taps
    # ------------------------------------------------------------------

    async def _poll_loop(self) -> None:
        try:
            # Taps from before this start belong to proposals that no longer exist
            for update in await self.telegram_client.get_updates(poll_timeout=POLL_TIMEOUT_SECONDS_ON_START):
                self._update_offset = update["update_id"] + 1
            while self._running:
                try:
                    updates = await self.telegram_client.get_updates(
                        offset=self._update_offset,
                        poll_timeout=self.validated_config.poll_timeout_seconds,
                        allowed_updates=["callback_query"],
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    self.logger.warning(f"Telegram getUpdates failed: {e}")
                    await asyncio.sleep(POLL_ERROR_BACKOFF_SECONDS)
                    continue
                for update in updates:
                    self._update_offset = update["update_id"] + 1
                    query = update.get("callback_query")
                    if not query:
                        continue
                    try:
                        await self._handle_callback(query)
                    except Exception as e:
                        self.logger.error(f"Error handling Telegram button: {e}", exc_info=True)
        except asyncio.CancelledError:
            pass

    async def _handle_callback(self, query: Dict[str, Any]) -> None:
        allowed = self.telegram_client.chat_id
        message = query.get("message") or {}
        sender = str(query.get("from", {}).get("id"))
        chat = str(message.get("chat", {}).get("id"))
        if sender != allowed or chat != allowed:
            self.logger.warning("Ignored a Telegram button tap from an unauthorized sender or chat")
            return

        query_id = query["id"]
        proposal = self._proposals.get(message.get("message_id"))
        if proposal is None or proposal.used:
            await self.telegram_client.answer_callback_query(query_id, "Outdated proposal")
            return

        data = query.get("data", "")
        message_id = message["message_id"]
        if data == "refresh":
            await self.telegram_client.answer_callback_query(query_id, "Refreshing")
            await self._refresh(message_id, proposal)
        elif data == "reject":
            proposal.used = True
            await self.telegram_client.answer_callback_query(query_id, "Rejected")
            await self.telegram_client.edit_message_text(
                message_id, self._render(proposal, "❌ Rejected, no more proposals of this kind today.")
            )
        elif data.startswith("accept:"):
            await self._accept(query_id, message_id, proposal, int(data.split(":", 1)[1]))
        else:
            await self.telegram_client.answer_callback_query(query_id, "Unknown action")

    async def _refresh(self, message_id: int, proposal: Proposal) -> None:
        if proposal.kind == "tranche":
            await self._requote(proposal.candidates)
        else:
            await self._requote_hedge(proposal.hedge)
        proposal.refreshed_at = asyncio.get_running_loop().time()
        await self.telegram_client.edit_message_text(
            message_id, self._render(proposal, "🔄 Refreshed"), reply_markup=self._keyboard(proposal)
        )

    async def _accept(self, query_id: str, message_id: int, proposal: Proposal, number: int) -> None:
        cfg = self.validated_config
        client = self.telegram_client
        if asyncio.get_running_loop().time() - proposal.refreshed_at > cfg.accept_valid_seconds:
            await client.answer_callback_query(query_id, "Expired, press Refresh", show_alert=True)
            return
        await client.answer_callback_query(query_id, "Checking prices")

        async def keep_open(note: str) -> None:
            await client.edit_message_text(
                message_id, self._render(proposal, note), reply_markup=self._keyboard(proposal)
            )

        if proposal.kind == "tranche":
            if not 1 <= number <= len(proposal.candidates):
                return
            if len(self._exposed_tranches()) >= cfg.max_tranches or any(
                self._created_on(p, proposal.day) for p in self._exposed_tranches()
            ):
                proposal.used = True
                await client.edit_message_text(message_id, self._render(proposal, "No order: a tranche was opened meanwhile."))
                return
            candidate = proposal.candidates[number - 1]
            await self._requote([candidate])
            credit = round_to_tick(candidate.credit, cfg.price_tick) if candidate.credit is not None else None
            if credit is None or credit < cfg.min_credit - 1e-9:
                shown = "n/a" if candidate.credit is None else f"{candidate.credit:.2f}"
                await keep_open(f"No order: credit {shown} is below the minimum {cfg.min_credit:.2f}.")
                return
            legs = [
                self._leg("short_put", candidate.short_contract, 1, "SELL"),
                self._leg("long_put", candidate.long_contract, 1, "BUY"),
            ]
            position, trade = self._place_open(legs, proposal.quantity, -credit)
            self._pending[position.position_id] = f"Tranche {candidate.label} x{proposal.quantity}"
            note = (f"✅ Candidate {number} accepted: BUY {proposal.quantity} combo @ {-credit:.2f} "
                    f"(DAY limit, ref {trade.order.orderRef}).")
        else:
            if self._exposed_hedges():
                proposal.used = True
                await client.edit_message_text(message_id, self._render(proposal, "No order: a hedge exists already."))
                return
            hedge = proposal.hedge
            await self._requote_hedge(hedge)
            if hedge.debit is None:
                await keep_open("No order: the hedge cannot be priced right now.")
                return
            price = round_to_tick(hedge.debit, cfg.price_tick)
            legs = [
                self._leg("long_atm", hedge.contracts[0], 1, "BUY"),
                self._leg("short_mid", hedge.contracts[1], 2, "SELL"),
                self._leg("long_wing", hedge.contracts[2], 1, "BUY"),
            ]
            position, trade = self._place_open(legs, 1, price)
            self._pending[position.position_id] = f"Hedge {hedge.label}"
            note = f"✅ Hedge accepted: BUY 1 combo @ {price:.2f} (DAY limit, ref {trade.order.orderRef})."

        proposal.used = True
        await client.edit_message_text(message_id, self._render(proposal, note))

    # ------------------------------------------------------------------
    # Orders
    # ------------------------------------------------------------------

    def _leg(self, leg_id: str, contract: Contract, ratio: int, action: str) -> Dict[str, Any]:
        return {
            "leg_id": leg_id,
            "con_id": contract.conId,
            "ratio": ratio,
            "action": action,
            "right": "P",
            "strike": float(contract.strike),
            "expiry": contract.lastTradeDateOrContractMonth,
        }

    def _build_combo(self, legs: List[Dict[str, Any]]) -> Contract:
        cfg = self.validated_config
        combo = Contract(symbol=cfg.symbol, secType="BAG", currency=cfg.currency, exchange=cfg.combo_exchange)
        combo.comboLegs = [
            ComboLeg(conId=int(l["con_id"]), ratio=int(l["ratio"]), action=str(l["action"]).upper(),
                     exchange=cfg.exchange)
            for l in legs
        ]
        return combo

    def _place_open(self, legs: List[Dict[str, Any]], quantity: int, price: float) -> Tuple[Any, Any]:
        """Create the virtual position and place its opening order: BUY combo, limit, DAY."""
        cfg = self.validated_config
        position = self.order_service.create_position(
            bot_id=self.bot_id,
            bot_config=self.config,
            underlying_symbol=cfg.symbol,
            legs=legs,
            quantity=quantity,
            multiplier=cfg.multiplier,
        )
        order = LimitOrder("BUY", quantity, price)
        order.tif = "DAY"
        trade = self.order_service.place_order(
            self.ib, position.position_id, self._build_combo(legs), order, ROLE_OPEN, reference_price=price
        )
        self.logger.info(f"Placed opening order {trade.order.orderRef}: BUY {quantity} @ {price:.2f}")
        return position, trade

    def _is_working(self, order_ref: str) -> bool:
        return any(t.order.orderRef == order_ref for t in self.ib.openTrades())

    async def _check_pending(self) -> None:
        """Report filled or lapsed entry orders once."""
        pm = self.order_service.position_manager
        for position_id, text in list(self._pending.items()):
            position = pm.get_position(position_id)
            if position is None:
                self._pending.pop(position_id)
            elif position.status == "OPEN":
                self._pending.pop(position_id)
                price = f" @ {position.signed_entry_price:.2f}" if position.signed_entry_price is not None else ""
                await self.telegram_client.send_message(f"✅ Filled: {text}{price}")
            elif position.status == "CANCELLED" and not self._is_working(position.opening_order_ref):
                self._pending.pop(position_id)
                await self.telegram_client.send_message(f"⌛ Not filled, the order ended: {text}")

    async def _ensure_take_profits(self) -> None:
        """Place the GTC take profit of every filled tranche that has none yet."""
        cfg = self.validated_config
        pm = self.order_service.position_manager
        for position in self._exposed_tranches():
            if position.status != "OPEN":
                continue
            if any(o["role"] == ROLE_TAKE_PROFIT for o in pm.get_orders_for_position(position.position_id)):
                continue
            order = LimitOrder("SELL", position.quantity, -cfg.take_profit_price)
            order.tif = "GTC"
            trade = self.order_service.place_order(
                self.ib, position.position_id, self._build_combo(position.legs), order,
                ROLE_TAKE_PROFIT, reference_price=-cfg.take_profit_price,
            )
            self.logger.info(f"Placed take profit {trade.order.orderRef}")
            await self.telegram_client.send_message(
                f"🎯 Take profit placed: SELL {position.quantity} combo @ {-cfg.take_profit_price:.2f} GTC "
                f"for {self._position_label(position)}"
            )

    # ------------------------------------------------------------------
    # VIX alarm
    # ------------------------------------------------------------------

    async def _check_vix_alarm(self, now: datetime) -> None:
        """In the evening: VIX9D closed above VIX -> message to close all positions at the next open."""
        today = now.date()
        if self._alarm_day == today or now.weekday() >= 5:
            return
        if now.time() < self._hhmm(self.validated_config.vix_alarm_time):
            return
        # Bars dated today are closed by now, so ask as of tomorrow
        tomorrow = today + timedelta(days=1)
        vix = await self._closes("VIX", tomorrow)
        vix9d = await self._closes("VIX9D", tomorrow)
        if not vix.dates or not vix9d.dates:
            self.logger.warning("VIX alarm: no daily data, trying again")
            return
        self._alarm_day = today
        if vix.dates[-1] != today or vix9d.dates[-1] != today:
            self.logger.info("VIX alarm: no close for today (holiday?), nothing to check")
            return
        if not vix_alarm(vix9d.last_close, vix.last_close):
            self.logger.info(f"VIX alarm: no (VIX9D {vix9d.last_close:.2f} <= VIX {vix.last_close:.2f})")
            return
        lines = self._position_lines()
        if not lines:
            self.logger.info("VIX alarm: VIX9D above VIX, but the bot has no open positions")
            return
        await self.telegram_client.send_message(format_alarm(vix9d.last_close, vix.last_close, lines))
