# Bot: `optionomega`

Live runtime modelled on OptionOmega backtest settings: multi-leg strategies (calendars, diagonals, condors, butterflies, verticals, ratio spreads) with strict configuration, floating entry windows, broker GTC exits and a deadline close.

**Status: unit-tested and run on the paper instance `demo` (2026-12-22), not enabled in `config/bot`.** Do not enable it there before the release gate is closed (below). **Paper results 2026-12-22 (XSP calendar: sell 0 DTE put, buy 1 DTE put, delta strike, `exit` deadline close):** the BAG limit order is accepted with `SMART` once the orders carry `tif="DAY"` (first attempts failed with IB error 10052 "Invalid time in force:Empty"; fixed in `LimitChaser`); delta strike selection, mid sampling, the premium filter (a debit needs `min_debit_for_open`/`max_debit_for_open`, a credit-only filter skips it), the per-time entry latch, the GTC take profit and stop loss after the fill and the deadline close all ran. The deadline close needed two chase rounds: round 1 ended at the natural bid sampled at the start while the market fell further, round 2 (next cycle, `close#2`) sampled again and filled at once. The false `PROTECTION REJECTED` after the framework's own cancels was fixed (see [framework.md](framework.md)). **Not seen yet:** a take profit or stop loss filling by itself with the OCA sibling cancelled, a restart with an open position (the replay after a restart or reconnect set the closed position to `NEEDS_RECONCILIATION`, a framework bug in [framework.md](framework.md), known gaps), a `test_mode` run, several entry times with `max_open_positions` above 1. The paper instance `demo` has a fully commented sample, `config/demo/optionomega_demo.yaml` (setup: [`docs/linux-containers.md`](../../docs/linux-containers.md), "Demo instance (paper trading)").

- Code: `bots/optionomega/bot.py` (trading loop), `selection.py` (pure helpers), `config.py` (`OptionOmegaBotConfig`, strict nested models, `extra: forbid`), `pricing.py`, `settings_report.py`.
- Docs: [`docs/optionomega.md`](../../docs/optionomega.md) (parameters), [`docs/optionomega_bot_plan.md`](../../docs/optionomega_bot_plan.md) (design, phases, open points), `docs/fixtures/optionomega_calendar_example.yaml`.
- Tests: `tests/test_optionomega_config.py`, `test_optionomega_pricing.py`, `test_optionomega_selection.py`, `test_optionomega_services.py`, `test_optionomega_bot.py` (strike selection with a fake delta model, entry and exit orchestration on a temporary database with a mocked IB).

## What works

- `config.py`: rejects `backtest_only` and any slippage keys; validates unique leg ids, acyclic parent offsets, stop-loss stop-limit offset and `trigger_method` (`TRIGGER_METHODS`), mutually exclusive premium filter families, floating window times, first-expiry policy.
- `pricing.py`: canonical P/L (`M - E`), target marks (`percent`, `fixed_premium`, `closing_premium`), tick rounding, premium filters, entry limit constraint, slippage measurement.
- Framework services used: `MarketDataService`, `EntryScheduler`, `LimitChaser`, `BrokerExitOrders`, `PositionMonitor`, `OrderService` (see [framework.md](../framework.md)).

## What the bot class does

`start()` connects, attaches `OrderService`, registers a protection-rejected listener (sets `_protection_failed`, which halts further entries), builds the services, then loops every `exit.monitoring.interval_seconds` (woken at the next multiple of the interval when `align_to_minute`). A cycle is skipped while IB is disconnected. `managed_exits` is not supported: a non-empty list fails bot creation.

1. `_evaluate_positions()`, for every `OPEN` position of the bot:
   - `PositionMonitor.should_close_for_deadline` true: `_close_position` samples the combo quote (same `quote_filter` as entry; no valid quote postpones to the next cycle) and calls `execute_managed_exit` (cancels the broker TP/SL, soft-exit chase from mid toward the natural bid). If it ends unfilled the position goes back to `OPEN` (retried next cycle while the window lasts, CRITICAL log); a partly filled close sets `NEEDS_RECONCILIATION` (CRITICAL).
   - otherwise `_ensure_protection`: when no TP/SL order is working (fresh fill, or a restart found an open position), places them with `BrokerExitOrders.place_protective_exits` using the stored `signed_entry_price`. A failure sets `_protection_failed` (CRITICAL, entries halted; no automatic retry).
2. `_evaluate_entry()`: `max_open_positions`, `EntryScheduler.can_attempt_entry()`, underlying `last` price (none = conditions cannot fire), the entry conditions, **then** the latch is consumed (floating: once per day; fixed times: once per day and listed time, so five times can open five positions; a skipped or failed selection still uses that day or time), then `_enter`:
   - `_select_legs`: option chain from `reqSecDefOptParamsAsync` (trading class `SPXW` for SPX, otherwise the ticker); expiration per leg = nearest to `dte` (exact with `use_exact_dte`, never in the past); strikes: `delta` by bisection over the listed strikes using `modelGreeks` (strikes that do not exist or have no greeks are dropped), `underlying_offset` and non-exact `offset` rounded to `round_strikes_to_nearest` and snapped to the nearest listed strike, `fixed_strike` and exact `offset` must be listed. Legs resolve parents first.
   - combo tick = coarsest `minTick` of the legs (at least 0.01); with the first-expiry close enabled the cutoff of the first-expiring legs is the session close on that date from IB `liquidHours` (early closes included); if it cannot be resolved the entry is rejected, no time is invented.
   - anchor = mean combo mid over `mid_sampling_seconds` from valid leg quotes; skipped when outside the premium filters or when the profit target / stop loss cannot be computed at the anchor.
   - `test_mode`: stops here (logs the legs and the anchor, no position, no order).
   - creates the virtual position (legs, cutoffs, underlying price), `LimitChaser.chase_entry` (bounded by `max_adverse_price_change`), logs slippage against the anchor, then `_ensure_protection`. If the chase raises before any order was sent the position is set `CANCELLED`.

Entry conditions go through an adapter (`conditions_to_evaluator_config`) to the framework `EntryConditionEvaluator`: `underlying_intraday_move` (percent only, `direction` up = at least that much above today's open, down = at least that much below), `SMA` (daily; up = price above, down = below), `VIX` (up = at or above the level, down = at or below). `unit: points`, other timeframes and missing fields fail bot creation.

`stop()` cancels unprotected orders.

## Open

- Release gate: see Status for what ran on paper. Still to see on paper: take profit / stop loss fill with OCA cancel, restart with an open position, `test_mode`, several entry times per day. Then enabling in `config/bot`.
- `managed_exits` (soft exits other than the deadline) are not defined or built. Phase 2 of the plan: manual close via an `orderRef` convention.
- Known limits: the deadline close is only retried while the window lasts (after the cutoff the reconciler handles expiry); IB lists trading sessions only some days ahead, so with the first-expiry close enabled an entry whose first expiry is further out is rejected.
