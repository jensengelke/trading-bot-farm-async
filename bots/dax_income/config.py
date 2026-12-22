"""
DAX Income bot configuration schema.

Defaults follow docs/DAX_Income_strategy.md (the last section wins).
"""

import re
from typing import Literal, Optional
from pydantic import BaseModel, Field, field_validator

_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


class DaxIncomeConfig(BaseModel):
    """Configuration schema for the DAX Income bot."""
    type: Literal["dax_income"] = Field(..., description="Bot type identifier")
    name: Optional[str] = Field(default="DAX Income", description="Optional bot display name")
    connection: str = Field(
        default="default",
        description="Telegram connection name in .secret-config.yaml. The bot polls getUpdates "
                    "with this token, so no other reader may use it.",
    )
    account: Optional[str] = Field(default=None, description="Account ID (defaults to connection.selected_account)")

    # Instrument
    symbol: str = Field(default="DAX")
    exchange: str = Field(default="EUREX")
    currency: str = Field(default="EUR")
    trading_class: str = Field(default="ODAX")
    multiplier: float = Field(default=5.0)
    combo_exchange: str = Field(default="SMART", description="Exchange of the combo (BAG) contract")
    market_data_type: int = Field(default=3, description="3 = live where subscribed, delayed otherwise")
    timezone: str = Field(default="Europe/Berlin")

    # Schedule (local time, see timezone)
    proposal_time: str = Field(default="10:00", description="Earliest time of the daily proposal")
    proposal_cutoff: str = Field(default="17:00", description="No new proposals from this time on")
    vix_alarm_time: str = Field(default="22:30", description="Evening time of the VIX alarm check (after the US close)")
    loop_interval_seconds: float = Field(default=30.0, gt=0)
    poll_timeout_seconds: int = Field(default=20, ge=0, description="Long-poll timeout of getUpdates")

    # Entry conditions
    vdax_max: float = Field(default=30.0)
    rsi_period: int = Field(default=14, ge=1)
    rsi_min: float = Field(default=30.0)
    rsi_max: float = Field(default=70.0)
    ema_fast: int = Field(default=50, ge=1)
    ema_slow: int = Field(default=200, ge=1)
    max_tranches: int = Field(default=4, ge=1, description="Tranches in the market at the same time")

    # Candidate selection
    delta_min: float = Field(default=0.095, gt=0)
    delta_max: float = Field(default=0.11, gt=0)
    wing_width: float = Field(default=250.0, gt=0)
    min_credit: float = Field(default=11.60, description="Minimum credit (mid) per spread in index points")
    min_dte: int = Field(default=7, ge=1)
    max_weeks: int = Field(default=4, ge=1, description="Latest Friday: this many weeks after the current week")
    max_candidates: int = Field(default=5, ge=1)
    price_tick: float = Field(default=0.1, gt=0, description="Tick used to round combo limit prices")
    nav_per_contract: float = Field(default=25000.0, gt=0)
    take_profit_price: float = Field(default=1.0, gt=0, description="Take profit: buy the spread back at this price")
    accept_valid_seconds: float = Field(default=300.0, gt=0)

    # Hedge (put butterfly)
    hedge_target_dte: int = Field(default=30, ge=1)
    hedge_short_pct: float = Field(default=5.0, gt=0)
    hedge_long_pct: float = Field(default=8.0, gt=0)
    hedge_strike_step: float = Field(default=50.0, gt=0)
    hedge_warn_contracts: int = Field(default=6, ge=1)

    model_config = {
        "extra": "forbid",
        "str_strip_whitespace": True,
    }

    @field_validator("proposal_time", "proposal_cutoff", "vix_alarm_time")
    @classmethod
    def _check_hhmm(cls, value: str) -> str:
        if not _HHMM.match(value):
            raise ValueError(f"'{value}' is not a time in HH:MM format")
        return value
