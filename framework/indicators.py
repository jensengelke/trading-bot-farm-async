"""
Technical indicators

Pure functions on a sequence of closing prices (oldest first). They reproduce the
TradingView / Pine Script definitions:

- ``sma``: ``ta.sma``, plain mean of the last ``period`` values.
- ``ema``: ``ta.ema``, ``alpha = 2 / (period + 1)``, seeded with the SMA of the first
  ``period`` values.
- ``rsi``: ``ta.rsi``, Wilder smoothing (``ta.rma``, ``alpha = 1 / period``, seeded with
  the SMA of the first ``period`` gains/losses) over the bar-to-bar changes.

Each function returns the value for the last element, or ``None`` when there are not
enough values. The functions do not decide which bars are closed; pass closed bars only
(see ``framework/daily_closes.py``).
"""

from typing import Optional, Sequence


def sma(values: Sequence[float], period: int) -> Optional[float]:
    """Simple moving average of the last ``period`` values."""
    _check_period(period)
    if len(values) < period:
        return None
    return sum(values[-period:]) / period


def ema(values: Sequence[float], period: int) -> Optional[float]:
    """Exponential moving average as ``ta.ema`` (SMA seed, ``alpha = 2 / (period + 1)``)."""
    _check_period(period)
    if len(values) < period:
        return None
    alpha = 2.0 / (period + 1)
    result = sum(values[:period]) / period
    for value in values[period:]:
        result = alpha * value + (1 - alpha) * result
    return result


def rsi(values: Sequence[float], period: int = 14) -> Optional[float]:
    """Relative strength index as ``ta.rsi`` (Wilder smoothing). Needs ``period + 1`` values."""
    _check_period(period)
    if len(values) < period + 1:
        return None
    changes = [b - a for a, b in zip(values, values[1:])]
    gains = [max(c, 0.0) for c in changes]
    losses = [max(-c, 0.0) for c in changes]
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for gain, loss in zip(gains[period:], losses[period:]):
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
    if avg_loss == 0:
        return 100.0
    if avg_gain == 0:
        return 0.0
    return 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)


def _check_period(period: int) -> None:
    if period < 1:
        raise ValueError("period must be >= 1")
