"""
DAX Income strategy rules without any IB or Telegram access.

Everything here is a pure function or a dataclass so it can be tested offline. The rules
come from docs/DAX_Income_strategy.md (the last section wins).
"""

import math
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Dict, List, Optional, Sequence, Tuple

FRIDAY = 4


@dataclass
class Candidate:
    """One put credit spread (short put, long put ``wing_width`` points lower)."""
    expiry: str                              # YYYYMMDD
    short_strike: float
    long_strike: float
    short_contract: Any = None
    long_contract: Any = None
    short_delta: Optional[float] = None
    short_mid: Optional[float] = None
    long_mid: Optional[float] = None
    credit: Optional[float] = None          # short mid - long mid (index points)
    bid_ask_width: Optional[float] = None   # sum of both legs' bid/ask widths
    open_interest: Optional[float] = None   # short leg
    term_points: int = 0
    strike_points: int = 0
    same_expiry_points: int = 0             # minus 1 for each open tranche on the same expiry

    @property
    def score(self) -> int:
        return self.term_points + self.strike_points + self.same_expiry_points

    @property
    def label(self) -> str:
        return f"{self.expiry} P {self.short_strike:g}/{self.long_strike:g}"


@dataclass
class Hedge:
    """Put butterfly: long 1x ATM, short 2x lower, long 1x lowest."""
    expiry: str
    atm_strike: float
    short_strike: float
    long_strike: float
    contracts: List[Any] = field(default_factory=list)   # [atm, short, long] option contracts
    mids: List[Optional[float]] = field(default_factory=list)   # leg mids in the order of ``contracts``
    debit: Optional[float] = None                        # combo mid, positive = debit

    @property
    def label(self) -> str:
        return f"{self.expiry} P {self.atm_strike:g}/{self.short_strike:g}x2/{self.long_strike:g}"


@dataclass
class EntryCheck:
    """Result of the entry conditions; ``rows`` are (text, passed) for the Telegram message."""
    rows: List[Tuple[str, bool]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return bool(self.rows) and all(passed for _, passed in self.rows)

    @property
    def failures(self) -> List[str]:
        return [text for text, passed in self.rows if not passed]


def friday_expirations(today: date, min_dte: int, max_weeks: int) -> List[date]:
    """Fridays of the current week (week 0) up to ``max_weeks`` later that are >= ``min_dte`` days away."""
    week0 = today + timedelta(days=(FRIDAY - today.weekday()) % 7)
    fridays = [week0 + timedelta(days=7 * k) for k in range(max_weeks + 1)]
    return [f for f in fridays if (f - today).days >= min_dte]


def strike_points(strike: float) -> int:
    """3 points if divisible by 250, 1 point if only by 50, else 0 (not added up)."""
    if strike % 250 == 0:
        return 3
    if strike % 50 == 0:
        return 1
    return 0


def score_candidates(
    in_band: Sequence[Candidate], min_credit: float, max_candidates: int,
    open_expiries: Sequence[str] = (),
) -> List[Candidate]:
    """
    Rank candidates whose short put is inside the delta band.

    Term points are given over the expiries that have at least one candidate in the band:
    longest expiry gets 1 point, the shortest the highest. Total = term + strike points, minus
    1 point for each open tranche (``open_expiries``, one entry per tranche) on the same expiry.
    Candidates below ``min_credit`` are dropped (after the term points are assigned). Ties
    go to the shorter expiry, then the smaller bid/ask width, then the larger open interest.
    """
    expiries = sorted({c.expiry for c in in_band}, reverse=True)
    term = {expiry: index + 1 for index, expiry in enumerate(expiries)}
    ranked: List[Candidate] = []
    for candidate in in_band:
        candidate.term_points = term[candidate.expiry]
        candidate.strike_points = strike_points(candidate.short_strike)
        candidate.same_expiry_points = -sum(1 for e in open_expiries if e == candidate.expiry)
        if candidate.credit is None or candidate.credit < min_credit - 1e-9:
            continue
        ranked.append(candidate)
    ranked.sort(key=lambda c: (
        -c.score,
        c.expiry,
        c.bid_ask_width if c.bid_ask_width is not None else math.inf,
        -(c.open_interest or 0.0),
        -c.short_strike,
    ))
    return ranked[:max_candidates]


def trade_string(
    symbol: str, legs: Sequence[Tuple[bool, str, float, int, Optional[float]]]
) -> Optional[str]:
    """
    Put legs in the compact syntax, e.g. ``DAX:-270122P24400x3@72.1,270122P24150x3@59``.

    Each leg is ``(is_sell, expiry YYYYMMDD, strike, quantity, price per option)``; a sell gets a
    ``-`` prefix, the expiry is YYMMDD. None when a price is missing.
    """
    parts = []
    for is_sell, expiry, strike, quantity, price in legs:
        if price is None:
            return None
        parts.append(f"{'-' if is_sell else ''}{expiry[2:]}P{strike:g}x{quantity}@{round(price, 2):g}")
    return f"{symbol}:{','.join(parts)}"


def contracts_for_nav(net_liquidation: float, nav_per_contract: float) -> int:
    """One contract per started ``nav_per_contract`` of net liquidation (rounded down)."""
    return int(net_liquidation // nav_per_contract)


def _floor_to_step(value: float, step: float) -> float:
    return math.floor(value / step) * step


def hedge_strikes(
    spot: float, step: float, short_pct: float, long_pct: float
) -> Tuple[float, float, float]:
    """ATM, short and long strike: the next lower multiple of ``step`` at 0 %, ``short_pct`` % and ``long_pct`` % below spot."""
    return (
        _floor_to_step(spot, step),
        _floor_to_step(spot * (1 - short_pct / 100.0), step),
        _floor_to_step(spot * (1 - long_pct / 100.0), step),
    )


def nearest_expiry(expiries: Sequence[date], today: date, target_dte: int) -> Optional[date]:
    """Expiry whose days-to-expiry are closest to ``target_dte`` (the earlier one on a tie)."""
    future = [e for e in expiries if (e - today).days > 0]
    if not future:
        return None
    return min(future, key=lambda e: (abs((e - today).days - target_dte), e))


def round_to_tick(price: float, tick: float) -> float:
    """Round to the nearest multiple of ``tick`` (avoids float noise like 11.700000000000001)."""
    return round(round(price / tick) * tick, 10)


def is_hedge_legs(legs: Sequence[Dict[str, Any]]) -> bool:
    """A stored position with three legs is the hedge butterfly; two legs is a tranche."""
    return len(legs) == 3


def vix_alarm(vix9d_close: float, vix_close: float) -> bool:
    """VIX9D closing above VIX is an alarm; equal is not."""
    return vix9d_close > vix_close
