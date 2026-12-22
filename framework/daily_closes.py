"""
Daily close series

Fetches daily bars of a contract from IB and keeps only *closed* days, so indicators and
"previous close" comparisons never see an unfinished bar.

A bar dated ``today`` or later is treated as unfinished and dropped. ``today`` is passed in
by the caller (for example the current date in Europe/Berlin), so the helper has no clock
or time zone of its own. After a holiday the last available close is simply the last bar.
"""

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, List, Optional


@dataclass(frozen=True)
class DailyCloseSeries:
    """Closed daily bars, oldest first."""

    dates: List[date] = field(default_factory=list)
    closes: List[float] = field(default_factory=list)

    def __len__(self) -> int:
        return len(self.closes)

    @property
    def last_close(self) -> Optional[float]:
        """Close of the most recent closed day."""
        return self.closes[-1] if self.closes else None

    @property
    def previous_close(self) -> Optional[float]:
        """Close of the closed day before the most recent one."""
        return self.closes[-2] if len(self.closes) >= 2 else None


def closed_daily_series(bars: List[Any], today: date) -> DailyCloseSeries:
    """Build a series from IB bars (``.date``, ``.close``), dropping bars dated ``today`` or later."""
    dates: List[date] = []
    closes: List[float] = []
    for bar in bars:
        bar_date = bar.date.date() if isinstance(bar.date, datetime) else bar.date
        if bar_date >= today:
            continue
        dates.append(bar_date)
        closes.append(float(bar.close))
    return DailyCloseSeries(dates, closes)


async def fetch_daily_closes(
    ib: Any,
    contract: Any,
    today: date,
    duration: str = "3 Y",
    what_to_show: str = "TRADES",
    use_rth: bool = True,
) -> DailyCloseSeries:
    """Request daily bars for a qualified contract and return the closed days."""
    bars = await ib.reqHistoricalDataAsync(
        contract,
        endDateTime="",
        durationStr=duration,
        barSizeSetting="1 day",
        whatToShow=what_to_show,
        useRTH=use_rth,
    )
    return closed_daily_series(list(bars or []), today)
