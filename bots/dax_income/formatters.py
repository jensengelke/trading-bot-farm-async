"""
Telegram message texts of the DAX Income bot (HTML parse mode).

Only the strategy facts the user needs to decide are shown; the numbers come from the bot.
"""

from datetime import datetime
from typing import Any, Iterable, List, Optional

from framework.telegram_client import escape_html
from bots.dax_income.logic import Candidate, EntryCheck, Hedge, trade_string


def _fmt_delta(delta: Optional[float]) -> str:
    return f"{delta:+.3f}" if delta is not None else "n/a"


def _fmt_credit(value: Optional[float]) -> str:
    return f"{value:.2f}" if value is not None else "n/a"


def format_conditions(check: EntryCheck) -> str:
    lines = ["<b>Entry conditions:</b>"]
    for text, passed in check.rows:
        lines.append(f"{'✅' if passed else '❌'} {escape_html(text)}")
    return "\n".join(lines)


def format_positions(position_lines: Iterable[str]) -> str:
    lines = list(position_lines)
    if not lines:
        return "<b>Open positions:</b> none"
    return "<b>Open positions:</b>\n" + "\n".join(f"• {escape_html(line)}" for line in lines)


def format_tranche_proposal(
    now: datetime,
    spot: Optional[float],
    quantity: int,
    net_liquidation: Optional[float],
    check: EntryCheck,
    candidates: List[Candidate],
    min_credit: float,
    position_lines: Iterable[str],
    valid_seconds: float,
    note: str = "",
    symbol: str = "DAX",
) -> str:
    spot_text = f"{spot:,.1f}" if spot else "n/a"
    nav_text = f"{net_liquidation:,.0f}" if net_liquidation is not None else "n/a"
    lines = [
        f"📈 <b>DAX Income proposal</b> {now.strftime('%Y-%m-%d %H:%M')}",
        f"DAX {spot_text} | Contracts: {quantity} (net liquidation {nav_text})",
        "",
        format_conditions(check),
        "",
        "<b>Candidates (best first):</b>",
    ]
    for number, c in enumerate(candidates, start=1):
        below = " ⚠️ below minimum credit" if c.credit is not None and c.credit < min_credit - 1e-9 else ""
        same_expiry = f" - same expiry {-c.same_expiry_points}" if c.same_expiry_points else ""
        lines.append(
            f"{number}. {c.label} | Δ {_fmt_delta(c.short_delta)} | credit {_fmt_credit(c.credit)}"
            f"{below} | score {c.score} (term {c.term_points} + strike {c.strike_points}{same_expiry})"
        )
        legs = trade_string(symbol, [
            (True, c.expiry, c.short_strike, quantity, c.short_mid),
            (False, c.expiry, c.long_strike, quantity, c.long_mid),
        ])
        if legs:
            lines.append(f"<code>{escape_html(legs)}</code>")
    lines += ["", format_positions(position_lines), "",
              f"Accept is valid {valid_seconds:.0f} s after the last refresh."]
    if note:
        lines += ["", note]
    return "\n".join(lines)


def format_hedge_proposal(
    now: datetime,
    spot: Optional[float],
    hedge: Hedge,
    tranche_contracts: int,
    warn_above: int,
    position_lines: Iterable[str],
    valid_seconds: float,
    note: str = "",
    symbol: str = "DAX",
) -> str:
    spot_text = f"{spot:,.1f}" if spot else "n/a"
    debit = f"{hedge.debit:.2f}" if hedge.debit is not None else "n/a"
    lines = [
        f"🛡 <b>DAX Income hedge proposal</b> {now.strftime('%Y-%m-%d %H:%M')}",
        f"DAX {spot_text}",
        "",
        f"Put butterfly {hedge.label}",
        f"Buy 1 combo | debit (mid) {debit}",
    ]
    if len(hedge.mids) == 3:
        legs = trade_string(symbol, [
            (False, hedge.expiry, hedge.atm_strike, 1, hedge.mids[0]),
            (True, hedge.expiry, hedge.short_strike, 2, hedge.mids[1]),
            (False, hedge.expiry, hedge.long_strike, 1, hedge.mids[2]),
        ])
        if legs:
            lines.append(f"<code>{escape_html(legs)}</code>")
    lines += [
        "",
        format_positions(position_lines),
    ]
    if tranche_contracts > warn_above:
        lines += ["", f"⚠️ Tranches hold {tranche_contracts} contracts (more than {warn_above}): "
                      "one butterfly is probably too small."]
    lines += ["", f"Accept is valid {valid_seconds:.0f} s after the last refresh."]
    if note:
        lines += ["", note]
    return "\n".join(lines)


def format_alarm(vix9d: float, vix: float, position_lines: Iterable[str]) -> str:
    return "\n".join([
        "🚨 <b>Alarm, close all your open positions at tomorrow's open.</b>",
        f"VIX9D closed at {vix9d:.2f}, above VIX at {vix:.2f}.",
        "",
        format_positions(position_lines),
    ])


def format_position_line(
    kind: str, label: str, quantity: Any, status: str, entry_price: Optional[float]
) -> str:
    price = f" @ {entry_price:.2f}" if entry_price is not None else ""
    return f"{kind} {label} x{quantity} [{status}]{price}"
