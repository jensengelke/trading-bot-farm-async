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

- [x] **Cold start with 2FA while farm is waiting** (tested 2026-12-21 on `main`; details in [`docs/linux-containers.md`](linux-containers.md), "Weekly stop and start")
  - Start the farm first (waiting for Gateway connection on backoff loop).
  - Start and approve the Gateway container afterwards.
  - Verify that the farm connects cleanly upon Gateway availability and initializes all bots.
  - Result: farm connected 21 s after the Gateway login (next backoff attempt, cap 60 s), all 5 bots initialized, no restart or traceback. Not covered: the `bot` instance.

- [x] **Gateway restart with a working order: option combo placement and chase across an outage** (tested 2026-12-21 on `bot`; details in [`memory-bank/bots/strategy.md`](../memory-bank/bots/strategy.md), "Connection loss")
  - Check option combo placement and error handling (IB error 201: product verification in Client Portal).
  - Verify the `strategy` bot keeps chasing its entry after a connection loss with the order working.
  - Setup: real `strategy` bot code (`_execute_trading_logic`, `_place_strategy_order`), real `IBConnectionManager` and `OrderService`; a throw-away script (not in the repo) fixed the strikes and the start price and ran the bot through a local relay port that aborts the bot's sockets while the Gateway keeps running (no 2FA). XSP 1 DTE (2026-12-22), sell put 730 / buy put 729, 1 contract, start -0.40, chase step 0.05, `max_price_adjustments: 2`, `price_adjustment_wait_seconds: 30`, outage 30 s right after the order was moved to -0.35.
  - Error 201 first run (04:22 ET): IB rejected the combo ("Not allowed to open a position ... login to Client Portal and verify with the token we emailed you ... wait several minutes to re-transmit"). The bot handled it cleanly: position `CANCELLED`, "terminal state 'Inactive'", entry ended, nothing on IB's book. After the account owner logged into Client Portal the same order was accepted (no 201).
  - Result with the order accepted: the order sat on IB's book at -0.40 (`Submitted`), was moved to -0.35 after 30 s, the connection was cut 3 s later. IB's book (seen from a second client) kept the order at -0.35 during the outage. The reconnect needed 3 attempts (waits of 5 s, 10 s and 20 s) and came back about 35 s after the drop, 5 s after the relay was reachable again. After it `OrderService` set the position back to `ENTRY_PENDING`, the bot found the order again by `orderRef` ("re-attached after reconnect: Submitted") and continued: -0.30 (adjustment 2/2). After the adjustments were used up the bot cancelled the order, and IB's book was empty at the end.
  - Not covered: the test ran at 04:40 ET, **before the XSP session** (IB warning 399: the order is not sent to the exchange until 08:30 US/Central), so the order could not fill. The Gateway itself was not restarted (only the client sockets dropped).

- [x] **Order fills during Gateway downtime** (tested 2026-12-21 on `bot`, XSP, session open; details in [`memory-bank/bots/strategy.md`](../memory-bank/bots/strategy.md), "Fill during an outage")
  - Verify `strategy` bot behavior when the opening order fills while the connection is down: fill found after the reconnect (`Filled` on the new `Trade`, `avgFillPrice` present or missing), brackets placed on the live connection only, position `OPEN`.
  - Setup: same throw-away relay harness as the chase test (real bot code, real `OrderService`); XSP 1 DTE (2026-12-22) put credit spread 730/729, start -0.25 (not marketable), relay cut 6 s after placing for 50 s, and a second connection with the bot's client id made the working order marketable during the cut, so IB filled it while the bot was offline.
  - Result: the fill came at -0.22 during the outage. After the reconnect IB replayed the order as `Filled` with **`filled=0` and `avgFillPrice=0`**, but `trade.fills` held the three executions. The old code left the position `CANCELLED` (stored `filled_quantity` 0), logged `critical` "fill price unknown" and placed **no brackets** (a real bug, found by this test). Fixed with `resolve_fill` (see "Strategy bot fill price fallback"); the already stored fills re-synced to `OPEN` at -0.22.
  - Not covered: a real Gateway restart (only the client sockets dropped) and a partial fill during the outage.

- [x] **Half-dead Gateway recovery after host sleep** (tested 2026-12-21 on `main` with `podman pause`; details in [`docs/gateway_monitor.md`](gateway_monitor.md), section 4)
  - Simulate host sleep / network freeze with `podman pause`.
  - Verify `gateway_monitor` bot detects unresponsive SPX contract lookup, sends warning, triggers container restart after `grace_seconds` (default 5 min), and farm reconnects after 2FA.
  - Verify standalone probe (`deploy/probe-gateway.py`) reports failure accurately.
  - Result: pause 10:47:44; the standalone probe failed with exit 1 (at `connect`: a frozen process does not answer the handshake); the monitor's SPX lookup failed twice and the half-dead warning came at 10:49:01; no further messages while half-dead; at 10:54:32 (331 s after the window started) it restarted the container; 2FA approved, farm reconnected 10:55:19, probe OK again, no error in the logs besides the expected warnings. Telegram delivery was checked via the log only (no send-failure entry), not on the phone. Not covered: the `bot` instance, and a Gateway that accepts the connection but has lost IB's servers (only unit-tested).

- [x] **BAG execution reports & bracket (TP/SL) behavior** (tested 2026-12-21 on `bot`, XSP, not paper; details in [`memory-bank/bots/strategy.md`](../memory-bank/bots/strategy.md), "Fill during an outage")
  - Paper-validate multi-leg combo execution and bracket order handling.
  - Determine fill record conventions for combo vs leg fill rows in `fills` database table.
  - Result, fills: one BAG order produces **three** executions with the same `orderRef`: one `BAG` row (`.01.01`, the combo price, for example -0.22) and one `OPT` row per leg (`.02.01`, `.03.01`, leg prices 1.32 / 1.54). The commission report arrives **per leg row** (1.00 each); the BAG row never gets a commission. The same holds for a closing order. `orders.avg_fill_price` and `virtual_positions.signed_entry_price` / `closing_fill_price` must come from the BAG row; summing commissions over all rows of the position gives the total.
  - Result, brackets: after the fill the real `_place_bracket_orders` placed a GTC `STP` (aux -0.65) and a GTC `LMT` (-0.10) as BAG SELL orders on a -0.22 entry (factors 3.0 / 0.5); IB accepted both (`PreSubmitted` / `Submitted`). IB warned 2109 ("Outside Regular Trading Hours is ignored") on the stop, harmless. Both were cancelled through `OrderService.cancel_order` (IB 202, DB `Cancelled`). A `close` order (SELL BAG LMT -0.30) filled at -0.23, set the position `CLOSED` at -0.23 and left no order behind.
  - Not covered: a bracket order actually triggering (TP or SL fill closing the position and cancelling the other leg of the bracket) and the stop's fill behaviour on a BAG.

- [x] **Strategy bot fill price fallback** (implemented and tested 2026-12-21; unit tests plus the live case above)
  - Verify price resolution when IB reports `Filled` without `avgFillPrice` (e.g., after reconnect); test fallback to reading price from `trade.fills`.
  - Result: `framework/order_service.py: resolve_fill` takes quantity and price from `orderStatus` when both are set, otherwise from the executions in `trade.fills` (BAG rows only for a combo, size-weighted average). `OrderService` (order row, order event, position entry/closing price) and the `strategy` bot (bracket prices) use it. 237 tests pass.
  - `ib_async` 3.x (`OrderStatus` numbers default to `None`) is covered by the migration item below.

- [x] **Wide-spread market mid-price sampling** (read-only probe 2026-12-21 on `bot`, XSP, a few minutes after the 09:30 ET open; details in [`memory-bank/bots/strategy.md`](../memory-bank/bots/strategy.md), "Mid price sampling")
  - Test mid-price sampling with volatile or wide-spread option contracts; evaluate monitoring duration and premium boundary adjustments.
  - Result: the real `strategy_jadelizzard` config with `test_mode` (delta 0.30, 7 DTE: sell 727 P, sell 742 C, buy 745 C) sampled -2.77 over 10 s (10 samples) and set -2.75, inside its band -3.5 to -2.5; no order. Five more combos were sampled for 60 s. A longer window changes the mean little (for example -0.504 over 10 s, -0.528 over 60 s on a drifting 7 DTE call spread; -0.176 / -0.165 on the 1 DTE put spread); the spread width matters more: a far-dated monthly (20270115) had 0.16 wide legs, a mid of -0.13 but a worst case (natural) of +0.03 and best case -0.29. Far-OTM legs with bid 0 or 0.01 give mids around 0.
  - Conclusion: 10 s is enough near the money; no config or code change made. Observations for later: a leg with `bid == 0` is skipped, so a combo with such a leg ends with "No valid mid prices collected" and no entry (safe); the premium band clips a mid outside it to the band edge, which for a wide-spread combo can mean a limit price far from the mid.
  - Not covered: a really volatile moment (news, first minutes), and a combo with a one-sided quote.

- [ ] **OptionOmega & exit conditions validation**
  - Validate strike selection, combo building, entry chase, and deadline exit workflows once implemented.

---

## 2. To Change

Code and configuration changes for the framework and bots:

- [x] **POSIX signal handling for graceful systemd shutdown**
  - In `trading_bot_farm.py`, update signal handling to use `loop.add_signal_handler` for `SIGTERM` and `SIGINT` on POSIX environments.
  - Ensures clean shutdown and order safety when systemd sends `SIGTERM` during `systemctl stop`.

- [x] **Migrate to `ib_async` 3.x** (done 2026-12-21; 258 tests pass on `ib_async` 3.1.0)
  - Top-level imports: change `from ib_async.order import LimitOrder, StopOrder, MarketOrder` to `from ib_async import LimitOrder, StopOrder, MarketOrder` (affects `bots/strategy/bot.py`, `tests/test_order_service.py`).
  - Handle `OrderStatus` numeric fields defaulting to `None` instead of `0.0` (`status.filled`, `status.remaining`, `status.avgFillPrice`, `status.lastFillPrice`) in `framework/order_service.py` (around lines 534–597) and `framework/limit_chaser.py`.
  - Add unit tests for `None` status fields, run full test suite on `ib_async` 3.x, and update `requirements.txt` to unpin `>=3`.
  - Result: imports are top-level; `limit_chaser` reads quantity and price through `resolve_fill`; `order_service` (`remaining_quantity`) and `formatters.format_order_fill` treat `None` as 0. Also found: 3.x deprecates `CommissionReport.commission` (removed in 4.0) and `CommissionReport(commission=...)` no longer constructs; code and tests use `commissionAndFees`. `requirements.txt` is `ib_async>=3`. Not covered: a live run against a real Gateway on 3.x.

- [x] **Rotate the IB credentials that were committed in `ibc_config.ini`**
  - The files `config/bot/ibc_config.ini` and `config/main/ibc_config.ini` are removed from the tree (2026-12-21), but `IbLoginId` and `IbPassword` still have values in git history (first commit `4226a1f`). Change the IB password (and username if it is a real login) for both accounts, update the Podman secrets, and rewrite history or keep the repository private. 
  - No credential rolling necessary. These were just the default values of config.ini and never valid for any account.

- [x] **Wire exit conditions into strategies**
  - Connect `framework/exit_conditions.py` evaluation into `strategy` bot and future trading strategies.
  - Done for the `strategy` bot (2026-12-22, unit-tested only, not run against a Gateway). Future strategies use the same pieces (`ExitConditionEvaluator`, `calculate_position_greeks`).

- [x] **Complete OptionOmega bot** (2026-12-22, unit-tested only, not run against a Gateway)
  - Done: entry conditions (adapter to `EntryConditionEvaluator`), strike selection (delta bisection, offsets, underlying offset, fixed), combo building, entry chase, broker take profit / stop loss, deadline close, restart recovery of missing protection, `align_to_minute`, stop `trigger_method`. See [`docs/optionomega.md`](optionomega.md) and [`memory-bank/bots/optionomega.md`](../memory-bank/bots/optionomega.md).
  - Open, see the next item.

- [ ] **Validate the OptionOmega bot on paper, then enable it**
  - Release gate of [`optionomega_bot_plan.md`](optionomega_bot_plan.md): IB accepts the BAG limit order with `SMART`, the GTC take profit / stop loss as one OCA group on the combo, the soft-exit close and the stop `trigger_method`. Check the tick (coarsest leg `minTick`) and the `liquidHours` parsing against a real contract, and how long the delta bisection takes. Then add a config to `config/bot`.
  - Not built: `exit.managed_exits` (no rule format defined; a non-empty list fails startup), condition `unit: points` and `timeframe: minute` (fail startup).

- [x] **State reconciliation loop**
  - Done: `PositionReconciler` (`framework/reconciliation.py`) compares virtual database positions and legs against `ib.positions()`, detects expired legs and updates position status (`CLOSED` or `PARTIALLY_EXPIRED`), detects manual broker-side closes, cancels orphan protective orders, and marks mismatches as `NEEDS_RECONCILIATION`. Integrated into `OrderService.sync_from_ib` and available as a periodic background loop (`start_reconciliation_loop`). Tests in `tests/test_reconciliation.py`.

- [x] **Database summary view (`show_db.py`)**
  - Done: `python show_db.py data/<instance>_positions.db --summary` lists open (exposed) positions with their legs and signed net leg quantities (BUY positive, SELL negative, `ratio * position quantity`), plus the net quantity per contract over open legs. Opens the database read-only. Tests: `tests/test_show_db.py`.

- [ ] **Support mock service for strategy testing**
  - Add offline/replay data mode for testing strategy logic without a live Gateway.
  - Work with historic data for the underlying
  - Use Black/Scholes Model to simulate option prices
  - Support slippage and bid/ask spreads

- [ ] **`dax_income` bot (DAX put credit spread income strategy)**
  - Spec: [`DAX_Income_strategy.md`](DAX_Income_strategy.md), the last section wins. User doc: [`dax_income.md`](dax_income.md), memory bank: [`bots/dax_income.md`](../memory-bank/bots/dax_income.md).
  - **Done 2026-12-22:** bot written, unit-tested and enabled in `main` (`config/main/dax_income.yaml`, own Telegram bot `dax_strategy`): entry conditions, ranked proposals with Accept/Refresh/Reject, DAY limit order at mid, GTC take profit after the fill, hedge butterfly proposal, VIX alarm message, copyable leg strings (`DAX:-270122P24400x3@72.1,...`). Framework parts: `framework/indicators.py`, `framework/daily_closes.py`, `TelegramClient` extension.
  - **Live check 2026-12-22 on `main`:** proposal arrived, Accept placed the combo order (accepted by IB with `SMART`, 0.1 price tick, size from `NetLiquidation` in EUR), the delta-band search took about 50 s, and a manual cancel in TWS was recognised (position `CANCELLED`, "not filled" message). **Not yet seen live:** a fill with the GTC take profit placed after it, the hedge proposal and its order, the VIX alarm at 22:30 and a restart with an open tranche.
  - **TODO: closing orders.** Exact order types for the VIX alarm exit of tranches and hedge, the hedge dissolve and the roll (limit at mid vs. chase, combo vs. single legs, what if the market is closed or wide). Decided 2026-12-22 to leave this open: the VIX alarm only sends the message "close all your open positions at tomorrow's open" (when the bot has open positions); nothing is closed automatically.
  - Not built: spreading new tranches over different expiries ("positions spread over the possible expiries" in the spec), several hedge variants (one butterfly is offered), persisting the handled days (a restart can resend the daily message; old buttons answer "Outdated proposal").
  - To look at: the option chain lists strikes that do not exist for every expiry, so each proposal logs many IB error 200 lines (harmless, the bot skips them; filter by listed strikes per expiry or silence the warning). A first Telegram send hit "connection reset" and succeeded on the retry.
  - EdgeSeeker links: the URL ends in a signed suffix (`~d9a8d938d940`) that is not any common hash of the URL, so the bot cannot build working links. Only the leg string is sent. Ask EdgeSeeker for an unsigned import format or API if links are wanted.
  - Unused framework ideas, only needed if other strategies want them (the bot does not use them): shared condition context (existing `evaluate` signatures kept as adapter), condition types (`index_level`, `rsi_range`, `ema_cross`, `index_compare`, `time_of_day`), exit rules with `scope` (position/bot), `mode` (any/all), `action` (also closes "Wire exit conditions into strategies"), a small proposal sink beside `order_service`. A proposals DB table would need a schema bump, avoid if possible.
  - Data contracts: VIX `Index VIX CBOE USD`, VIX9D `Index VIX9D CBOE USD`, VDAX `Index V1X EUREX EUR`, DAX `Index DAX EUREX EUR`, options `ODAX` on `EUREX`, multiplier 5. On `main` live ticks for the indices fail with error 354, only delayed data (type 3) works; ODAX quotes and Greeks are live.

- [ ] **New strategies**
  - Implement multi-entry iron butterfly and additional strategies outlined in [`docs/todo_new_strategies.md`](todo_new_strategies.md) and [`docs/todo_multipe_entry_iron_butterfly`](todo_multipe_entry_iron_butterfly).
