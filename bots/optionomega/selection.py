"""
OptionOmega contract selection helpers.

Pure functions (no IB connection): expiration and strike selection rules, leg resolution
order, the BAG contract of a strategy, the adapter from the YAML entry conditions to the
framework evaluator, and the last trading time of an option from its trading sessions.
"""

from datetime import date, datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
import pytz
from ib_async import ComboLeg, Contract

from bots.optionomega.config import ConditionConfig, LegConfig, OffsetStrikeSpec
from bots.optionomega.pricing import round_to_tick


class SelectionError(Exception):
    """Raised when no valid option combination can be selected; the entry is skipped."""


def select_expiration(expirations: Iterable[str], today: date, dte: int, exact: bool) -> str:
    """
    Pick the expiration (YYYYMMDD) for a target DTE.

    ``exact`` requires an expiration exactly ``dte`` days ahead. Otherwise the nearest
    available expiration that is not in the past is used (the earlier one on a tie).
    """
    available = sorted(
        d for d in (datetime.strptime(e, "%Y%m%d").date() for e in set(expirations)) if d >= today
    )
    if not available:
        raise SelectionError("No expirations available")
    target = today + timedelta(days=dte)
    if exact:
        if target not in available:
            raise SelectionError(f"No expiration with exactly {dte} DTE ({target:%Y%m%d})")
        return f"{target:%Y%m%d}"
    return f"{min(available, key=lambda d: (abs((d - target).days), d)):%Y%m%d}"


def snap_strike(target: float, strikes: Iterable[float], exact: bool) -> float:
    """The listed strike equal to ``target`` (``exact``) or the nearest listed strike."""
    strikes = sorted(strikes)
    if not strikes:
        raise SelectionError("No strikes available")
    if exact:
        for strike in strikes:
            if abs(strike - target) < 1e-6:
                return strike
        raise SelectionError(f"Strike {target} is not listed")
    return min(strikes, key=lambda s: (abs(s - target), s))


def round_strike(value: float, increment: Optional[float]) -> float:
    """Round a strike target to the configured ``round_strikes_to_nearest`` increment."""
    return value if increment is None else round_to_tick(value, increment)


def filter_strikes(strikes: Iterable[float], increment: Optional[float]) -> List[float]:
    """Sorted strikes, limited to multiples of ``round_strikes_to_nearest`` when it is set."""
    if increment is None:
        return sorted(strikes)
    return sorted(s for s in strikes if abs(s / increment - round(s / increment)) < 1e-6)



def delta_target(value: float) -> float:
    """Target absolute delta as a fraction: OO style 30 (percent) and 0.30 both mean 0.30."""
    magnitude = abs(value)
    return magnitude / 100.0 if magnitude > 1 else magnitude


def order_legs(legs: Sequence[LegConfig]) -> List[LegConfig]:
    """Legs in resolution order: every leg comes after the parent its strike offsets from."""
    ordered: List[LegConfig] = []
    pending = list(legs)
    while pending:
        ready = [
            leg for leg in pending
            if not isinstance(leg.strike, OffsetStrikeSpec)
            or leg.strike.parent in {done.id for done in ordered}
        ]
        if not ready:
            raise SelectionError("Strike offsets of the legs form a cycle")
        ordered.extend(ready)
        pending = [leg for leg in pending if leg not in ready]
    return ordered


def build_combo(symbol: str, currency: str, legs: Sequence[Tuple[int, int, str]]) -> Contract:
    """
    BAG contract of a strategy from ``(conId, ratio, action)`` legs.

    The legs describe opening the strategy: BUY orders open the BAG, SELL orders close it.
    """
    combo = Contract()
    combo.symbol = symbol
    combo.secType = "BAG"
    combo.currency = currency
    combo.exchange = "SMART"
    combo.comboLegs = []
    for con_id, ratio, action in legs:
        leg = ComboLeg()
        leg.conId = con_id
        leg.ratio = abs(ratio)
        leg.action = action.upper()
        leg.exchange = "SMART"
        combo.comboLegs.append(leg)
    return combo


def conditions_to_evaluator_config(conditions: Sequence[ConditionConfig]) -> List[Dict[str, Any]]:
    """
    Adapt the YAML entry conditions to the framework ``EntryConditionEvaluator`` format.

    - ``underlying_intraday_move``: ``direction`` up/down and ``threshold`` in percent of
      today's open (``unit: points`` is not supported).
    - ``SMA``: ``period`` of the daily SMA; ``direction`` up = price above, down = below.
    - ``VIX``: ``threshold`` level; ``direction`` up = VIX at or above, down = at or below.
    """
    adapted: List[Dict[str, Any]] = []
    for index, cond in enumerate(conditions, start=1):
        name = f"{cond.type}_{index}"
        if cond.direction not in ("up", "down"):
            raise ValueError(f"Condition '{name}': direction must be 'up' or 'down'")
        up = cond.direction == "up"

        if cond.type == "underlying_intraday_move":
            if cond.threshold is None:
                raise ValueError(f"Condition '{name}': threshold is required")
            if cond.unit not in (None, "percent"):
                raise ValueError(f"Condition '{name}': unit '{cond.unit}' is not supported, use percent")
            move = abs(cond.threshold) / 100.0
            adapted.append({
                "name": name, "type": cond.type,
                "threshold": move if up else -move, "operator": ">=" if up else "<=",
            })
        elif cond.type == "SMA":
            if cond.period is None:
                raise ValueError(f"Condition '{name}': period is required")
            if cond.timeframe not in (None, "daily"):
                raise ValueError(f"Condition '{name}': timeframe '{cond.timeframe}' is not supported, use daily")
            adapted.append({"name": name, "type": cond.type, "period": cond.period, "operator": ">" if up else "<"})
        elif cond.type == "VIX":
            if cond.threshold is None:
                raise ValueError(f"Condition '{name}': threshold is required")
            adapted.append({
                "name": name, "type": cond.type,
                "threshold": cond.threshold, "operator": ">=" if up else "<=",
            })
        else:
            raise ValueError(f"Condition '{name}': unknown type '{cond.type}'")
    return adapted


def parse_session_close(liquid_hours: str, time_zone_id: str, expiry: str) -> Optional[datetime]:
    """
    Closing time of the trading session on ``expiry`` (YYYYMMDD) from IB ``liquidHours``
    ("20261103:0930-20261103:1600;20261104:CLOSED;..."), or None when IB does not list that
    day (or the time zone is unknown). Early closes show up here as an earlier end time.
    """
    try:
        tz = pytz.timezone(time_zone_id)
    except pytz.UnknownTimeZoneError:
        return None
    closes: List[datetime] = []
    for session in (liquid_hours or "").split(";"):
        if "-" not in session:
            continue
        _, end = session.split("-", 1)
        end_date, _, end_time = end.partition(":")
        if end_date != expiry or len(end_time) != 4 or not end_time.isdigit():
            continue
        naive = datetime.strptime(f"{end_date}{end_time}", "%Y%m%d%H%M")
        closes.append(tz.localize(naive))
    return max(closes) if closes else None
