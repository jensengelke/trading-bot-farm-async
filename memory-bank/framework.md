# Framework

Package `framework/`, entry point `trading_bot_farm.py`. Terms: see [glossary.md](glossary.md). Run and config: see [environment.md](environment.md).

## Architecture

```mermaid
flowchart TD
    main["trading_bot_farm.py<br/>CLI, signals, logging"] --> bm["BotManager<br/>discover, load, start, stop"]
    bm --> cfg["SystemConfig<br/>two-tier merge, Pydantic"]
    bm --> conn["IBConnectionManager<br/>one shared IB object"]
    conn --> err["ErrorDispatcher + RequestTracker<br/>reqId to bot"]
    bm --> bots["Bots (BotBase subclasses)<br/>strategy, optionomega, verify, telegram, dax_spread_observation"]
    bots --> os["OrderService"]
    bots --> svc["Services: MarketData, EntryScheduler,<br/>LimitChaser, BrokerExits, PositionMonitor"]
    os --> pm["PositionManager"]
    pm --> db[("SQLite data/*.db")]
    conn -. "IB socket" .-> gw["IB Gateway / TWS"]
```

Design choices: asyncio throughout (one thread, many timers and subscriptions, `ib_async` is async-native); bots are loaded dynamically by `type:` so a new bot needs no framework change and brings its own Pydantic config; one shared connection because IB allows one socket per client id and bots would otherwise collide; per-request error routing because a shared socket would echo every error into every bot log; virtual positions in SQLite because IB nets overlapping contracts (see [README.md](README.md)); instance directories keep ports, accounts and databases of `bot` and `main` apart so a test config cannot place live orders.

## Startup and lifecycle

1. `trading_bot_farm.py` parses `--config <dir>`, sets up logging (`LoggingConfig`, instance name = directory name), builds `SystemConfig` and `BotManager`, installs `loop.add_signal_handler` handlers (with `signal.signal` fallback on Windows) for SIGINT/SIGTERM that set an `asyncio.Event`, and waits with `asyncio.wait([run_task, shutdown_task], FIRST_COMPLETED)`. A `finally` block always calls `BotManager.stop_all_bots()` and shuts logging down.
2. `BotManager.discover_bots()` lists `*.yaml` in the instance directory (except `config.yaml` and `.secret-config.yaml`); `load_bot_class(type)` imports `bots.<type>.bot.Bot`.
3. `instantiate_bot` builds `Bot(bot_id, bot_config, system_config, ib_connection_manager)`. `BotBase.__init__` registers the bot's `_on_ib_error` with the `ErrorDispatcher`; the bot validates its own Pydantic model into `self.validated_config`. `start_bot` runs `bot.start()` as an asyncio task. A bot that fails to start is logged and skipped; the others continue.
4. In `start()` a bot calls `await self.ib_connection_manager.connect(host, port, client_id)` (values from `self.system_config.get("connection.host")`, `...port`, `...client_id`). The first caller creates the connection, later callers get the same `IB`. `get_ib_connection_manager()` returns the process-wide singleton.
5. Shutdown (`stop_all_bots`): for each bot `stop_bot` calls `bot.stop()`, cancels and awaits its task, then `bot.cleanup()` (clears its `RequestTracker` entries and unregisters its error handler). A bot must not disconnect the shared `IB`; its `stop()` cancels only unprotected orders, so `takeprofit` and `stoploss` orders stay at the broker. Finally `IBConnectionManager.disconnect()` closes the shared socket.

## Components

| Component | File | Responsibility |
|---|---|---|
| `SystemConfig` | `config/system_config.py` | Deep-merge `config.yaml` + `.secret-config.yaml`; Pydantic `ConfigModel` (`ConnectionConfig`, `DatabaseConfig`, telegram connections); dotted `get("a.b.c")` |
| `BotManager` | `bot_manager.py` | Discovery, instantiation, start/stop, run loop |
| `BotBase` | `bot_base.py` | Abstract `start`/`stop`, `cleanup`, `order_service` property (lazy, per database), `track_request`, `_on_ib_error` hook |
| `IBConnectionManager` | `ib_connection.py` | One `IB` for all bots (lock-protected `connect`), error dispatch registration, state (`connected`, `last_connected_at`, `last_disconnected_at`, `last_disconnect_reason`), waiting listeners |
| `RequestTracker` / `ErrorDispatcher` | `request_tracker.py` | reqId to bot mapping; IB `errorEvent` goes only to the owning bot. Bots must not subscribe to `ib.errorEvent` themselves. See [`docs/request_tracking.md`](../docs/request_tracking.md) |
| Logging | `logging_config.py`, `decorators.py` | Three log tiers per name, rotation to `backup-<ts>/`, `@trace_all_methods` |
| `PositionManager` | `position_manager.py` | SQLite access: `create_position`, `update_position`, `update_position_status`, `update_leg`, `get_position`, `get_position_by_order_ref`, `get_open_positions`, `get_active_position_count`, `get_position_legs`, latches (`consume_entry_latch`, `is_entry_latched`), bot versions, orders, fills, order events. `VirtualPosition` also carries `exit_conditions` and `initial_greeks` in memory only (not persisted), and compatibility accessors (`legs_data`, `expiration`, `opening_fill_price`) over the v4 columns |
| `PositionReconciler` | `reconciliation.py` | Compares virtual positions/legs against `ib.positions()`, handles option expiry (sets leg `EXPIRED`, position `CLOSED` or `PARTIALLY_EXPIRED`), manual broker closes (cancels orphan protective orders), marks mismatches as `NEEDS_RECONCILIATION`, provides background loop |
| `OrderService` | `order_service.py` | The only way bots place, modify and cancel orders. Builds `orderRef`, persists orders, fills, commissions and position status from IB events, handles overfill, cancel confirmation, listeners (`add_protection_rejected_listener`, `add_partial_fill_listener`), `attach`/`detach`/`sync_from_ib` (with position reconciliation), `cancel_unprotected_orders` at shutdown. Singleton per database path (`get_order_service`) |
| `db_schema.py` | | DDL and version check. Description: [`docs/schema/schema-v4.md`](../docs/schema/schema-v4.md) |
| `db_transfer.py` | | Export/import of all seven tables (`db_tool.py`) |
| `MarketDataService` | `market_data_service.py` | Reference-counted ticker subscriptions per contract, freshness check, spread mark and natural bid/ask |
| `EntryScheduler` | `entry_scheduler.py` | New York trading days, fixed times (each time is its own entry, latch per day and time) or floating window (one entry per day), atomic latch |
| `LimitChaser` | `limit_chaser.py` | `chase_entry` (bounded by `max_adverse_price_change`), `chase_soft_exit` (mid toward natural side, never market) |
| `BrokerExitOrders` | `broker_exits.py` | GTC take-profit (LMT) and stop (STP or STP LMT) in one OCA group |
| `PositionMonitor` | `position_monitor.py` | First-leg-expiry deadline, race-safe managed exit (lock, cancel competing exits, confirm, chase) |
| Entry conditions | `entry_conditions.py` | Evaluator short-circuits entry when any condition fails. Types in `EntryConditionEvaluator.CONDITION_TYPES`: `SMA` (`SMACondition`, price vs N-day SMA from daily bars), `underlying_intraday_move` (vs today's open), `VIX` (level vs threshold) |
| Exit conditions | `exit_conditions.py` | `ExitConditionEvaluator.CONDITION_TYPES` has `position_delta` (`PositionDeltaCondition`, position delta from `calculate_position_greeks` vs limits). `calculate_position_greeks` takes legs with a signed `ratio` and a `con_id` (or symbol, expiration, strike, right) and returns `None` when a leg cannot be qualified or has no greeks. Evaluated by the `strategy` bot ([bots/strategy.md](bots/strategy.md)) |
| `find_option_by_delta` | `option_utils.py` | Delta-based strike search: qualifies strikes in batches (`batch_size` 20) and requests Greeks with `reqMktData(contract, "106")`; if the best match sits on the edge of the searched range it also tries `alternate_strikes` (for example ITM strikes). Used by `strategy` for `strike_selection: delta` (other modes: `underlying_offset`, `leg_offset`) |
| Account and notification helpers | `account_service.py`, `formatters.py`, `telegram_client.py`, `option_spreads.py` | Timeout-guarded account snapshots, HTML formatters, non-blocking Telegram client (`get_telegram_client` resolves credentials from system config; besides `send_message` it has `inline_keyboard`, `send_message_with_id`, `edit_message_text`, `answer_callback_query` and the long-poll `get_updates`, not used by any bot yet), credit-spread pairing and take-profit audit |
| Indicators and daily closes | `indicators.py`, `daily_closes.py` | `sma`, `ema`, `rsi` as TradingView (`ta.sma`, `ta.ema` with SMA seed, `ta.rsi` with Wilder smoothing; last value or `None`). `fetch_daily_closes(ib, contract, today)` returns a `DailyCloseSeries` of closed days only (bars dated `today` or later are dropped; `last_close`, `previous_close`). Not used by any bot yet |

## Order and position flow (v4)

1. Bot calls `order_service.create_position(...)` which writes `virtual_positions` (`ENTRY_PENDING`) and `position_legs` **before** any order exists.
2. Bot calls `place_order(ib, position_id, contract, order, role, reference_price=None)`. The service sets `orderRef = <bot_id>:<position_id>:<role>`, stores the order row and an event, and sends it.
3. IB events (`orderStatusEvent`, `execDetailsEvent`, `commissionReportEvent`, `errorEvent`) reach the service through `attach(ib)`, which `strategy` and `optionomega` call after connecting. It updates `orders`, `fills`, `order_events` and the position status.
4. Opening fill makes the position `OPEN`; a protective or close fill makes it `CLOSED`; a second closing fill on a `CLOSED` position makes it `NEEDS_RECONCILIATION`.
5. At bot stop `cancel_unprotected_orders` cancels everything except `takeprofit` and `stoploss` orders.

Exact statuses: [`docs/schema/schema-v4.md`](../docs/schema/schema-v4.md).

Protection rejected listeners (`add_protection_rejected_listener`) are called for errors on a take profit or stop loss order, except warnings (codes 2100 to 2199) and error 202 "Order Canceled" for a cancel the service requested (`_cancel_requested`) or for a position that is `CLOSED` / `EXIT_WORKING` / `EXIT_CANCEL_PENDING`. The service is shared by all bots, so a listener must check the `bot_id` of the order ref (`optionomega` does).

## Connection handling (as implemented)

- The farm connects directly via `connectAsync(host, port, clientId)`.
- Gateway and IBC lifecycle is managed externally (rootless Podman containers, see [`docs/linux-containers.md`](../docs/linux-containers.md)). The farm does not start or stop Gateway.
- Connection state (2026-12-21): `IBConnectionManager` exposes `connected`, `last_connected_at` / `last_disconnected_at` (UTC) and `last_disconnect_reason` (the last IB error 1100, 1300 or 509 within 30 s before the drop, else "connection closed (no reason reported)", or "closed by the farm (shutdown)"). Every change is logged on the `system` logger with stable tokens: `IB_CONNECTION state=waiting|connected|disconnected host=... port=...` (waiting lines also carry `attempt=`, `elapsed=`, `error=`). `add_waiting_listener(fn(elapsed, attempt, error))` / `remove_waiting_listener` run once per wait (first connect or reconnect) when Gateway has not answered for `waiting_notice_delay` (60 s). `gateway_monitor` registers before its `connect()` and sends a Telegram message ("farm is waiting for the Gateway", usually 2FA), so a farm stuck at start is reported although no connection exists yet (respects `notify_on_connection`).
- First connect (2026-12-20): `IBConnectionManager.connect()` does not fail when Gateway is not reachable (not started yet, or waiting for 2FA). It retries on the same `IB` object with the reconnect backoff (5 s doubling to 60 s) until it succeeds. The caller holds the connection lock, so all bots share one attempt loop and start together once Gateway is up. A cancelled bot task (shutdown) ends the wait; no start-up timeout, no exit code. Only the first `connect()` needs this; later drops are the reconnect loop's job.
- Reconnect (2026-12-19): `IBConnectionManager` listens to `disconnectedEvent`. Unless `disconnect()` was called, it starts one background loop that calls `connectAsync` on the **same** `IB` object (so every bot's `self.ib` stays valid). Backoff starts at 5 s, doubles to a 60 s cap, never gives up (Gateway can be down for minutes or wait for 2FA). `disconnect()` cancels the loop. `IBConnectionManager.connect()` after a drop reuses the `IB` object too.
- State restore after a reconnect hangs on `ib.connectedEvent` (emitted by `ib_async` after each successful connect, after its own sync): `OrderService` runs `sync_from_ib`; `MarketDataService` calls `reqMktData` again for every active subscription and replaces its tickers; the `telegram` bot re-requests open orders; `dax_spread_observation` sets the market data type again. A disconnect marks working orders `Inactive` inside `ib_async`, so `OrderService` stores that status until the sync after reconnect corrects it.
- Order status across a drop (2026-12-20): `ib_async` marks every working order `Inactive` on disconnect and throws its `Trade` objects away (`wrapper.reset()`); after the reconnect IB replays working orders as **new** `Trade` objects, found again by `orderRef` (`ib.trades()`). `OrderService` therefore treats the `Inactive` of a disconnect as a cancel only until IB says otherwise: a `CANCELLED` position whose opening order is reported working again goes back to `ENTRY_PENDING`, and a fill reported later opens it. A real rejection stays `CANCELLED` (it never turns working again). The `strategy` bot follows the same rule in its fill loop ([bots/strategy.md](bots/strategy.md)).
- Fill price after a drop (2026-12-21, seen on the real `bot` Gateway): an order that filled while the connection was down is replayed as `Filled` with `orderStatus.filled = 0` and `avgFillPrice = 0`; only `trade.fills` is right. `order_service.resolve_fill(trade)` returns `(quantity, average price)` from `orderStatus` when both are set, else from the executions (BAG rows only for a combo, size-weighted). `OrderService._persist_status` / `_apply_final_status` (order row, event, position entry and closing price) and the `strategy` bot's bracket prices use it. A BAG order produces one `BAG` execution row (combo price) and one `OPT` row per leg in `fills`; commissions arrive on the leg rows only.
- Verified 2026-12-20 on the real `main` Gateway: socket killed twice, reconnect after 1 attempt each, same `IB` object, market data re-subscribed, `sync_from_ib` ran. The smoke test set `reqMarketDataType(3)` only once at start and got error 354 (no EUREX data package) for DAX after each reconnect, which fits the market data type being per connection (inferred, not isolated); `dax_spread_observation` therefore sets it on `connectedEvent`.
- First connect verified 2026-12-20 against the real `main` Gateway through a local forwarder (port 4012 to 4002) that only started listening after 12 s: attempts at 0, 2, 6 and 10 s failed with `ConnectionRefusedError`, the fifth (14 s) went through and finished the API handshake at 18 s; the account and `reqCurrentTime` answered, and `disconnect()` left no reconnect task. Second case, a port that accepts the socket but never answers (what a relay in front of a Gateway that is not logged in does): one `connect()` call returned a working connection 5 s after the port started answering (script-level result only; per-attempt log lines were not captured, the 4 s per attempt is `ib_async`'s default `connectAsync` timeout).
- Seen across a real IBC auto-restart on `bot` (2026-12-20): disconnect at the scheduled second, first attempt failed, second succeeded 11 s after the disconnect.
- Not detected by the farm: a half-dead Gateway (socket open, data requests time out, no `disconnectedEvent`), seen after the host slept. Covered by the `gateway_monitor` bot (see [bots/gateway_monitor.md](bots/gateway_monitor.md)) and, by hand, `deploy/probe-gateway.py` (`docs/linux-containers.md`, "Gateway probe").
- Not covered: bots that call `reqMktData` directly (`strategy`, `verify`, `entry_conditions`, `exit_conditions`, `option_utils`) do short-lived requests and do not restore them (`strategy` aborts the entry instead, see its notes). `optionomega`'s trading loop is a skeleton.

## Known gaps

- **Restart or reconnect after a close (found 2026-12-22 on paper, NOT fixed, priority):** the replayed `Filled` status of a close order after a farm restart or an IB reconnect hits `_apply_final_status` with the position already `CLOSED` and sets it to `NEEDS_RECONCILIATION` (`CRITICAL ... racing second fill`). Can hit live bots after the daily Gateway autorestart. See `docs/todo.md`.
- **Entry latch (OptionOmega, changed 2026-12-22):** every fixed entry time is its own entry (latch key `date HH:MM`), only a floating entry is limited to one per day (key `date`). A skipped entry (premium filter) still uses its slot. `max_open_positions` limits concurrent positions, so several times need a higher value. The scheduler still skips a used slot without a log line.
- **Silent missing market data (found 2026-12-22):** a `reqMktData` without ticks leaves only `last=None, close=None` in the bot log. On the paper Gateway the cause was IB error 10197, which appeared neither in the bot log nor in the system log of that run (reproduced with a separate read-only client). See `docs/todo.md`.

## Extending

- New bot: create `bots/<type>/bot.py` (class `Bot(BotBase)` with `start()` and `stop()`; constructor `(bot_id, config, system_config, ib_connection_manager)`) and `config.py` (Pydantic model with `type`, `extra="forbid"` preferred). Add `config/<instance>/<bot id>.yaml` with `type: <type>`. Also add `docs/<type>.md`, `memory-bank/bots/<type>.md`, tests, and a row in [README.md](README.md).
- Bot skeleton: validate config in `__init__` (`self.validated_config`), connect in `start()`, loop until `self._stop_requested`, in `stop()` set the flag and call `self.order_service.cancel_unprotected_orders(self.ib, self.bot_id)`, then drop `self.ib` without disconnecting.
- Use `self.order_service` for every order. Do not write to the database from a bot except through `PositionManager`/`OrderService`.
- Errors: override `_on_ib_error(self, reqId, errorCode, errorString, contract)`; the `ErrorDispatcher` calls it only for requests this bot tracked (`track_request(req_id)`). Untracked and system-level errors go to the system logger. Never subscribe to `ib.errorEvent` in a bot.
- New condition type: subclass `EntryCondition` or `ExitCondition`, register it in the evaluator's `CONDITION_TYPES`, and add its Pydantic schema in `bots/strategy/config.py`.
- Schema changes follow [`docs/schema/README.md`](../docs/schema/README.md). Inspect a database with `python show_db.py data/<instance>_positions.db` (add `--summary` for open positions with legs and net leg quantities).
- Full guide: [`docs/bot_implementation_guide.md`](../docs/bot_implementation_guide.md), [`docs/shared_connection.md`](../docs/shared_connection.md).
