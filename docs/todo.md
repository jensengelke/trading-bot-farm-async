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
  - **First `optionomega` paper entry 2026-12-22:** time match, per-time latch, delta strike selection (731 short, 20261223 726 long, calendar), mid sampling and the premium filter worked. IB rejected the BAG order with error 10052 "Invalid time in force:Empty": `LimitChaser` created the entry and the soft-exit order without `tif`. Fixed the same day (`tif="DAY"` on both, test added); a rerun is needed to see the order accepted, the fill, and the GTC take profit / stop loss.
  - **Deadline close run on paper 2026-12-22:** the position (calendar, entry filled after the `tif` fix, take profit and stop loss placed) hit the deadline window (`...minutes: 110`), the bot cancelled both protective orders and started the soft exit. Chase 1 went 0.25, 0.24, 0.23 (the natural bid 0.23 sampled at the start is the floor) and was cancelled after 5 attempts because the market had moved down to about 0.19; the next cycle sampled again and the chase 2 order (`close#2`) filled at once at 0.19. So the deadline close needs a retry cycle when the market moves away: it works, but the floor is fixed per chase. Possible improvement: re-sample the natural bid between attempts. The same run showed the false `PROTECTION REJECTED` (fixed, see history).
  - **Open on `optionomega_demo`:** a take profit or stop loss filling on its own (and the other one cancelled by the OCA group), a restart with an open position, a `test_mode: true` run, and several entry times in one day with `max_open_positions` above 1. Stop the live Gateway of the shared user first (IB error 10197).

---

## 2. To Change

Code and configuration changes for the framework and bots:

- [ ] **Validate the OptionOmega bot on paper, then enable it**
  - Release gate of [`optionomega_bot_plan.md`](optionomega_bot_plan.md): IB accepts the BAG limit order with `SMART`, the GTC take profit / stop loss as one OCA group on the combo, the soft-exit close and the stop `trigger_method`. Check the tick (coarsest leg `minTick`) and the `liquidHours` parsing against a real contract, and how long the delta bisection takes. Then add a config to `config/bot`.
  - Not built: `exit.managed_exits` (no rule format defined; a non-empty list fails startup), condition `unit: points` and `timeframe: minute` (fail startup).

- [ ] **Restart or reconnect after a close flags closed positions `NEEDS_RECONCILIATION` (found 2026-12-22 on paper; fix this first, it can hit the live bots)**
  - Seen three times on `demo`: after a farm restart (19:29, both closed `strategy_demo` positions: `CRITICAL ... racing second fill; set to NEEDS_RECONCILIATION`) and after a Gateway restart without a farm restart (20:20, the closed `optionomega_demo` position, log line `IB reconnected: syncing orders and executions`). `show_db.py --summary` then lists them as open with all legs `OPEN`.
  - Cause (read from the code, not yet reproduced in a test): after a connect IB replays the order status `Filled` of the close order; the signature check in `OrderService._persist_status` (`_last_status`) sees a different tuple (empty after a restart; `filled=0` / `avgFillPrice=0` after a replay), so `_apply_final_status` runs again and the branch `role in CLOSING_ROLES and position.status == "CLOSED"` fires. The daily autorestart of `bot`/`main` (07:01 NY) and the weekly cycle make this likely for a live position that was closed earlier the same day.
  - Fix: a replayed final status of an order whose stored status and fill already match must not count as a second fill (compare with the stored order row, not only `_last_status`); add tests for restart and reconnect after a close. Clean up by hand: the three `demo` positions are in this state; with the farm stopped delete `data/demo_positions.db` (demo only, nothing live in it).

- [ ] **Entry skips are silent for the later times of the day**
  - `EntryScheduler.can_attempt_entry` returns False without a log line when the latch of the day (floating) or of the time (fixed) is used up or `max_open_positions` is reached, so a bot can look idle. Log the reason once per day or slot (the skip reason of the premium filter is already logged at INFO).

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
