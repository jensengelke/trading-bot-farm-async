"""
OptionOmega Bot implementation.

Orchestrates execution of OptionOmega-aligned multi-leg options strategies.
Runs as a live runtime, using shared IB connection, database persistence,
limit chaser, broker GTC exits, and deadline/soft exit monitoring.

Every cycle (``exit.monitoring.interval_seconds``):

1. Open positions: close the full position before the first leg expires (deadline close),
   otherwise make sure the broker-held take profit / stop loss exists.
2. Entry: scheduler window, entry conditions, then the daily latch is consumed BEFORE
   strikes are selected, the combo is priced and the bounded entry chase starts.
"""

import asyncio
import math
import time
from datetime import datetime
from typing import Dict, List, Optional, Tuple
import pytz
from ib_async import Contract, ContractDetails, Index, Option, OrderStatus, Stock

from bots.optionomega.config import LegConfig, OptionOmegaBotConfig
from bots.optionomega.pricing import calculate_exit_target, calculate_slippage, validate_entry_premium_filters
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
from framework.bot_base import BotBase
from framework.broker_exits import BrokerExitOrders
from framework.decorators import trace_all_methods
from framework.entry_conditions import EntryConditionEvaluator
from framework.entry_scheduler import EntryScheduler
from framework.limit_chaser import LimitChaser
from framework.market_data_service import MarketDataService
from framework.order_service import PROTECTIVE_ROLES, ROLE_CLOSE, parse_order_ref
from framework.position_manager import VirtualPosition
from framework.position_monitor import PositionMonitor

NY_TZ = pytz.timezone("America/New_York")

# Seconds to wait for the first valid quote / the first option greeks before giving up
QUOTE_WAIT_SECONDS = 10.0
GREEKS_WAIT_SECONDS = 5.0
# Upper bound of option lookups of one delta search (a binary search needs about log2(strikes))
MAX_DELTA_LOOKUPS = 30


def _valid_price(value: Optional[float]) -> Optional[float]:
    """A positive, non-NaN price or None."""
    if value is None or math.isnan(value) or value <= 0:
        return None
    return float(value)


@trace_all_methods
class Bot(BotBase):
    """OptionOmega automated strategy bot."""

    def __init__(self, bot_id: str, config: dict, system_config: any, ib_connection_manager):
        super().__init__(bot_id, config, system_config, ib_connection_manager)
        self.validated_config = OptionOmegaBotConfig(**config)
        if self.validated_config.exit.managed_exits:
            raise ValueError("exit.managed_exits is not supported yet; leave it empty")
        self._condition_evaluator = EntryConditionEvaluator(
            conditions_to_evaluator_config(self.validated_config.entry.conditions), self.logger
        )
        self.ib = None
        self._stop_requested = False
        self._protection_failed = False
        self._underlying: Optional[Contract] = None
        self.market_data: Optional[MarketDataService] = None
        self.scheduler: Optional[EntryScheduler] = None
        self.broker_exits: Optional[BrokerExitOrders] = None
        self.limit_chaser: Optional[LimitChaser] = None
        self.position_monitor: Optional[PositionMonitor] = None
        self.position_manager = self.order_service.position_manager

    def _on_protection_rejected(self, position_id: str, order_ref: str, code: int, msg: str) -> None:
        # The order service is shared by all bots: react only to the orders of this bot
        parts = parse_order_ref(order_ref)
        if parts is not None and parts.bot_id != self.bot_id:
            return
        self.logger.critical(
            f"PROTECTION REJECTED for position {position_id} ({order_ref}): [{code}] {msg}. "
            f"Halting further entries for safety!"
        )
        self._protection_failed = True

    async def start(self) -> None:
        self.logger.info(f"Starting OptionOmega bot '{self.bot_id}'")
        host = self.system_config.get("connection.host")
        port = self.system_config.get("connection.port")
        client_id = self.system_config.get("connection.client_id")

        self.ib = await self.ib_connection_manager.connect(host, port, client_id)
        self.order_service.attach(self.ib)
        self.order_service.add_protection_rejected_listener(self._on_protection_rejected)

        self.market_data = MarketDataService(self.ib, self.logger)
        self.scheduler = EntryScheduler(
            self.bot_id, self.validated_config.entry, self.position_manager, self.logger
        )
        self.broker_exits = BrokerExitOrders(self.order_service, self.logger)
        self.limit_chaser = LimitChaser(self.order_service, self.logger)
        self.position_monitor = PositionMonitor(
            self.bot_id,
            self.validated_config.exit,
            self.order_service,
            self.position_manager,
            self.market_data,
            self.limit_chaser,
            self.logger,
        )

        monitoring = self.validated_config.exit.monitoring

        while not self._stop_requested:
            try:
                await self._run_cycle()
            except Exception as e:
                self.logger.error(f"Error in execution cycle: {e}", exc_info=True)

            delay = monitoring.interval_seconds
            if monitoring.align_to_minute:
                delay -= time.time() % delay
            await asyncio.sleep(delay)

        self.logger.info(f"OptionOmega bot '{self.bot_id}' completed execution loop")

    async def _run_cycle(self) -> None:
        """Execute one evaluation cycle: monitors positions first, then evaluates entry."""
        if not self.ib_connection_manager.is_connected():
            self.logger.warning("IB connection is down, skipping this cycle")
            return

        # 1. Position monitoring (deadline closes & protective orders)
        await self._evaluate_positions()

        # 2. Entry evaluation
        if not self._protection_failed:
            await self._evaluate_entry()

    # ------------------------------------------------------------------
    # Open positions
    # ------------------------------------------------------------------

    async def _evaluate_positions(self) -> None:
        """Deadline close or protection check for every OPEN position of this bot."""
        for pos in self.position_manager.get_open_positions(self.bot_id):
            if pos.status != "OPEN":
                continue

            should_close, reason = self.position_monitor.should_close_for_deadline(pos)
            if should_close:
                self.logger.info(f"Position {pos.position_id} triggered first-expiry deadline close: {reason}")
                await self._close_position(pos, f"first-expiry deadline: {reason}")
            else:
                await self._ensure_protection(pos)

    async def _ensure_protection(self, pos: VirtualPosition) -> None:
        """
        Place the broker-held take profit / stop loss (GTC, one OCA group) when the position
        has none working. Covers the fresh fill and a position found again after a restart.
        """
        cfg = self.validated_config
        if (cfg.profit_target is None and cfg.stop_loss is None) or self._protection_failed:
            return
        orders = self.position_manager.get_orders_for_position(pos.position_id)
        if any(o["role"] in PROTECTIVE_ROLES and o["status"] not in OrderStatus.DoneStates for o in orders):
            return
        if pos.signed_entry_price is None:
            self.logger.critical(
                f"Position {pos.position_id} is open without a known entry price: "
                f"protective orders NOT placed, protect it manually. Halting further entries!"
            )
            self._protection_failed = True
            return

        try:
            open_legs = [leg for leg in pos.legs if leg["status"] == "OPEN"]
            contracts = [await self._contract_for(leg["con_id"]) for leg in open_legs]
            tick = await self._combo_min_tick(contracts)
            combo = build_combo(
                pos.underlying_symbol, cfg.underlying.currency,
                [(leg["con_id"], leg["ratio"], leg["action"]) for leg in open_legs],
            )
            self.broker_exits.place_protective_exits(
                ib=self.ib,
                position_id=pos.position_id,
                contract=combo,
                entry_price=pos.signed_entry_price,
                filled_quantity=pos.quantity,
                profit_target_cfg=cfg.profit_target,
                stop_loss_cfg=cfg.stop_loss,
                tick_size=tick,
            )
        except Exception as e:
            self.logger.critical(
                f"Could not place protective orders for position {pos.position_id}: {e}. "
                f"Protect it manually. Halting further entries!",
                exc_info=True,
            )
            self._protection_failed = True

    async def _close_position(self, pos: VirtualPosition, reason: str) -> None:
        """
        Close the full position with the soft-exit limit chaser (mid toward the natural bid).
        The framework cancels the broker take profit / stop loss first and waits for the
        confirmation. An unfilled chase is retried on the next cycle while the deadline window
        lasts; a partly filled close needs an operator.
        """
        open_legs = [leg for leg in pos.legs if leg["status"] == "OPEN"]
        contracts = [await self._contract_for(leg["con_id"]) for leg in open_legs]
        legs = [(c, leg["ratio"], leg["action"]) for c, leg in zip(contracts, open_legs)]
        mid, natural_bid, _, message = await self._sample_combo(legs, 0)
        if mid is None:
            self.logger.error(f"Position {pos.position_id}: no valid quote, close postponed: {message}")
            return

        combo = build_combo(
            pos.underlying_symbol, self.validated_config.underlying.currency,
            [(leg["con_id"], leg["ratio"], leg["action"]) for leg in open_legs],
        )
        closed = await self.position_monitor.execute_managed_exit(
            self.ib, pos, combo, mid, natural_bid, reason
        )
        if not closed:
            self._after_failed_exit(pos)

    def _after_failed_exit(self, pos: VirtualPosition) -> None:
        """An exit chase that ended unfilled must not leave the position in EXIT_WORKING."""
        latest = self.position_manager.get_position(pos.position_id)
        if latest is None or latest.status != "EXIT_WORKING":
            return
        orders = self.position_manager.get_orders_for_position(pos.position_id)
        if any(o["role"] == ROLE_CLOSE and o["filled_quantity"] > 0 for o in orders):
            self.position_manager.update_position_status(pos.position_id, "NEEDS_RECONCILIATION")
            self.logger.critical(
                f"Position {pos.position_id}: exit order filled only partly, manual intervention needed"
            )
            return
        self.position_manager.update_position_status(pos.position_id, "OPEN")
        self.logger.critical(
            f"Position {pos.position_id}: exit chase ended unfilled, position is still open "
            f"(close is retried while the deadline window lasts; the take profit / stop loss "
            f"are placed again when it is over)"
        )

    # ------------------------------------------------------------------
    # Entry
    # ------------------------------------------------------------------

    async def _evaluate_entry(self) -> None:
        """Check scheduler, max open positions and conditions, then latch and enter."""
        active_count = self.position_manager.get_active_position_count(self.bot_id)
        max_allowed = self.validated_config.allocation.max_open_positions
        if active_count >= max_allowed:
            return

        can_enter, reason = self.scheduler.can_attempt_entry()
        if not can_enter:
            return

        try:
            underlying = await self._get_underlying()
            price = await self._get_underlying_price(underlying)
            if price is None:
                self.logger.warning("No valid underlying price: entry conditions cannot fire")
                return
            if not await self._condition_evaluator.evaluate_all(self.ib, underlying, price):
                return
        except Exception as e:
            self.logger.error(f"Error evaluating entry conditions: {e}", exc_info=True)
            return

        self.logger.info(f"Entry conditions met ({reason}).")

        # The latch is consumed BEFORE selection/submission: whatever happens next, the day is used
        if not self.scheduler.consume_latch(trigger_reason=f"Conditions met: {reason}"):
            self.logger.info("Entry latch already consumed for today; skipping attempt")
            return
        self.logger.info(f"Entry latch acquired for {self.bot_id}. Proceeding to option qualification")

        try:
            await self._enter(underlying, price)
        except SelectionError as e:
            self.logger.warning(f"Entry skipped: {e}")
        except Exception as e:
            self.logger.error(f"Error during entry: {e}", exc_info=True)

    async def _enter(self, underlying: Contract, price: float) -> None:
        cfg = self.validated_config
        entry = cfg.entry
        selected = await self._select_legs(underlying, price)
        contracts = [contract for _, contract in selected]
        tick = await self._combo_min_tick(contracts)
        cutoffs = await self._first_expiry_cutoffs(contracts) if cfg.exit.close_full_position_before_first_leg_expires else {}

        legs = [(contract, leg.qty, leg.action.upper()) for leg, contract in selected]
        anchor, _, _, message = await self._sample_combo(legs, entry.execution.mid_sampling_seconds)
        if anchor is None:
            self.logger.warning(f"Entry skipped, no valid combo quote: {message}")
            return

        eligible, why = validate_entry_premium_filters(
            anchor,
            entry.min_credit_for_open, entry.max_credit_for_open,
            entry.min_debit_for_open, entry.max_debit_for_open,
            entry.option_omega_min_entry_premium, entry.option_omega_max_entry_premium,
        )
        if not eligible:
            self.logger.info(f"Entry skipped, anchor {anchor:.4f} not eligible: {why}")
            return

        # Targets that cannot be computed or are infeasible must not be found out after the fill
        try:
            for target, is_profit in ((cfg.profit_target, True), (cfg.stop_loss, False)):
                if target is not None:
                    calculate_exit_target(anchor, target.type, target.value, is_profit, tick)
        except ValueError as e:
            self.logger.warning(f"Entry skipped, exit target not feasible at anchor {anchor:.4f}: {e}")
            return

        description = ", ".join(
            f"{leg.action} {leg.qty}x {contract.localSymbol or contract.strike}" for leg, contract in selected
        )
        self.logger.info(f"Selected legs: {description}; anchor mid {anchor:.4f}, tick {tick}")
        if cfg.test_mode:
            self.logger.info("TEST MODE: skipping order placement")
            return

        quantity = cfg.allocation.quantity
        combo = build_combo(
            cfg.underlying.ticker, cfg.underlying.currency,
            [(contract.conId, leg.qty, leg.action) for leg, contract in selected],
        )
        position = self.order_service.create_position(
            bot_id=self.bot_id,
            bot_config=self.config,
            underlying_symbol=cfg.underlying.ticker,
            legs=[
                {
                    "leg_id": leg.id,
                    "con_id": contract.conId,
                    "ratio": leg.qty,
                    "action": leg.action.upper(),
                    "right": contract.right,
                    "strike": contract.strike,
                    "expiry": contract.lastTradeDateOrContractMonth,
                    "last_trade_cutoff": cutoffs[contract.conId].isoformat() if contract.conId in cutoffs else None,
                }
                for leg, contract in selected
            ],
            quantity=quantity,
            multiplier=float(contracts[0].multiplier or 100),
            close_before_first_expiry=cfg.exit.close_full_position_before_first_leg_expires,
            first_expiry_cutoff=min(c.isoformat() for c in cutoffs.values()) if cutoffs else None,
            underlying_entry_price=price,
        )

        ex = entry.execution
        try:
            result = await self.limit_chaser.chase_entry(
                ib=self.ib,
                position_id=position.position_id,
                contract=combo,
                quantity=quantity,
                anchor_mid=anchor,
                price_increment=ex.price_increment,
                wait_seconds=ex.wait_seconds,
                max_attempts=ex.max_attempts,
                max_adverse_price_change=ex.max_adverse_price_change,
                starting_offset=ex.starting_offset,
                min_credit=entry.min_credit_for_open,
                max_credit=entry.max_credit_for_open,
                min_debit=entry.min_debit_for_open,
                max_debit=entry.max_debit_for_open,
                oo_min=entry.option_omega_min_entry_premium,
                oo_max=entry.option_omega_max_entry_premium,
                tick_size=tick,
            )
        except Exception:
            # No order was sent (e.g. no valid first limit): the position must not stay pending
            if not self.position_manager.get_orders_for_position(position.position_id):
                self.position_manager.update_position_status(position.position_id, "CANCELLED")
            raise

        if result.filled_quantity <= 0:
            self.logger.warning(f"Entry not filled: {result.message}")
            return
        if result.avg_fill_price is not None:
            points, dollars = calculate_slippage(
                anchor, result.avg_fill_price, "open", position.multiplier, result.filled_quantity
            )
            self.logger.info(
                f"Entry filled {result.filled_quantity}/{quantity} @ {result.avg_fill_price}; "
                f"slippage vs anchor {points:+.4f} ({dollars:+.2f})"
            )

        filled = self.position_manager.get_position(position.position_id)
        if filled is not None and filled.status == "OPEN":
            await self._ensure_protection(filled)
        else:
            self.logger.warning(
                f"Position {position.position_id} is not OPEN after the fill; protection is checked next cycle"
            )

    # ------------------------------------------------------------------
    # Contracts and prices
    # ------------------------------------------------------------------

    async def _get_underlying(self) -> Contract:
        if self._underlying is None:
            u = self.validated_config.underlying
            contract = (
                Index(u.ticker, u.exchange, u.currency) if u.sec_type == "IND"
                else Stock(u.ticker, u.exchange, u.currency)
            )
            qualified = await self.ib.qualifyContractsAsync(contract)
            if not qualified or not isinstance(qualified[0], Contract) or not qualified[0].conId:
                raise SelectionError(f"Could not qualify underlying {u.ticker}")
            self._underlying = qualified[0]
        return self._underlying

    async def _get_underlying_price(self, underlying: Contract) -> Optional[float]:
        """Last price of the underlying, or None when no valid price arrives in time."""
        ticker = self.market_data.subscribe(underlying, "")
        try:
            for _ in range(int(QUOTE_WAIT_SECONDS)):
                price = _valid_price(ticker.last)
                if price is not None:
                    return price
                await asyncio.sleep(1)
            return None
        finally:
            self.market_data.unsubscribe(underlying)

    async def _contract_details(self, contract: Contract) -> ContractDetails:
        details = await self.ib.reqContractDetailsAsync(contract)
        if not details:
            raise SelectionError(f"No contract details for conId {contract.conId}")
        return details[0]

    async def _contract_for(self, con_id: int) -> Contract:
        """The fully specified contract of a stored leg."""
        return (await self._contract_details(Contract(conId=con_id))).contract

    async def _combo_min_tick(self, contracts: List[Contract]) -> float:
        """Price tick of the combo: the coarsest tick of its legs (at least 0.01)."""
        ticks = [(await self._contract_details(c)).minTick or 0.0 for c in contracts]
        return max(ticks + [0.01])

    async def _first_expiry_cutoffs(self, contracts: List[Contract]) -> Dict[int, datetime]:
        """
        Last trading time (session close) of the legs that expire first, by conId. The entry is
        rejected when a reliable time cannot be resolved: no time is invented.
        """
        first = min(c.lastTradeDateOrContractMonth for c in contracts)
        cutoffs: Dict[int, datetime] = {}
        for contract in contracts:
            if contract.lastTradeDateOrContractMonth != first:
                continue
            details = await self._contract_details(contract)
            cutoff = parse_session_close(details.liquidHours, details.timeZoneId, first)
            if cutoff is None:
                raise SelectionError(
                    f"Cannot resolve the last trading time of {contract.localSymbol} on {first} "
                    f"from IB trading hours; entry rejected because the first-expiry close is enabled"
                )
            cutoffs[contract.conId] = cutoff
        return cutoffs

    async def _sample_combo(
        self, legs: List[Tuple[Contract, int, str]], seconds: float
    ) -> Tuple[Optional[float], Optional[float], Optional[float], str]:
        """
        Combo prices from the leg quotes (canonical BUY perspective): the mean mid over
        ``seconds`` and the current natural bid / ask. Invalid, stale or too wide leg quotes
        are skipped; None is returned when no valid sample arrives.
        """
        qf = self.validated_config.entry.quote_filter
        max_age = qf.max_quote_age_seconds if qf else None
        max_width = qf.max_leg_bid_ask_width if qf else None
        loop = asyncio.get_running_loop()
        for contract, _, _ in legs:
            self.market_data.subscribe(contract)
        try:
            start = loop.time()
            mids: List[float] = []
            natural_bid = natural_ask = None
            message = "no sample"
            while True:
                mid, bid, ask, message = self.market_data.get_canonical_spread_mark(legs, max_age, max_width)
                if mid is not None:
                    mids.append(mid)
                    natural_bid, natural_ask = bid, ask
                elapsed = loop.time() - start
                if (mids and elapsed >= seconds) or elapsed >= seconds + QUOTE_WAIT_SECONDS:
                    break
                await asyncio.sleep(1.0)
            if not mids:
                return None, None, None, message
            return sum(mids) / len(mids), natural_bid, natural_ask, "OK"
        finally:
            for contract, _, _ in legs:
                self.market_data.unsubscribe(contract)

    # ------------------------------------------------------------------
    # Strike selection
    # ------------------------------------------------------------------

    async def _select_legs(self, underlying: Contract, price: float) -> List[Tuple[LegConfig, Contract]]:
        """Expiration and strike of every leg, qualified into contracts (in config order)."""
        cfg = self.validated_config
        u = cfg.underlying
        today = datetime.now(NY_TZ).date()

        chains = await self.ib.reqSecDefOptParamsAsync(u.ticker, "", u.sec_type, underlying.conId)
        # SPX: the PM-settled weeklies (SPXW), not the AM-settled standard contracts
        wanted = "SPXW" if u.ticker == "SPX" else u.ticker
        chosen = (
            [c for c in chains if c.tradingClass == wanted]
            or [c for c in chains if c.exchange == "SMART"]
            or list(chains)
        )
        if not chosen:
            raise SelectionError(f"No option chains found for {u.ticker}")
        expirations = set().union(*(c.expirations for c in chosen))

        strikes: Dict[str, float] = {}
        contracts: Dict[str, Contract] = {}
        for leg in order_legs(cfg.legs):
            expiry = select_expiration(expirations, today, leg.dte, cfg.use_exact_dte)
            chain = next(c for c in chosen if expiry in c.expirations)
            listed = set().union(*(c.strikes for c in chosen if expiry in c.expirations))
            right = "C" if leg.right == "call" else "P"
            spec = leg.strike
            increment = cfg.round_strikes_to_nearest

            if spec.type == "delta":
                strike = await self._find_strike_by_delta(
                    chain, expiry, right, filter_strikes(listed, increment), delta_target(spec.value), contracts, leg.id
                )
            else:
                if spec.type == "underlying_offset":
                    target, exact = round_strike(price + spec.value, increment), False
                elif spec.type == "fixed_strike":
                    target, exact = spec.value, True
                else:
                    target = strikes[spec.parent] + spec.value
                    exact = spec.exact
                    if not exact:
                        target = round_strike(target, increment)
                strike = snap_strike(target, listed, exact)
            strikes[leg.id] = strike

            if leg.id not in contracts:
                contract = await self._qualify_option(chain, expiry, strike, right)
                if contract is None:
                    raise SelectionError(f"Leg '{leg.id}': option {expiry} {strike}{right} does not exist")
                contracts[leg.id] = contract
            self.logger.info(f"Leg '{leg.id}': {expiry} strike {strike} {right}")

        return [(leg, contracts[leg.id]) for leg in cfg.legs]

    async def _qualify_option(self, chain, expiry: str, strike: float, right: str) -> Optional[Contract]:
        u = self.validated_config.underlying
        option = Option(
            symbol=u.ticker, lastTradeDateOrContractMonth=expiry, strike=strike, right=right,
            exchange="SMART", currency=u.currency, tradingClass=chain.tradingClass,
            multiplier=chain.multiplier,
        )
        qualified = await self.ib.qualifyContractsAsync(option)
        if qualified and isinstance(qualified[0], Contract) and qualified[0].conId:
            return qualified[0]
        return None

    async def _option_delta(self, contract: Contract) -> Optional[float]:
        """Absolute model delta of an option, or None when no greeks arrive in time."""
        ticker = self.market_data.subscribe(contract)
        try:
            loop = asyncio.get_running_loop()
            deadline = loop.time() + GREEKS_WAIT_SECONDS
            while True:
                greeks = ticker.modelGreeks
                if greeks is not None and greeks.delta is not None and not math.isnan(greeks.delta):
                    return abs(greeks.delta)
                if loop.time() >= deadline:
                    return None
                await asyncio.sleep(0.25)
        finally:
            self.market_data.unsubscribe(contract)

    async def _find_strike_by_delta(
        self, chain, expiry: str, right: str, strikes: List[float], target: float,
        contracts: Dict[str, Contract], leg_id: str,
    ) -> float:
        """
        Strike whose absolute delta is closest to ``target``. The absolute delta falls with
        the strike for calls and rises for puts, so the listed strikes are bisected. Strikes
        that do not exist or have no greeks are dropped from the search.
        """
        candidates = list(strikes)
        lo, hi = 0, len(candidates) - 1
        best: Optional[Tuple[float, float, Contract]] = None  # (difference, strike, contract)
        for _ in range(MAX_DELTA_LOOKUPS):
            if lo > hi:
                break
            index = (lo + hi) // 2
            strike = candidates[index]
            contract = await self._qualify_option(chain, expiry, strike, right)
            delta = await self._option_delta(contract) if contract is not None else None
            if delta is None:
                del candidates[index]
                hi -= 1
                continue
            if best is None or abs(delta - target) < best[0]:
                best = (abs(delta - target), strike, contract, delta)
            # call: delta too high -> go to higher strikes; put: the other way round
            if (delta > target) == (right == "C"):
                lo = index + 1
            else:
                hi = index - 1
        if best is None:
            raise SelectionError(f"Leg '{leg_id}': no strike with greeks found for {expiry} {right}")
        self.logger.info(f"Leg '{leg_id}': strike {best[1]} has delta {best[0] + target:.3f}~{target:.3f}")
        contracts[leg_id] = best[2]
        return best[1]

    async def stop(self) -> None:
        self.logger.info(f"Stopping OptionOmega bot '{self.bot_id}'")
        self._stop_requested = True
        if self.ib and self.order_service:
            # Preserves GTC TP/SL while cancelling in-flight chase orders
            cancelled = self.order_service.cancel_unprotected_orders(self.ib, self.bot_id)
            self.logger.info(f"Cleaned up working unprotected orders on stop: {cancelled}")
        self.ib = None
        self.logger.info(f"OptionOmega bot '{self.bot_id}' stopped")
