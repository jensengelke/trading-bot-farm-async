# Progress

## DAX Spread Observation Bot & Framework Decoupling (2026-11-04)

- [x] Moved shared notification and account querying infrastructure to the framework:
  - `framework/telegram_client.py`: added `get_telegram_client` factory.
  - `framework/account_service.py`: added `fetch_account_summary`, `fetch_portfolio_positions`, `fetch_open_orders`, and `fetch_account_snapshot` with timeout guards.
  - `framework/formatters.py`: consolidated order, connection, and account status formatters.
  - `framework/option_spreads.py`: credit spread pairing engine (`identify_spread_positions`) and take-profit order audit (`audit_take_profit_orders`).
- [x] Refactored `bots/telegram/bot.py`:
  - Connection/disconnection alerts (`ib.connectedEvent`, `ib.disconnectedEvent`).
  - Order placements, cancellations, and status changes.
  - Fill executions and commissions.
  - Daily account status broadcast scheduler.
- [x] Implemented dedicated DAX spread observation bot (`bots/dax_spread_observation/`):
  - Configuration model `DaxSpreadObservationConfig` in `config.py`.
  - Message formatters for delta breach, strike testing, and daily summaries in `formatters.py`.
  - Monitoring engine `Bot` in `bot.py` with alert cooldown debouncing.
  - Configured in `config/live-read/dax_spread_monitor.yaml`.
- [x] Tested against live IB Gateway on port 4002 (successfully paired all 7 active DAX spreads and computed live buffers).
  - Enhanced `audit_take_profit_orders` to recognize TWS manual closing orders (`action=SELL` with negative credit limit price) and extended `format_daily_spread_summary` to display ALL open DAX orders with human-readable strike and expiration resolution.
  - Fixed option contract exchange qualification for DAX options (`exchange='EUREX'`) enabling streaming of `modelGreeks` and short leg delta.
  - Relabeled delta indicator in daily summary to `short leg Δ`.


- [x] Added unit tests in `tests/test_dax_spread_observation.py` (total test suite at 123 passing tests).


## Bot Documentation Suite (2026-11-03)

- [x] Authored complete, structured Markdown documentation for all 4 framework bots in `docs/`:
  - `docs/verify.md`: Purpose, supported asset classes, timeout guards, ATM option qualification, and complete parameter tables.
  - `docs/strategy.md`: Purpose, multi-leg spreads, delta/offset strike selection, entry conditions, price chasing, signed premiums, and complete parameter tables.
  - `docs/telegram.md`: Purpose, event handlers, order filtering, secret credential management, HTML formatting, and complete parameter tables.
  - `docs/optionomega.md`: Purpose, strict schema, quote filters, floating window latches, bounded limit chaser, canonical targets, broker OCA brackets, first-leg expiration policy, and complete parameter tables.


## Verify Bot Option & Index Option Enhancement (2026-11-03)

- [x] Extended `bots/verify/bot.py` and `bots/verify/config.py` to support stock and index options:
  - Fixed qualification/chain hanging caused by passing `0` as underlying contract ID to `reqSecDefOptParamsAsync` and added timeout guards on IB network requests.
  - Implemented underlying resolution for index underlyings (DAX on EUREX/DTB, SPX on CBOE) as well as stock underlyings.
  - Added target Friday expiration discovery (`_find_target_friday_expiration`) and ATM strike selection based on underlying market price.
  - Added market data subscription for option contracts in `start()` to log and print the bid and ask price for the ATM Friday call.
  - Updated `SymbolConfig` so `right` defaults to `"C"` and `security_type` is optional for auto-detection.
  - Added 9 unit tests in `tests/test_verify_bot.py` (total test suite at 113 passing tests).


## Order/Fill Persistence Framework (2026-11-02)

- [x] `OrderService` places orders, assigns unique `orderRef` (`bot_id:position_id:role`), persists orders, status, modifications, fills, commissions and position status; strategy bot migrated; 21 unit tests pass (plus existing 16).
- [x] `bots` table (bot id + config-hash version id + valid_from + config) referenced by a foreign key from `virtual_positions`; `orders` and `fills` tables; automatic migration of older DBs (also converts the short-lived `bot_config` column).
- [x] Order rejection reason persisted (`orders.status_message/error_code`); order ids registered with the RequestTracker so IB errors reach the right bot.
- [x] Database export/import with merge (`db_tool.py`, `framework/db_transfer.py`) for moving between the home PC and the cloud server; 25 tests.
- [ ] Unverified live: first real run after this change (migration of the existing live DB happens on first start).
- [ ] Paper-validate BAG execution reports and bracket (TP/SL) behaviour; decide how to treat combo vs leg fill rows.
- [ ] `position_legs` table (queryable legs / net leg quantities), reconciliation vs `reqPositions`, exit-condition monitoring loop, `show_db.py` summary view.
- Correction to the note below: the strategy bot now persists through `OrderService`; exit monitoring and reconciliation are still missing.

## OptionOmega Bot (2026-11-03)

- [x] Recorded agreed settings, ignored backtest properties, framework gaps, execution safety, phase sequence and test gates in `docs/optionomega_bot_plan.md`.
- [x] Implemented Phase 1 core runtime:
  - Strict Pydantic models (`bots/optionomega/config.py`) with `extra: "forbid"`, disallowing backtest/slippage keys.
  - OptionOmega backtest settings mapping analysis report (`bots/optionomega/settings_report.py`).
  - Canonical P/L, signed target marks (percent, fixed_premium, closing_premium), tick rounding, explicit vs OO premium filter validation, limit order bounding, and slippage measurement (`bots/optionomega/pricing.py`).
  - Canonical calendar documentation fixture (`docs/fixtures/optionomega_calendar_example.yaml`).
  - Clean schema v4 (`framework/db_schema.py`) with `PRAGMA user_version = 4`, rejection of older v1-v3 layouts, 8-state position lifecycle CHECK constraint, `position_legs` single source of truth for legs/expiries, `entry_latches`, typed orders columns, and `order_events` audit trail.
  - Export/import tool (`framework/db_transfer.py`) bumped to format v2, schema v4, supporting all 7 tables.
  - PositionManager and OrderService adapted to schema v4 with terminal order modification guards, awaitable cancel confirmation, and protection rejection callbacks.
  - Strategy bot (`bots/strategy/bot.py`) adapted to schema v4.
  - Shared reference-counted MarketDataService (`framework/market_data_service.py`).
  - Exchange-aware EntryScheduler with New York timezone floating window and atomic `entry_latches` consumption (`framework/entry_scheduler.py`).
  - Broker GTC Take Profit and Stop Loss with broker OCA group (`framework/broker_exits.py`).
  - Bounded LimitChaser for entries and soft exits (`framework/limit_chaser.py`).
  - PositionMonitor for first-leg expiry deadlines and race-safe exit execution (`framework/position_monitor.py`).
  - OptionOmega Bot orchestrator (`bots/optionomega/bot.py`).
  - 104 passing unit tests.

## What Works

### Core Framework & Lifecycle ✅
- **Bot Manager**: Discovers, instantiates, and manages bot lifecycle via async tasks.
- **Bot Base**: Standardized lifecycle contract (`start()`, `stop()`, `cleanup()`) with dependency-injected connection manager, logger, and configuration.
- **Dynamic Loading**: Dynamically imports bot classes based on YAML `type` parameter using `importlib.util`.
- **Async Execution**: Concurrent execution of all bots in a single event loop with error isolation.
- **Graceful Shutdown**: Signal handling (SIGINT/SIGTERM) cancels chase orders, preserves bracket orders, and disconnects shared connections cleanly.

### Singleton IB Connection & Gateway Supervision ✅
- **Shared Connection Pooling (`IBConnectionManager`)**: Thread-safe singleton (`asyncio.Lock`) sharing a single IB socket and client ID across all bots, preventing client ID collision errors.
- **IBC & Watchdog Integration**: Automated headless IB Gateway/TWS lifecycle management, including automated logins and restarts.
- **Maintenance Windows**: Timezone-aware connection scheduler (`America/New_York`) that starts/stops Watchdog and disconnects during off-hours (`maintain_connection_from` to `maintain_connection_until` on specified `trading_days`).

### Targeted Error Dispatching ✅
- **Request Tracking (`RequestTracker`)**: Thread-safe mapping of IB API request IDs (`reqId`) to originating bot instances.
- **Targeted Error Dispatcher (`ErrorDispatcher`)**: Routes IB `errorEvent` callbacks exclusively to the bot that initiated the request, eliminating log pollution and duplicate warnings across bots sharing a socket.
- **System Fallback**: Untracked requests and global connection errors route cleanly to the system logger.

### Virtual Position Persistence ✅
- **SQLite State Management (`PositionManager`, `VirtualPosition`)**: Dedicated instance database (`data/{instance}_positions.db`) tracking position ID, bot ID, status, underlying, expiration, leg details, fill prices/times, bracket order IDs, and initial Greeks.
- **Netting Decoupling**: Solves the broker netting dilemma where overlapping strikes in multi-leg spreads cancel out in IB's net portfolio, preserving independent strategy identity and exit rules.
- **Database Inspection CLI (`show_db.py`)**: Utility for displaying database table schemas and row contents.

### Multi-Instance & Dedicated IB Gateway Architecture ✅
- **Per-User / Per-Account Isolation**: Concurrently run separate farm processes for trading (`config/live` on port 4001, user `jensengelke-bot1`) and monitoring (`config/live-read` on port 4002, user `jensengelke-bot2`).
- **Dedicated IBC Port Configurations**: Generated dedicated IBC configuration files (`config-live.ini` with `OverrideTwsApiPort=4001` and `config-live-read.ini` with `OverrideTwsApiPort=4002`), ensuring each gateway process binds strictly to its designated socket port.
- **Auto-Detection & Path Resolution**: `SystemConfig` dynamically resolves relative `ibcIni` paths against the environment directory and automatically defaults to `ibc_config.ini` when present.
- **Windows Command Line Mapping**: Patched `ib_async.ibcontroller.IBC` on Windows to correctly map `/TwsSettingsPath:`.

### Option Strategy Engine (`bots/strategy/`) ✅
- **Configurable Multi-Leg Execution**: Supports complex structures (Butterflies, Iron Condors, Bull Put Spreads, asymmetric spreads).
- **Target DTE & Expiration Selection**: Matches target DTE exactly or searches for closest expiration.
- **Trading Class Disambiguation**: Resolves `SPXW` weekly vs `SPX` standard monthly index options.
- **Delta-Based Strike Search (`framework/option_utils.py`)**: `find_option_by_delta` queries IB Greeks in batches with fallback search in alternate (ITM) directions.
- **Execution Algorithm**: Samples mid-prices over `mid_price_monitoring_period`, submits limit combo orders (`BAG`), and iteratively adjusts prices by `min_tick` towards fill (`max_price_adjustments`) within `min_premium` and `max_premium` limits.
- **Bracket Risk Management**: Places GTC Stop Loss and Take Profit combo orders with `outsideRth=True`.

### Condition Evaluators ✅
- **Entry Conditions (`EntryConditionEvaluator`)**: Short-circuits trade entry if market filters fail (`SMA`, `underlying_intraday_move`, `VIX`).
- **Exit Conditions (`ExitConditionEvaluator`)**: Evaluates open position Greeks via `calculate_position_greeks` and triggers closure on `position_delta` drift.

### Connectivity Verification Bot (`bots/verify/`) ✅
- Multi-asset connectivity testing for stocks, options, and futures.
- Dynamic contract resolution and 1-minute historical bar verification.


### Telegram Notification Bot (`bots/telegram/`) ✅
- **Real-Time Order Monitoring**: Hooks into shared IB socket callbacks (`openOrderEvent`, `orderStatusEvent`, `execDetailsEvent`).
- **Startup Connected Readiness Signal**: Upon connection, gathers account balances (`NetLiquidation`, `TotalCashValue`, `AvailableFunds`, `BuyingPower`, margin), portfolio positions (quantity, cost basis, market price, unrealized P&L), and open orders, formatting a clean HTML overview dispatched to Telegram.
- **Rich HTML Alerts**: Formats and sends emojis, contract descriptions (stocks, options, futures, combo spreads), prices, quantities, order references, and commissions.
- **Two-Tier Secret Credentials**: Sensitive bot tokens and chat IDs stored in `.secret-config.yaml` and validated by `SystemConfig`.
- **Asynchronous HTTP Client**: Non-blocking `TelegramClient` (`framework/telegram_client.py`) using `asyncio.to_thread` with standard library `urllib` and automatic message splitting.
- **Debounced Updates**: Suppresses duplicate status changes and provides account and orderRef filtering.

### Configuration System & Environments ✅
- **Environment Isolation**: Configured for `live`, `demo`, and `test-live` environments.
- **Two-Tier Merging**: Merges public `config.yaml` with sensitive `.secret-config.yaml`.
- **Pydantic Validation**: Strict schemas (`ConfigModel`, `ConnectionConfig`, `FlexConfig`, `DatabaseConfig`, `IbcConfig` with `javaPath` support, `StrategyBotConfig`, `VerifyBotConfig`).

### Logging Infrastructure ✅
- Three-tier logs (`*.log`, `*-error.log`, `*-trace.log`) for system and each bot.
- Automatic startup log rotation into timestamped backup folders (`backup-YYYYMMDD_HHMMSS/`).
- Method-level tracing decorator (`@trace_all_methods`).

## What's Left to Build

### 1. State Reconciliation Engine 🔲
- **Broker Net Reconciliation**: Periodically compare SQLite virtual positions against IB net portfolio positions (`reqPositions`).
- **Manual Intervention Detection**: If a position was closed or modified manually in TWS, mark the virtual position as closed and automatically cancel orphaned Take Profit / Stop Loss bracket orders.
- **Position Discrepancy Alerts**: Log warning when local virtual legs differ from broker net balances.

### 2. Automated Testing Suite 🔲
- **Unit Tests**: Test `PositionManager`, `RequestTracker`, `ErrorDispatcher`, `EntryConditionEvaluator`, and Pydantic models.
- **Mock IB Connection**: Mock `ib_async` objects (`IB`, `Contract`, `Ticker`, `Trade`) to run automated tests without IB Gateway.
- **Integration Tests**: Verify end-to-end bot lifecycle, scheduling, price chase adjustments, and shutdown sequences.

### 3. Operational Alerts & Notifications 🔲
- **Real-Time Webhook/Alerts**: Push notifications (Telegram, Discord, Slack, or Email) on order fills, price adjustments, bracket triggers, and critical errors.
- **Daily Performance Reports**: Summary reports comparing opening premium vs exit fills using Flex queries.

### 4. Advanced Trading Features 🔲
- **Multi-Entry Butterflies**: Scale into positions over multiple entry windows.
- **Dynamic Adjustments**: Rolling legs or delta-hedging positions when exit condition thresholds are approached.
- **Web Dashboard**: Read-only browser UI to visualize open virtual positions and log streams.

## Current Status

### Phase 1: Foundation (Complete) ✅
- [x] Core framework implementation & dynamic bot loading
- [x] Two-tier configuration system with Pydantic validation
- [x] Three-tier logging infrastructure with startup backup rotation
- [x] Verification bot (`verify`) for multi-asset testing

### Phase 2: Option Strategy Engine & Connection Pooling (Complete) ✅
- [x] Multi-leg option spread strategy engine (`bots/strategy/`)
- [x] Singleton `IBConnectionManager` with asyncio thread-safe pooling
- [x] Delta-based strike selection (`find_option_by_delta`) with ITM alternate search
- [x] Mid-price monitoring and iterative tick chase algorithm
- [x] GTC bracket order submission (`StopOrder` & `LimitOrder` outside RTH)
- [x] Scheduled cycle execution loops (`entry_days`, `entry_times`, pytz)

### Phase 3: Production Hardening & Persistence (Complete) ✅
- [x] Headless IBC and `Watchdog` automation with scheduled maintenance windows
- [x] Targeted error dispatching (`RequestTracker` and `ErrorDispatcher`)
- [x] SQLite virtual position tracking (`PositionManager`, `VirtualPosition`)
- [x] Database inspection CLI tool (`show_db.py`)
- [x] Condition evaluators (Entry: `SMA`, `underlying_intraday_move`, `VIX`; Exit: `position_delta`)
- [x] Clean shutdown logic preserving bracket orders while cancelling in-flight orders

### Phase 4: State Reconciliation & Notifications (Active) 🔲
- [ ] Active portfolio reconciliation loop against broker positions
- [x] Automated unit and mock testing suite (added `tests/test_telegram_bot.py`)
- [x] Real-time Telegram notifications (`bots/telegram/`)

### Phase 5: Connection Resilience (Active) 🔲
- [x] Implement port probe to check if Gateway is already running before starting IBC
- [x] Add `start_only_if_not_running` mode to IBC configuration
- [x] Configure Watchdog with appropriate timeouts to survive Gateway's scheduled maintenance
- [x] Separate health monitoring to distinguish planned maintenance vs. crashes
- [ ] Test connection recovery during Gateway's daily restart window

## Known Issues & Technical Debt

### IBC Startup Diagnostic Finding (2026-11-02)
- Investigated live-read exit 1107 using local IBC source and installed scripts; no live launch performed. Enable `IncludeStackTraceForExceptions=yes` in the active external IBC INI to capture the actual exception chain in the existing system trace log.
- Confirmed runtime mismatch: standalone Gateway 1050 uses bundled Java 25; Python explicitly selects Semeru/OpenJ9 Java 27. Testing bundled Java is recommended, not yet validated as a fix.
- No runtime configuration or application code changed; standalone IBC log files are wrapper-script redirection, bypassed by the Python launcher.

### Known Limitations
- **Manual Intervention Sync**: Closing or modifying legs manually inside TWS leaves orphaned bracket orders in IB; automated cancellation via reconciliation loop is not yet active.
- **Illiquid Strike Mid-Prices**: In fast-moving or wide-spread market conditions, mid-price sampling may require longer monitoring periods or wider premium bounds.

### Technical Debt
- **Automated Test Coverage**: Core components have been validated via live and demo runs, but lack a formal unit test suite with mocked IB network responses.
- **Order Tracking in SQLite**: While opening order fills and bracket order IDs are stored, bracket order execution fills are not yet automatically updated to `status = 'CLOSED'` via execution callbacks.

## Milestones

### Milestone 1: MVP Foundation (Completed) ✅
- Core framework operational, dynamic loading, multi-tier logging.

### Milestone 2: Strategy Engine & Connection Pooling (Completed) ✅
- Shared IB connection singleton, multi-leg combo execution, delta strike selection, mid-price chasing.

### Milestone 3: Production Hardening (Completed) ✅
- IBC/Watchdog scheduled maintenance, targeted error routing, SQLite virtual position persistence, entry/exit condition engines.

### Milestone 4: Portfolio Reconciliation & Testing (Next)
- Real-time reconciliation loop for manual TWS trades, automated test suite, external webhook alerting.
