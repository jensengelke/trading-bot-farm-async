# Bot: `strategy`

Multi-leg option spread entry on a schedule, with GTC bracket orders. Used live as `strategy_fkk` (SPX, 0 DTE, put spread) and `strategy_jadelizzard` (XSP, 7 DTE, one put leg and two call legs). Older variants, now disabled as `.bak` files, were butterflies and "no risk to the upside" spreads.

- Code: `bots/strategy/bot.py` (1058 lines), `bots/strategy/config.py` (`StrategyBotConfig`, `extra: forbid`).
- Docs: [`docs/strategy.md`](../../docs/strategy.md) (parameters, examples, pricing conventions), [`docs/butterfly.md`](../../docs/butterfly.md) (older butterfly write-up), [`docs/entry_conditions.md`](../../docs/entry_conditions.md).
- Tests: none dedicated. Covered indirectly by `tests/test_order_service.py`.

## Behaviour

1. `start()` connects through the shared manager, calls `order_service.attach(ib)`, then loops `_run_scheduled_cycle()`.
2. A cycle computes the next time from `entry_days` and `entry_times` in `timezone`, sleeps in 10 s steps (checking `_stop_requested`), then runs `_execute_trading_logic()`.
3. Trading logic (strike modes per leg: `underlying_offset` = price + offset, `leg_offset` = parent leg strike + offset, `delta` = `find_option_by_delta`): evaluate `entry_conditions` (SMA, `underlying_intraday_move`, VIX; skipped with a log line if `test_mode`), resolve the underlying and expiry (`dte`, `use_exact_dte`), pick strikes per leg (delta search via `find_option_by_delta`, or offsets), build option contracts (SPX vs SPXW trading class resolved), sample combo mid prices for `mid_price_monitoring_period`, apply `min_premium`/`max_premium`, place a limit combo order via `OrderService`, step the price up to `max_price_adjustments` times every `price_adjustment_wait_seconds` by the combo `min_tick`, then place bracket orders (`_place_bracket_orders`: take profit LMT and stop loss STP from `takeprofit_factor` and `stoploss_factor` times the entry premium; `null` means no order; GTC, `outsideRth=True`).
4. `stop()` calls `order_service.cancel_unprotected_orders`, which keeps `takeprofit` and `stoploss` orders.

## State and persistence

- Position is created by `order_service.create_position(...)` with its legs and `exit_conditions` (stored on the in-memory `VirtualPosition`, not in the database).
- Schema v4 (`ENTRY_PENDING` then `OPEN` then `CLOSED`). Fills and commissions are persisted by `OrderService`.

## Known issues and notes

- `exit_conditions` are validated and an `ExitConditionEvaluator` is built in `__init__`, but nothing evaluates it. The framework side is ready; later strategies will use it.
- Imports `LimitOrder`, `StopOrder`, `MarketOrder` from `ib_async.order` (`bots/strategy/bot.py:11`), which `ib_async` 3.x removed. See backlog.
- Premium sign: credits are negative. `strategy_fkk` sets `max_premium: -1.30` for "at least 1.30 credit"; `strategy_jadelizzard` sets `min_premium: -3.50` and `max_premium: -2.50` (a 2.50 to 3.50 credit band). See [`docs/strategy.md`](../../docs/strategy.md) section 4.
- Uses `ib.errorEvent -= self._on_ib_error` in `stop()` although it never subscribed; harmless.
