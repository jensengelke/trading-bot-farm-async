"""
Exchange-aware entry scheduler.

Manages trading day qualification, fixed schedules, and Phase 1 floating entry windows
in America/New_York timezone. Ensures atomic consumption using entry_latches: a floating
entry is consumed once per trading day, every fixed entry time is consumed once per day
(several listed times are several entries).
"""

from datetime import datetime
import logging
from typing import Any, Dict, List, Optional, Tuple
import pytz

from bots.optionomega.config import EntryConfig
from framework.position_manager import PositionManager

NY_TZ = pytz.timezone("America/New_York")
DAY_ABBRS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


class EntryScheduler:
    """Evaluates whether an entry can and should be attempted for a bot."""

    def __init__(self, bot_id: str, entry_config: EntryConfig, position_manager: PositionManager, logger: logging.Logger):
        self.bot_id = bot_id
        self.config = entry_config
        self.position_manager = position_manager
        self.logger = logger

    def get_ny_now(self) -> datetime:
        return datetime.now(NY_TZ)

    def get_ny_date_str(self, dt: Optional[datetime] = None) -> str:
        d = dt or self.get_ny_now()
        return d.strftime("%Y-%m-%d")

    def get_ny_time_str(self, dt: Optional[datetime] = None) -> str:
        d = dt or self.get_ny_now()
        return d.strftime("%H:%M")

    def is_scheduled_day(self, dt: Optional[datetime] = None) -> bool:
        """Check whether dt qualifies under configured frequency and blackout dates."""
        d = dt or self.get_ny_now()
        date_str = self.get_ny_date_str(d)

        # Blackout dates
        if date_str in (self.config.blackout_dates or []):
            return False

        freq = self.config.frequency
        if freq.type == "daily":
            # Monday through Friday
            return d.weekday() < 5
        elif freq.type == "weekly":
            day_name = DAY_ABBRS[d.weekday()]
            return day_name in (freq.days or [])
        elif freq.type == "specific_dates":
            return date_str in (freq.dates or [])
        elif freq.type == "monthly":
            # For simplicity, monthly trading days can be configured with specific dates
            return True
        return False

    def _latch_key(self, d: datetime) -> str:
        """
        Key of the entry latch (column trading_date): the New York date for a floating entry
        ("2026-12-22"), date and scheduled time for a fixed entry time ("2026-12-22 13:40").
        The scheduled time is the latest listed time that is not after d, so a cycle that
        crosses the minute boundary still consumes the slot it matched.
        """
        date_str = self.get_ny_date_str(d)
        floating = self.config.floating_entry
        if (floating and floating.enabled) or not self.config.times:
            return date_str
        time_str = self.get_ny_time_str(d)
        slot = max((t for t in self.config.times if t <= time_str), default=time_str)
        return f"{date_str} {slot}"

    def can_attempt_entry(self, dt: Optional[datetime] = None) -> Tuple[bool, str]:
        """
        Check if bot is eligible to evaluate conditions and attempt entry.
        Does NOT consume the latch yet.
        """
        d = dt or self.get_ny_now()
        date_str = self.get_ny_date_str(d)
        time_str = self.get_ny_time_str(d)

        if not self.is_scheduled_day(d):
            return False, f"Date {date_str} is not a scheduled trading day"

        floating = self.config.floating_entry
        if floating and floating.enabled:
            if self.position_manager.is_entry_latched(self.bot_id, self._latch_key(d)):
                return False, f"Entry already consumed/latched for trading date {date_str}"
            if time_str < floating.min_time or time_str > floating.max_time:
                return False, f"Time {time_str} is outside floating window [{floating.min_time}, {floating.max_time}]"
            return True, f"Within floating window [{floating.min_time}, {floating.max_time}]"

        # Fixed entry times: every listed time is its own entry, consumed once per day
        if self.config.times:
            if time_str not in self.config.times:
                return False, f"Time {time_str} does not match any scheduled times {self.config.times}"
            if self.position_manager.is_entry_latched(self.bot_id, self._latch_key(d)):
                return False, f"Entry already consumed/latched for {date_str} {time_str}"
            return True, f"Matched scheduled time {time_str}"

        return False, "No valid floating window or fixed entry times configured"

    def consume_latch(self, trigger_reason: str, position_id: Optional[str] = None, dt: Optional[datetime] = None) -> bool:
        """
        Atomically persist the entry latch (floating: today, fixed: today's matched time) BEFORE
        order strike selection or submission.
        Returns True if latch was successfully acquired, False if already consumed.
        """
        key = self._latch_key(dt or self.get_ny_now())
        latched = self.position_manager.consume_entry_latch(
            self.bot_id, key, trigger_reason=trigger_reason, position_id=position_id
        )
        if latched:
            self.logger.info(f"Consumed entry latch for bot {self.bot_id} on {key}: {trigger_reason}")
        else:
            self.logger.warning(f"Failed to consume entry latch (already latched) for {self.bot_id} on {key}")
        return latched
