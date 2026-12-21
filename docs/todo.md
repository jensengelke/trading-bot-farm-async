# Development Backlog

This backlog tracks active development work in this workspace, organized into testing/validation items (**To Test**) and code/configuration improvements (**To Change**).

Target Linux machine deployment, systemd unit registrations, and host administration runbooks are tracked separately in [`docs/linux-containers.md`](linux-containers.md).

---

## 1. To Test

Items to verify, simulate, or rehearse in development and testing environments:

- [ ] **Weekly stop/start timer cycle (first real Sunday)**
  - Validate the weekly restart cycle: containers stop Sunday 00:30 ET and restart Sunday 12:00 Berlin via systemd timers.
  - Verify Telegram 2FA notification arrives before prompts.
  - Verify both instances authenticate sequentially without prompt clash.
  - Check journal logs for `autorestart file found` on Monday-Saturday at `AUTO_RESTART_TIME` (07:01 AM NY) and `full authentication will be required` after Sunday cold start.
  - Verify timeout handling if an approval is missed (`start-gateways.sh` stops after `LOGIN_TIMEOUT`).
  - References: [`docs/linux-containers.md`](linux-containers.md).

- [x] **Cold start with 2FA while farm is waiting** (tested 2026-12-21 on `live-read`; details in [`docs/linux-containers.md`](linux-containers.md), "Weekly stop and start")
  - Start the farm first (waiting for Gateway connection on backoff loop).
  - Start and approve the Gateway container afterwards.
  - Verify that the farm connects cleanly upon Gateway availability and initializes all bots.
  - Result: farm connected 21 s after the Gateway login (next backoff attempt, cap 60 s), all 5 bots initialized, no restart or traceback. Not covered: the `live` instance.

- [ ] **Gateway restart with active working orders**
  - Verify `strategy` bot behavior when an order fills during Gateway downtime.
  - Check SPX option order placement and error handling (IB error 201: product verification in Client Portal).

- [ ] **Half-dead Gateway recovery after host sleep**
  - Simulate host sleep / network freeze with `podman pause`.
  - Verify `gateway_monitor` bot detects unresponsive SPX contract lookup, sends warning, triggers container restart after `grace_seconds` (default 5 min), and farm reconnects after 2FA.
  - Verify standalone probe (`deploy/probe-gateway.py`) reports failure accurately.

- [ ] **BAG execution reports & bracket (TP/SL) behavior**
  - Paper-validate multi-leg combo execution and bracket order handling.
  - Determine fill record conventions for combo vs leg fill rows in `fills` database table.

- [ ] **Strategy bot fill price fallback**
  - Verify price resolution when IB reports `Filled` without `avgFillPrice` (e.g., after reconnect); test fallback to reading price from `trade.fills`.

- [ ] **Wide-spread market mid-price sampling**
  - Test mid-price sampling with volatile or wide-spread option contracts; evaluate monitoring duration and premium boundary adjustments.

- [ ] **OptionOmega & exit conditions validation**
  - Validate strike selection, combo building, entry chase, and deadline exit workflows once implemented.

---

## 2. To Change

Code and configuration changes for the framework and bots:

- [ ] **POSIX signal handling for graceful systemd shutdown**
  - In `trading_bot_farm.py`, update signal handling to use `loop.add_signal_handler` for `SIGTERM` and `SIGINT` on POSIX environments.
  - Ensures clean shutdown and order safety when systemd sends `SIGTERM` during `systemctl stop`.

- [ ] **Migrate to `ib_async` 3.x**
  - Top-level imports: change `from ib_async.order import LimitOrder, StopOrder, MarketOrder` to `from ib_async import LimitOrder, StopOrder, MarketOrder` (affects `bots/strategy/bot.py`, `tests/test_order_service.py`).
  - Handle `OrderStatus` numeric fields defaulting to `None` instead of `0.0` (`status.filled`, `status.remaining`, `status.avgFillPrice`, `status.lastFillPrice`) in `framework/order_service.py` (around lines 534–597) and `framework/limit_chaser.py`.
  - Add unit tests for `None` status fields, run full test suite on `ib_async` 3.x, and update `requirements.txt` to unpin `>=3`.

- [ ] **Clean up obsolete `ibc_config.ini` files and secrets in git**
  - Remove obsolete `config/live/ibc_config.ini` and `config/live-read/ibc_config.ini` files (Gateway containers configure IBC via environment variables and Podman secrets; farm no longer invokes IBC).
  - Verify git history and ensure credentials are rotated and not tracked.

- [ ] **Connection state and startup alerting**
  - Expose `connected`, last connect timestamp, and last disconnect reason on `IBConnectionManager`.
  - Log stable connection tokens; provide notification mechanism when farm is waiting for initial 2FA approval at startup.

- [ ] **Wire exit conditions into strategies**
  - Connect `framework/exit_conditions.py` evaluation into `strategy` bot and future trading strategies.

- [ ] **Complete OptionOmega bot**
  - Implement strike selection, combo building, entry chase, broker exits, and deadline close (see [`docs/optionomega.md`](optionomega.md) and [`memory-bank/bots/optionomega.md`](../memory-bank/bots/optionomega.md)).

- [ ] **State reconciliation loop**
  - Implement periodic position reconciliation: compare virtual database positions with `ib.positions()`, handle manual broker-side closes, set `NEEDS_RECONCILIATION` / `PARTIALLY_EXPIRED`.

- [ ] **Configuration cleanup (`FlexConfig`)**
  - Remove unused `FlexConfig` schema and requirement if not used, or implement daily performance reporting via Flex queries.

- [ ] **Database summary view (`show_db.py`)**
  - Add summary view showing open positions with legs and net leg quantities.

- [ ] **Support frozen data mode**
  - Add offline/replay data mode for testing strategy logic without a live Gateway.

- [ ] **New strategies**
  - Implement multi-entry iron butterfly and additional strategies outlined in [`docs/todo_new_strategies.md`](todo_new_strategies.md) and [`docs/todo_multipe_entry_iron_butterfly`](todo_multipe_entry_iron_butterfly).
