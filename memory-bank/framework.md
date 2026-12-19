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

Design choices: asyncio throughout (one thread, many timers and subscriptions, `ib_async` is async-native); bots are loaded dynamically by `type:` so a new bot needs no framework change and brings its own Pydantic config; one shared connection because IB allows one socket per client id and bots would otherwise collide; per-request error routing because a shared socket would echo every error into every bot log; virtual positions in SQLite because IB nets overlapping contracts (see [README.md](README.md)); instance directories keep ports, accounts and databases of `live` and `live-read` apart so a test config cannot place live orders.

## Startup and lifecycle

1. `trading_bot_farm.py` parses `--config <dir>`, sets up logging (`LoggingConfig`, instance name = directory name), builds `SystemConfig` and `BotManager`, installs `signal.signal` handlers for SIGINT/SIGTERM that set an `asyncio.Event`, and waits with `asyncio.wait([run_task, shutdown_task], FIRST_COMPLETED)`. A `finally` block always calls `BotManager.stop_all_bots()` and shuts logging down.
2. `BotManager.discover_bots()` lists `*.yaml` in the instance directory (except `config.yaml` and `.secret-config.yaml`); `load_bot_class(type)` imports `bots.<type>.bot.Bot`.
3. `instantiate_bot` builds `Bot(bot_id, bot_config, system_config, ib_connection_manager)`. `BotBase.__init__` registers the bot's `_on_ib_error` with the `ErrorDispatcher`; the bot validates its own Pydantic model into `self.validated_config`. `start_bot` runs `bot.start()` as an asyncio task. A bot that fails to start is logged and skipped; the others continue.
4. In `start()` a bot calls `await self.ib_connection_manager.connect(host, port, client_id, ibc_config)` (values from `self.system_config.get("connection.host")`, `...port`, `...client_id`, `get("ibc")`). The first caller creates the connection, later callers get the same `IB`. `get_ib_connection_manager()` returns the process-wide singleton.
5. Shutdown (`stop_all_bots`): for each bot `stop_bot` calls `bot.stop()`, cancels and awaits its task, then `bot.cleanup()` (clears its `RequestTracker` entries and unregisters its error handler). A bot must not disconnect the shared `IB`; its `stop()` cancels only unprotected orders, so `takeprofit` and `stoploss` orders stay at the broker. Finally `IBConnectionManager.disconnect()` closes the shared socket (and stops the Watchdog if there is one).

## Components

| Component | File | Responsibility |
|---|---|---|
| `SystemConfig` | `config/system_config.py` | Deep-merge `config.yaml` + `.secret-config.yaml`; Pydantic `ConfigModel` (`ConnectionConfig`, `FlexConfig`, `DatabaseConfig`, `IbcConfig`, telegram connections); dotted `get("a.b.c")`; resolves `ibcIni` and `twsSettingsPath` relative to the instance directory |
| `BotManager` | `bot_manager.py` | Discovery, instantiation, start/stop, run loop |
| `BotBase` | `bot_base.py` | Abstract `start`/`stop`, `cleanup`, `order_service` property (lazy, per database), `track_request`, `_on_ib_error` hook |
| `IBConnectionManager` | `ib_connection.py` | One `IB` for all bots (lock-protected `connect`), optional IBC + `Watchdog`, port probe, maintenance loop, error dispatch registration |
| `RequestTracker` / `ErrorDispatcher` | `request_tracker.py` | reqId to bot mapping; IB `errorEvent` goes only to the owning bot. Bots must not subscribe to `ib.errorEvent` themselves. See [`docs/request_tracking.md`](../docs/request_tracking.md) |
| Logging | `logging_config.py`, `decorators.py` | Three log tiers per name, rotation to `backup-<ts>/`, `@trace_all_methods` |
| `PositionManager` | `position_manager.py` | SQLite access: `create_position`, `update_position`, `get_position`, `get_position_by_order_ref`, `get_open_positions`, `get_active_position_count`, `get_position_legs`, latches (`consume_entry_latch`, `is_entry_latched`), bot versions, orders, fills, order events. `VirtualPosition` also carries `exit_conditions` and `initial_greeks` in memory only (not persisted), and compatibility accessors (`legs_data`, `expiration`, `opening_fill_price`) over the v4 columns |
| `OrderService` | `order_service.py` | The only way bots place, modify and cancel orders. Builds `orderRef`, persists orders, fills, commissions and position status from IB events, handles overfill, cancel confirmation, listeners (`add_protection_rejected_listener`, `add_partial_fill_listener`), `attach`/`detach`/`sync_from_ib`, `cancel_unprotected_orders` at shutdown. Singleton per database path (`get_order_service`) |
| `db_schema.py` | | DDL and version check. Description: [`docs/schema/schema-v4.md`](../docs/schema/schema-v4.md) |
| `db_transfer.py` | | Export/import of all seven tables (`db_tool.py`) |
| `MarketDataService` | `market_data_service.py` | Reference-counted ticker subscriptions per contract, freshness check, spread mark and natural bid/ask |
| `EntryScheduler` | `entry_scheduler.py` | New York trading days, fixed times or floating window, atomic daily latch |
| `LimitChaser` | `limit_chaser.py` | `chase_entry` (bounded by `max_adverse_price_change`), `chase_soft_exit` (mid toward natural side, never market) |
| `BrokerExitOrders` | `broker_exits.py` | GTC take-profit (LMT) and stop (STP or STP LMT) in one OCA group |
| `PositionMonitor` | `position_monitor.py` | First-leg-expiry deadline, race-safe managed exit (lock, cancel competing exits, confirm, chase) |
| Entry conditions | `entry_conditions.py` | Evaluator short-circuits entry when any condition fails. Types in `EntryConditionEvaluator.CONDITION_TYPES`: `SMA` (`SMACondition`, price vs N-day SMA from daily bars), `underlying_intraday_move` (vs today's open), `VIX` (level vs threshold) |
| Exit conditions | `exit_conditions.py` | `ExitConditionEvaluator.CONDITION_TYPES` has `position_delta` (`PositionDeltaCondition`, position delta from `calculate_position_greeks` vs limits). **Prepared, not wired in:** `strategy` constructs the evaluator but nothing calls it. It will be used by later strategies |
| `find_option_by_delta` | `option_utils.py` | Delta-based strike search: qualifies strikes in batches (`batch_size` 20) and requests Greeks with `reqMktData(contract, "106")`; if the best match sits on the edge of the searched range it also tries `alternate_strikes` (for example ITM strikes). Used by `strategy` for `strike_selection: delta` (other modes: `underlying_offset`, `leg_offset`) |
| Account and notification helpers | `account_service.py`, `formatters.py`, `telegram_client.py`, `option_spreads.py` | Timeout-guarded account snapshots, HTML formatters, non-blocking Telegram client (`get_telegram_client` resolves credentials from system config), credit-spread pairing and take-profit audit |

## Order and position flow (v4)

1. Bot calls `order_service.create_position(...)` which writes `virtual_positions` (`ENTRY_PENDING`) and `position_legs` **before** any order exists.
2. Bot calls `place_order(ib, position_id, contract, order, role, reference_price=None)`. The service sets `orderRef = <bot_id>:<position_id>:<role>`, stores the order row and an event, and sends it.
3. IB events (`orderStatusEvent`, `execDetailsEvent`, `commissionReportEvent`, `errorEvent`) reach the service through `attach(ib)`, which `strategy` and `optionomega` call after connecting. It updates `orders`, `fills`, `order_events` and the position status.
4. Opening fill makes the position `OPEN`; a protective or close fill makes it `CLOSED`; a second closing fill on a `CLOSED` position makes it `NEEDS_RECONCILIATION`.
5. At bot stop `cancel_unprotected_orders` cancels everything except `takeprofit` and `stoploss` orders.

Exact statuses: [`docs/schema/schema-v4.md`](../docs/schema/schema-v4.md).

## Connection handling (as implemented)

- `ibc.enabled: false` (or no `ibc` section): plain `connectAsync(host, port, clientId)`. Nothing reconnects if the socket drops.
- `ibc.enabled: true`:
  - If `start_only_if_not_running` and the port answers, connect directly and run only the maintenance loop. No Watchdog is created in that case.
  - Otherwise start IBC, wait up to 120 s for the port, create a `Watchdog` (`appStartupTime` 180, `appTimeout` 120, `probeContract` EURUSD, `probeTimeout` 30) and start it inside the maintenance window (default Mon to Fri 08:00 to 17:00 America/New_York).
- Restart-window logic (`gateway_restart_time`, `gateway_restart_duration_minutes`) **only logs**. It does not suppress or delay Watchdog restarts, in spite of the log text "Suppressing watchdog restarts".
- Defaults differ between `_handle_watchdog_event` (`01:01`, 5 min) and `_connection_maintenance_loop` (`04:00`, 15 min); the pydantic defaults in `IbcConfig` are the same as the second.
- Only the `telegram` bot reacts to `disconnectedEvent` (notification). Other bots and `OrderService` do not resubscribe or resync after a reconnect.
- Windows specifics: `_patch_ibc_for_windows` replaces `IBC.startAsync` to add `/TwsSettingsPath:`, and to use `StartIBC.bat`. Paths are converted by `_native_path`.
- **Likely cause of the daily 2FA (not yet confirmed in logs).** When the farm itself started IBC and Gateway restarts itself, the API socket drops, `Watchdog` treats it as a failure and calls `IBC.terminateAsync()`, which kills IBC's start script (and with it the loop that would relaunch Gateway without authentication), then cold-starts IBC. Analysis: [`docs/todo.md`](../docs/todo.md) item 1.
- **Planned:** the farm will stop launching IBC and Gateway altogether, and get a reconnect loop. Gateway restart handling and connection monitoring are folded into that task. Do not invest in the current Watchdog logic.

## Known gaps

| Gap | Where | Note |
|---|---|---|
| Exit conditions not evaluated | `bots/strategy/bot.py` | Framework code is ready; later strategies will use it |
| No reconciliation loop | framework | Virtual positions are not compared to `ib.positions()`; manual closes in TWS are not detected. `PARTIALLY_EXPIRED` is defined but never set |
| No resync after reconnect | `OrderService.attach` / `sync_from_ib` | `attach` is a no-op for an `IB` object it already knows, so after a reconnect nothing re-persists missed status or fills |
| `signal.signal` + `asyncio.Event` | `trading_bot_farm.py` | May not wake the loop promptly on Linux for SIGTERM; verify when moving to Linux |
| Flex config unused | `FlexConfig` | `flex_token` and `flex_query_id` are required by `ConfigModel` (startup fails without them) but nothing reads them |
| `ib_async` 3.x incompatible | `bots/strategy/bot.py:11`, `framework/limit_chaser.py`, `framework/broker_exits.py` | Pinned `<3`; see backlog |

## Extending

- New bot: create `bots/<type>/bot.py` (class `Bot(BotBase)` with `start()` and `stop()`; constructor `(bot_id, config, system_config, ib_connection_manager)`) and `config.py` (Pydantic model with `type`, `extra="forbid"` preferred). Add `config/<instance>/<bot id>.yaml` with `type: <type>`. Also add `docs/<type>.md`, `memory-bank/bots/<type>.md`, tests, and a row in [README.md](README.md).
- Bot skeleton: validate config in `__init__` (`self.validated_config`), connect in `start()`, loop until `self._stop_requested`, in `stop()` set the flag and call `self.order_service.cancel_unprotected_orders(self.ib, self.bot_id)`, then drop `self.ib` without disconnecting.
- Use `self.order_service` for every order. Do not write to the database from a bot except through `PositionManager`/`OrderService`.
- Errors: override `_on_ib_error(self, reqId, errorCode, errorString, contract)`; the `ErrorDispatcher` calls it only for requests this bot tracked (`track_request(req_id)`). Untracked and system-level errors go to the system logger. Never subscribe to `ib.errorEvent` in a bot.
- New condition type: subclass `EntryCondition` or `ExitCondition`, register it in the evaluator's `CONDITION_TYPES`, and add its Pydantic schema in `bots/strategy/config.py`.
- Schema changes follow [`docs/schema/README.md`](../docs/schema/README.md). Inspect a database with `python show_db.py data/<instance>_positions.db`.
- Full guide: [`docs/bot_implementation_guide.md`](../docs/bot_implementation_guide.md), [`docs/shared_connection.md`](../docs/shared_connection.md).
