# Development Backlog

This backlog tracks active development work in this workspace, organized into testing/validation items (**To Test**) and code/configuration improvements (**To Change**).

Target Linux machine deployment, systemd unit registrations, and host administration runbooks are tracked separately in [`docs/linux-containers.md`](linux-containers.md).

Finished items are not kept here: they live in [`memory-bank/history.md`](../memory-bank/history.md) and in the bot and framework documentation it links.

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

- [ ] **OptionOmega & exit conditions validation**
  - Validate strike selection, combo building, entry chase, and deadline exit workflows once implemented.
  - Paper instance and commented sample configs are ready: [`docs/linux-containers.md`](linux-containers.md), "Demo instance (paper trading)" (`config/demo/strategy_demo.yaml` for the `strategy` `exit_conditions`, `config/demo/optionomega_demo.yaml` for profit target, stop loss and deadline close).
  - **Done 2026-12-22 (`strategy` exit condition on paper):** entry fill, take profit and stop loss, `position_delta` close, TP/SL cancelled after the close fill. **Farm restart with an open position works:** the position opened at 18:51 survived two farm restarts (19:07 and 19:10) and was closed by the exit condition in the third run; a second cycle (fill at 19:16, close 4 s later) worked too. Still to see: a close that needs price adjustments or is cancelled, the take profit or stop loss filling by themselves, and a threshold that triggers on a falling market instead of a lowered one.
  - **Open:** run `optionomega_demo` (entry window 10:00 to 11:00 ET, first with `test_mode: true`), then check in TWS: BAG order accepted, take profit and stop loss as one OCA group, deadline close (set the minutes high to force it). Stop the live Gateway of the shared user first (IB error 10197), and restart the farm before the run (see the `PROTECTION REJECTED` item below).

---

## 2. To Change

Code and configuration changes for the framework and bots:

- [ ] **Validate the OptionOmega bot on paper, then enable it**
  - Release gate of [`optionomega_bot_plan.md`](optionomega_bot_plan.md): IB accepts the BAG limit order with `SMART`, the GTC take profit / stop loss as one OCA group on the combo, the soft-exit close and the stop `trigger_method`. Check the tick (coarsest leg `minTick`) and the `liquidHours` parsing against a real contract, and how long the delta bisection takes. Then add a config to `config/bot`.
  - Not built: `exit.managed_exits` (no rule format defined; a non-empty list fails startup), condition `unit: points` and `timeframe: minute` (fail startup).

- [ ] **False `PROTECTION REJECTED` after a closing fill (found 2026-12-22 on paper)**
  - `framework/order_service.py` `_on_error` calls the protection-rejected listeners for every IB error on a take profit or stop loss order. After a close fill the framework cancels both orders and IB answers with error 202 "Order Canceled", so a normal close is reported as `CRITICAL PROTECTION REJECTED ... Halting further entries for safety!`.
  - The listeners are global: `bots/optionomega/bot.py` `_on_protection_rejected` also reacted to the orders of `strategy_demo` and set `_protection_failed`, which stops its entries and its protection placement until the farm restarts. Fix: ignore 202 and other informational codes for orders the framework cancelled itself (or whose position is `CLOSED`), and let each bot react only to positions of its own `bot_id`. Add a test for both.

- [ ] **Market data problems must be visible in the bot log**
  - On the paper Gateway the `strategy` bot only logged `Could not get valid current price from ticker: last=None, close=None` (IB error 10197 "No market data during competing live session", reproduced with a separate client; the error was in no log of the run). Log the IB error of a market data request (10197, 354, 10089, 10090, 10186) with its meaning in the bot log, and document the codes for the bots.
  - Optional: a `market_data_type` option for `strategy` and `optionomega` (like `dax_income`: 1 live, 3 delayed) so the paper account can run with sharing switched off, i.e. without stopping the live Gateway. Decide first whether delayed prices are acceptable for the paper tests (the fill logic of the bots uses the mid price).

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
  - To look at: the option chain lists strikes that do not exist for every expiry, so each proposal logs many IB error 200 lines (harmless, the bot skips them; filter by listed strikes per expiry or silence the warning). A first Telegram send hit "connection reset" and succeeded on the retry.
  - EdgeSeeker links: the URL ends in a signed suffix (`~d9a8d938d940`) that is not any common hash of the URL, so the bot cannot build working links. Only the leg string is sent. Ask EdgeSeeker for an unsigned import format or API if links are wanted.
  - Unused framework ideas, only needed if other strategies want them (the bot does not use them): shared condition context (existing `evaluate` signatures kept as adapter), condition types (`index_level`, `rsi_range`, `ema_cross`, `index_compare`, `time_of_day`), exit rules with `scope` (position/bot), `mode` (any/all), `action` (also closes "Wire exit conditions into strategies"), a small proposal sink beside `order_service`. A proposals DB table would need a schema bump, avoid if possible.
  - Data contracts: VIX `Index VIX CBOE USD`, VIX9D `Index VIX9D CBOE USD`, VDAX `Index V1X EUREX EUR`, DAX `Index DAX EUREX EUR`, options `ODAX` on `EUREX`, multiplier 5. On `main` live ticks for the indices fail with error 354, only delayed data (type 3) works; ODAX quotes and Greeks are live.

- [ ] **New strategies**
  - Implement multi-entry iron butterfly and additional strategies outlined in [`docs/todo_new_strategies.md`](todo_new_strategies.md) and [`docs/todo_multipe_entry_iron_butterfly`](todo_multipe_entry_iron_butterfly).
