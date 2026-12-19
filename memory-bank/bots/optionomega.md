# Bot: `optionomega`

Live runtime modelled on OptionOmega backtest settings: multi-leg strategies (calendars, diagonals, condors, butterflies, verticals, ratio spreads) with strict configuration, floating entry windows, broker GTC exits and a deadline close.

**Status: skeleton.** Configuration, pricing and the framework services it relies on are done and tested. The bot's trading loop is not.

- Code: `bots/optionomega/bot.py` (146 lines), `config.py` (`OptionOmegaBotConfig`, strict nested models, `extra: forbid`), `pricing.py`, `settings_report.py`.
- Docs: [`docs/optionomega.md`](../../docs/optionomega.md) (parameters), [`docs/optionomega_bot_plan.md`](../../docs/optionomega_bot_plan.md) (design, phases, open points), `docs/fixtures/optionomega_calendar_example.yaml`.
- Tests: `tests/test_optionomega_config.py` (10), `test_optionomega_pricing.py` (9), `test_optionomega_services.py` (8), `test_optionomega_bot.py` (1, lifecycle only).

## What works

- `config.py`: rejects `backtest_only` and any slippage keys; validates unique leg ids, acyclic parent offsets, stop-loss stop-limit offset, mutually exclusive premium filter families, floating window times, first-expiry policy.
- `pricing.py`: canonical P/L (`M - E`), target marks (`percent`, `fixed_premium`, `closing_premium`), tick rounding, premium filters, entry limit constraint, slippage measurement.
- Framework services used: `MarketDataService`, `EntryScheduler`, `LimitChaser`, `BrokerExitOrders`, `PositionMonitor`, `OrderService` (see [framework.md](../framework.md)).

## What the bot class does today

`start()` connects, attaches `OrderService`, registers a protection-rejected listener (sets `_protection_failed`, which halts further entries), builds the services, then loops every `exit.monitoring.interval_seconds`:

1. `_evaluate_positions()`: for `OPEN` positions asks `PositionMonitor.should_close_for_deadline`. **If true it only logs** "deadline close flagged". `execute_managed_exit` is never called.
2. `_evaluate_entry()`: checks `max_open_positions`, `EntryScheduler.can_attempt_entry()`, then consumes the daily latch and logs. **It does not evaluate entry conditions, select strikes, build a combo, chase an entry, or place broker exits.** The latch is consumed with no position, so a day's entry is lost.

`stop()` cancels unprotected orders.

## Remaining work (Phase 1 of the plan)

Strike selection (delta, offset, underlying offset, fixed), combo contract construction, entry conditions, `LimitChaser.chase_entry`, `BrokerExitOrders.place_protective_exits`, wiring `execute_managed_exit` for deadline and soft exits, paper validation of BAG/OCA acceptance (release gate in the plan). Phase 2: manual close via an `orderRef` convention. Do not enable this bot in `config/live` until done.
