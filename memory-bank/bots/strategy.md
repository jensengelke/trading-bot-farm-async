# Bot: `strategy`

Multi-leg option spread entry on a schedule, with GTC bracket orders. Used live as `strategy_fkk` (SPX, 0 DTE, put spread) and `strategy_jadelizzard` (XSP, 7 DTE, one put leg and two call legs). Older variants, now disabled as `.bak` files, were butterflies and "no risk to the upside" spreads.

- Code: `bots/strategy/bot.py` (1058 lines), `bots/strategy/config.py` (`StrategyBotConfig`, `extra: forbid`).
- Docs: [`docs/strategy.md`](../../docs/strategy.md) (parameters, examples, pricing conventions), [`docs/butterfly.md`](../../docs/butterfly.md) (older butterfly write-up), [`docs/entry_conditions.md`](../../docs/entry_conditions.md).
- Tests: `tests/test_strategy_bot.py` (connection loss only, 20); the rest is covered indirectly by `tests/test_order_service.py`.

## Behaviour

1. `start()` connects through the shared manager (waits for Gateway at farm start), calls `order_service.attach(ib)`, then loops `_run_scheduled_cycle()`.
2. A cycle computes the next time from `entry_days` and `entry_times` in `timezone`, sleeps in 10 s steps (checking `_stop_requested`), then runs `_execute_trading_logic()`.
3. Trading logic (strike modes per leg: `underlying_offset` = price + offset, `leg_offset` = parent leg strike + offset, `delta` = `find_option_by_delta`): evaluate `entry_conditions` (SMA, `underlying_intraday_move`, VIX; skipped with a log line if `test_mode`), resolve the underlying and expiry (`dte`, `use_exact_dte`), pick strikes per leg (delta search via `find_option_by_delta`, or offsets), build option contracts (SPX vs SPXW trading class resolved), sample combo mid prices for `mid_price_monitoring_period`, apply `min_premium`/`max_premium`, place a limit combo order via `OrderService`, step the price up to `max_price_adjustments` times every `price_adjustment_wait_seconds` by the combo `min_tick`, then place bracket orders (`_place_bracket_orders`: take profit LMT and stop loss STP from `takeprofit_factor` and `stoploss_factor` times the entry premium; `null` means no order; GTC, `outsideRth=True`).
4. `stop()` calls `order_service.cancel_unprotected_orders`, which keeps `takeprofit` and `stoploss` orders.

## Connection loss (2026-12-20)

The bot survives a Gateway restart or socket drop; the shared reconnect loop does the reconnecting, the bot only waits for it and re-finds its order.

- **Between entries:** nothing to do; the scheduled sleep goes on and the next entry uses the restored connection.
- **At an entry time with the connection down:** `_execute_trading_logic` waits up to `ENTRY_CONNECTION_WAIT_SECONDS` (300 s) for `ib_connection_manager.is_connected()`, then evaluates conditions and prices on the live connection. After that it skips the entry (error logged); the next scheduled time is not delayed.
- **While sampling mid prices:** if the connection drops, the entry is skipped (the tickers are frozen after a drop and must not set a price).
- **While chasing the opening order** (`_place_strategy_order`): each wait round first calls `_current_trade`, which waits for the connection and looks the order up by `orderRef` in `ib.trades()`. `ib_async` replaces the `Trade` object on a drop, so the old one stays `Inactive` forever; the replayed one carries the real status. A working order is modified on the new object; a `Filled` one ends the chase; an order IB no longer knows ends the chase with an error (check the account by hand). The chase has a deadline of `price_adjustment_wait_seconds * (max_price_adjustments + 1)` plus `CHASE_DEADLINE_GRACE_SECONDS` (15 s) from placing the order: if the connection comes back later and the order is still working, it is **cancelled** instead of chased (no stale price after a long outage, for example 2FA). A fill is always honoured, also after the deadline. Cancelling needs the connection too: while the connection is down the order stays working at IB at its last price (`DAY`).
- **After a fill:** the bracket orders wait for the connection. A fill with no `avgFillPrice` (reported without price after an outage) logs `critical` and places **no** brackets, because their prices derive from it: protect that position by hand.
- Tests: `tests/test_strategy_bot.py` (20). Checked on the real `live` Gateway on 2026-12-20 (Sunday): a GTC limit BUY 1 IBM @ 270.00 (market about 277/280, cannot fill) was placed through `OrderService`, the client socket was aborted, and `IBConnectionManager` reconnected. During the outage the order stayed `PreSubmitted` on IB's book (seen from a second client) while the old `Trade` was `Inactive` and the DB showed the position `CANCELLED`. `_current_trade` returned a **new** `Trade` object with the same `permId` and `PreSubmitted`; the sync set the position back to `ENTRY_PENDING`; `modify_order` to 270.05 and `cancel_order` worked on the new object (IB's book confirmed both). Not covered: a real Gateway restart (only the client socket was dropped), a fill during the outage, and the full `_place_strategy_order` loop (the steps were driven by hand). SPX options could not be used: IB rejected them with error 201 (account must verify the product in Client Portal, `transmit=False` orders never reach IB's book).

## State and persistence

- Position is created by `order_service.create_position(...)` with its legs and `exit_conditions` (stored on the in-memory `VirtualPosition`, not in the database).
- Schema v4 (`ENTRY_PENDING` then `OPEN` then `CLOSED`). Fills and commissions are persisted by `OrderService`.

## Known issues and notes

- `exit_conditions` are validated and an `ExitConditionEvaluator` is built in `__init__`, but nothing evaluates it. The framework side is ready; later strategies will use it.
- Imports `LimitOrder`, `StopOrder`, `MarketOrder` from `ib_async.order` (`bots/strategy/bot.py:11`), which `ib_async` 3.x removed. See backlog.
- Premium sign: credits are negative. `strategy_fkk` sets `max_premium: -1.30` for "at least 1.30 credit"; `strategy_jadelizzard` sets `min_premium: -3.50` and `max_premium: -2.50` (a 2.50 to 3.50 credit band). See [`docs/strategy.md`](../../docs/strategy.md) section 4.
- Uses `ib.errorEvent -= self._on_ib_error` in `stop()` although it never subscribed; harmless.
