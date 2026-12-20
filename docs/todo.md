# Backlog

Open work, roughly in priority order. Finished items move to `memory-bank/history.md`.

## 1. Weekly MFA: decouple the Gateway lifecycle from the farm

**Problem:** IB forces a daily Gateway restart, and every one of them currently ends in a full login with 2FA on the phone. The target is MFA once a week (IB expires the session on Sunday, about 01:00 ET).

**Cause (from the code, not yet confirmed in your logs):**

1. IBC can keep Gateway logged in all week. At the auto-restart time Gateway shuts itself down and IBC's start script (`StartIBC.bat` / `ibcstart.sh`) relaunches it in a loop with `-Drestart=...`, which reuses the stored session without authentication (`find_auto_restart` in IBC's `ibcstart.sh`; user guide, "AutoRestart"). This only works while that start script keeps running.
2. The farm starts IBC through `ib_async.Watchdog`. When Gateway shuts down for the auto-restart the API socket drops, `Watchdog.runAsync` treats it as a failure, and in its `finally` block calls `IBC.terminateAsync()`. That kills the start script and its whole process tree (`taskkill /F /T` on Windows, `terminate()` on Linux), so the relaunch loop is gone. The Watchdog then starts IBC again from scratch, which is a **cold start with full authentication and 2FA**.
3. Caveat: both secret configs set `start_only_if_not_running: true`. If Gateway is already running when the farm starts, no Watchdog is created and the farm only connects. Then the Watchdog is not the culprit for that session, but nothing reconnects after the restart either. So the first task below (check the logs) decides which case you are in.
4. `gateway_restart_time` and the "restart window" code in `framework/ib_connection.py` do not prevent the Watchdog case: the window code only logs. The `AutoRestartTime=` value in both `ibc_config.ini` files is empty, so the restart time is whatever is stored in Gateway's own "Lock and Exit" settings.

**Fix:** the farm must never start, stop or restart Gateway. IBC runs on its own, under the OS (a Task Scheduler task on Windows; a systemd service on Linux, see item 2), as IBC's user guide describes. The farm only connects, and reconnects when Gateway restarts.

### Tasks

- [ ] Confirm the cause. In the system logs of `live` around the daily restart time look for `Watchdog is stopping Gateway`, `Terminating`, and an IBC start with no `autorestart file found` line. Check that Gateway's "Auto restart" time is actually set (the ini value is empty).
- [x] **Auto-restart without 2FA proven on `live` (2026-12-20, Podman, Gateway side only).** Container started with `AUTO_RESTART_TIME` set 5 min ahead via a Quadlet drop-in (IBC logged `Auto restart time changed from 07:01 AM to 08:11 AM`). One 2FA approval at start. At 08:11 New York time exactly: `Restart in progress`, `IBC returned exit status 0`, `autorestart file found ... authentication will not be required`, Gateway relaunched with `-Drestart=...`, `Login has completed` after 9 s, no new 2FA prompt, container not restarted (uptime continuous), API answered data requests (time, DAX contract, account summary) afterwards. Second run the same day (restart target 09:17 NY): the **reconnect loop was seen across the real restart**. A farm-side `IBConnectionManager` client (read-only observer, client id 98) logged `Peer closed connection` and `disconnectedEvent` at 09:17:00, attempt 1 timed out (Gateway still starting), attempt 2 succeeded at 09:17:11 (`connectedEvent`, 11 s total), then data probes were fine. Still not seen: the Sunday session expiry.
- [ ] Run IBC standalone, as in the IBC user guide, so the start script keeps running across the restart (Windows today: Task Scheduler task from `Start TWS (autorestart).xml` adapted for Gateway; restart the task every 10 minutes only if not running). Set `AutoRestartTime` (ini) or the Gateway setting, and optionally `ClosedownAt` for Friday evening. Check `ExistingSessionDetectedAction` and the 2FA timeout settings (`ReloginAfterSecondFactorAuthenticationTimeout`, `TWOFA_TIMEOUT_ACTION`).
- [x] Add a **reconnect loop** to `IBConnectionManager` (plain `connectAsync`): reconnect after `disconnectedEvent` with backoff, tolerate Gateway being down for several minutes, never launch or kill Gateway. Done 2026-12-19; unit-tested with mocks. 2026-12-20: smoke test against the real `live-read` Gateway passed (client socket killed twice, reconnected both times on the same `IB` object, market data re-subscribed, `sync_from_ib` ran, `disconnect()` left no reconnect task). A real Gateway auto-restart is still unverified.
- [x] Re-attach after a reconnect via `ib.connectedEvent`: `OrderService.sync_from_ib`, open orders re-requested (`telegram` bot), market data re-subscribed (`MarketDataService`), market data type set again (`dax_spread_observation`). Bots with direct short-lived `reqMktData` calls are not restored.
- [x] Remove the farm-side IBC and Watchdog code (`_patch_ibc_for_windows`, `Watchdog` setup, `_connection_maintenance_loop`, restart-window logic, `start_only_if_not_running`, the `ibc.*` options that only they use) and the matching `IbcConfig` fields, tests and docs. Keep only what the connect path needs.
- [ ] **Laptop sleep (WSL2 VM freeze) is not an outage the Gateway notices** (2026-12-20, `live`, 14:19-15:07 CET): the whole user journal is silent in that window, so the container was frozen with the VM. On resume the Gateway came back by itself without 2FA (IBC only logged `Connecting to server...`). Earlier on 2026-12-19 `live-read` came back half-dead after a sleep (see next item) while `live` recovered, so the outcome after a sleep is not predictable. A real server must not sleep; for the laptop, expect to run the data probe after every resume.
- [x] Probe script and systemd timer written 2026-12-20 (`deploy/probe-gateway.py`, `deploy/systemd/`, `tests/test_probe_gateway.py`); see "Gateway probe" in `linux-containers.md`. Verified against real Gateways: success on logged-in `live`, failure (3 attempts, exit 1, unit `failed`) on a stopped one, timer fires on schedule. Still open: the real half-dead state.
- [x] **Half-dead alert and restart: `gateway_monitor` bot written 2026-12-20** (`bots/gateway_monitor/`, `config/<instance>/gateway_monitor.yaml`, `tests/test_gateway_monitor.py`, [`gateway_monitor.md`](gateway_monitor.md)). It also sends the connection drop/connect messages, so the `telegram` bot is no longer configured (YAML files removed, code kept). First half-dead probe: Telegram warning; recovers inside the window: "recovered", no restart; still failing after `grace_seconds` (default 300): Telegram "restarting now", then `restart_command` (`systemctl --user restart ib-gateway-<instance>.service`). Verified 2026-12-20 on `live-read` with `podman pause` (warning, restart after the window, 2FA, reconnect, all messages arrived); the restart costs one 2FA approval. Not yet seen after a real laptop sleep.
- [ ] **Half-dead Gateway check** (seen 2026-12-20 on `live-read` after the laptop slept: socket open, `reqCurrentTime` answered, but contract lookups and account summary timed out, no `disconnectedEvent`, no 2FA prompt until the container was restarted; the container health check only tests the TCP port, so it reported healthy). The reconnect loop cannot see this. Probe, alert and container restart are done (the monitor, previous item); still to consider: a container health check that does the same, and a forced reconnect without a container restart. **Probe design:** `managedAccounts()` and `accountSummaryAsync()` are served from a local cache in `ib_async` after the first call, so they prove nothing; use a fresh `reqAccountSummaryAsync` and a fresh `qualifyContractsAsync(Index('SPX', 'CBOE'))` (no market data subscription needed; the second one needs IB's servers and is the one that timed out in the half-dead state; `reqCurrentTime` alone does not catch it). Run it from outside the farm (systemd timer, own client id) so a hung farm is also noticed, and alert before restarting: a container restart costs a 2FA approval (see `linux-containers.md` open points).
- [x] **Retry the first connect** (2026-12-20): `IBConnectionManager.connect()` waits for Gateway with the reconnect backoff instead of raising, so the farm can be started before Gateway is up or logged in. Initial start only, as decided: the weekly routine restarts everything together. 5 tests; checked against the real `live-read` Gateway through a delayed forwarder. Not yet done on a real cold start with 2FA (farm started first, container started and approved afterwards).
- [x] **Strategy bot across a Gateway restart** (2026-12-20): waits for the reconnect, re-finds its order by `orderRef` (`ib_async` replaces the `Trade` on a drop), skips an entry whose connection stays down or drops during price sampling, places brackets only on a live connection and refuses to guess them from a fill without a price. `OrderService` takes a `CANCELLED` position back to `ENTRY_PENDING` / `OPEN` when IB replays the working or filled order. 23 tests, mutation-checked; the chase has a deadline after which a still-working order is cancelled instead of chased. Checked on `live` with a far-from-market IBM order across a dropped client socket (re-found as a new `Trade`, position `CANCELLED` then `ENTRY_PENDING`, modify and cancel worked). Still open: a real Gateway restart, a fill during the outage, the SPX option order (IB error 201: product verification in Client Portal).
- [x] **`verify` bots stay one-shot** (decided 2026-12-20): they check connectivity and market data once after a farm start; no reconnect handling wanted. Documented in `docs/verify.md`.
- [ ] Strategy bot: an order that IB reports `Filled` without `avgFillPrice` after an outage gets no brackets (critical log). If that happens in practice, read the price from `trade.fills` instead.
- [ ] Connection state and alerts: expose `connected`, last connect time and last disconnect reason; log stable tokens. Decide how you learn that 2FA is pending (the `gateway_monitor` bot reports drops and connects; it starts after the first connect, so a farm that waits for a Gateway at start is only visible in the log).
- [ ] Verify with a **paper** account across at least one auto-restart, then on `live-read`, then `live`. Document the result and the weekly procedure (who approves the Sunday 2FA).

## 2. Run on Linux

**Goal:** run the farm and its IB Gateway on a Linux machine (cheaper). **Chosen approach (2026-12-19): IB Gateway + IBC in one rootless Podman container per instance, run by systemd through Quadlet; the farm runs natively under systemd on the host.** Decision, evidence and install steps: [`linux-containers.md`](linux-containers.md). Units: [`deploy/quadlet/`](../deploy/quadlet). A native Gateway install is the fallback.

- [ ] **Container: first real login.** Create the Podman secrets, start `ib-gateway-live-read`, approve 2FA, confirm the API port opens and `ib_async` connects from the host (`127.0.0.1:4002`). Nothing past the login screen has been run.
- [ ] **Container: prove weekly MFA.** After the daily restart check the log for `autorestart file found ... authentication will not be required`. Also check that a health-check kill inside one IB session does not force 2FA. If it does, lengthen the health tolerance or drop `HealthOnFailure=kill`.
- [ ] **Container: second instance.** Run `live` and `live-read` together (separate settings directories, separate IB users) and confirm no `autorestart` file clash.
- [ ] **Container: Gateway version.** Decide when to move off the pinned `10.50.1l` image; build an own image from gnzsnz's `stable/Dockerfile` if needed. gnzsnz's image switches from IBC to `ibcontroller` on `master` not before 2027-01-10 (breaking change): stay on a pinned tag until you have read the migration guide.

- [x] Gateway on Linux: decided on the gnzsnz container image (see above and "Container projects considered"). Native install (offline installer, Java, IBC, Xvfb, `ibcstart.sh`) is only the fallback.
- [ ] Run Gateway under systemd (`Restart=always`, a stable `TWS_SETTINGS_PATH`, one service per instance: ports 4001 `live`, 4002 `live-read`, separate IB users) so the IBC start script keeps running across the daily auto-restart (item 1).
- [ ] Run the farm under systemd per instance (`WorkingDirectory` = repo root because `logs/` and `data/` are relative; `Restart=on-failure`, dependency on the Gateway service, `TimeoutStopSec` above the shutdown time).
- [ ] Signal handling: `trading_bot_farm.py` uses `signal.signal` with an `asyncio.Event`; switch to `loop.add_signal_handler` for SIGTERM/SIGINT on POSIX (keep the Windows fallback) so `systemctl stop` shuts down gracefully and protective orders stay.
- [ ] Config: `connection.host` stays `127.0.0.1` when Gateway is local; the Gateway only accepts local API clients by default (`TrustedTwsApiClientIPs`). Secrets in files readable by the service user only. Time zone and `tzdata` must match what the config expects.
- [ ] Manual 2FA access: VNC or X forwarding bound to localhost, or SSH tunnel, for the weekly approval and for first logins.
- [ ] Logs: files under `logs/<instance>/` already; add a stdout/journald-friendly option if wanted.
- [ ] Migrate data: stop on Windows, `python db_tool.py export data/live_positions.db out.json.gz`, import on Linux with `--dry-run` first.
- [ ] Write the runbook: first start, weekly 2FA, upgrade of Gateway and IBC, backup and restore of `data/`.
- [ ] Linux test pass: `python -m pytest tests -q` already passes on Linux (123 passed, 2 skipped). Add a test or smoke check for the systemd-facing parts you change.

### Container projects considered

Research from 2026-12-19. gnzsnz's image was pulled and started with dummy credentials under Podman 6.1.2; the others are from READMEs only.

| Project | Notes |
|---|---|
| [gnzsnz/ib-gateway-docker](https://github.com/gnzsnz/ib-gateway-docker) | Most used (1.3k stars), MIT, active (pushed 2026-12-18). Gateway or TWS + IBC + Xvfb + socat relay. Env vars include `AUTO_RESTART_TIME`, `TWS_COLD_RESTART`, `TWOFA_TIMEOUT_ACTION`, `READ_ONLY_API`, `TWS_SETTINGS_PATH`, `*_FILE` secrets; optional VNC. README does not mention Podman. Its scripts are also a reference for a native Linux install. |
| [UnusualAlpha/ib-gateway-docker](https://github.com/UnusualAlpha/ib-gateway-docker) | Related lineage, smaller feature set. |
| [heshiming/ibga](https://github.com/heshiming/ibga) | Headless, claims daily restart handling and 2FA support; README is thin. |
| [code-hustler-ft3d/ibg-controller](https://github.com/code-hustler-ft3d/ibg-controller) | Not IBC: Python controller plus a Java agent. TOTP 2FA, adopts Gateway's own daily restart, `/health` endpoint. Created 2026-04, MIT, young. |

Answered in [`linux-containers.md`](linux-containers.md): rootless Podman works with `UserNS=keep-id:uid=1000,gid=1000`; the API port is published on `127.0.0.1` only; settings are a bind mount; the password is a Podman secret read through `TWS_PASSWORD_FILE`; a Podman health check on the API port restarts a stuck container. A later web UI or farm container is still open.

## 3. Clean up `config/*/ibc_config.ini`

The farm passes user, password, trading mode, version and paths to IBC on the command line. The ini files are copies of IBC's full sample file with ~all options. Reduce each to only the values Gateway really needs, which will eventually be mounted into the Gateway container as settings files (for example `OverrideTwsApiPort`, `AcceptIncomingConnectionAction`, `ReadOnlyApi`, `AutoRestartTime`, `ExistingSessionDetectedAction`, `TrustedTwsApiClientIPs`, `TwoFactorDevice`, `ReloginAfterSecondFactorAuthenticationTimeout`, `CommandServerPort`, `StoreSettingsOnServer`).

- [ ] Inventory which settings IBC and Gateway really read (IBC user guide and sample ini), per instance.
- [ ] Decide which values are overwritten at runtime from `.secret-config.yaml` (ports, credentials, trading mode) and which stay in the file. Document that split.
- [ ] Remove `IbLoginId` and `IbPassword` from the tracked files (see item 4).
- [ ] Add a test that the retained keys are present, replacing the Windows-only checks in `tests/test_ibc_config.py` (two tests currently skip when `C:/IBC/*.ini` is missing).

## 4. Secrets in git

- [ ] `config/live/ibc_config.ini` and `config/live-read/ibc_config.ini` are tracked and have non-empty `IbLoginId` and `IbPassword` (history back to `4226a1f`). Confirm whether they are real. If so, rotate the IB password and purge history; in any case stop tracking credentials (empty values, or `.gitignore` plus a `.example` file).
- [ ] Make sure no other secret-bearing file is tracked (`git ls-files | grep -i secret` shows none today; `.secret-config.yaml` is ignored).

## 5. Migrate to `ib_async` 3.x

`requirements.txt` pins `ib_async>=2.1.0,<3`. A trial on 3.1.0 (2026-12-19, not committed) showed:

- `from ib_async.order import LimitOrder, StopOrder, MarketOrder` fails. The classes live at the top level, `from ib_async import LimitOrder, StopOrder, MarketOrder`, which already works on 2.1.0 too. Affects `bots/strategy/bot.py:11` and `tests/test_order_service.py:20`. `framework/limit_chaser.py`, `framework/broker_exits.py` and `tests/test_optionomega_services.py` already import from the top level.
- `OrderStatus` numeric fields (`filled`, `remaining`, `avgFillPrice`, `lastFillPrice`) default to `None` instead of `0.0`, so `float(status.filled)` and friends in `framework/order_service.py` (lines 519 to 570) raise `TypeError`. The trial had 10 failures, all in `test_order_service.py` and `test_optionomega_services.py` (`LimitChaser`).
- Review the 3.x release notes for other behaviour changes (order catalog in `ib_async.ordertypes`, Watchdog and IBC changes if IBC stays in the farm), run the full suite on 3.x and on 2.x, and unpin to `>=3`.
- [ ] Do the migration with tests for `None` status fields, then raise the lower bound.

## 6. Other open items

- [ ] Wire exit conditions into later strategies (`framework/exit_conditions.py` is prepared; `strategy` builds the evaluator but never calls it).
- [ ] Finish the `optionomega` bot (strike selection, combo building, entry chase, broker exits, deadline close). See `memory-bank/bots/optionomega.md`.
- [ ] State reconciliation loop: compare virtual positions with `ib.positions()`, handle manual closes, set `NEEDS_RECONCILIATION` / `PARTIALLY_EXPIRED`.
- [ ] Support a frozen data mode (original backlog line).
- [ ] New strategies: see [`todo_new_strategies.md`](todo_new_strategies.md).
- [ ] Remove or use `FlexConfig` (required in config, never read). A daily performance report (opening premium vs exit fills) via Flex queries was an old idea.
- [ ] Paper-validate BAG execution reports and bracket (TP/SL) behaviour; decide how to treat combo vs leg fill rows in `fills`.
- [ ] `show_db.py` summary view (open positions with legs and net leg quantities).
- [ ] Ideas from the old roadmap: scale into butterflies over several entry windows; dynamic adjustments (rolling, delta hedging) when exit thresholds approach; read-only dashboard (will be part of the web UI container).
- [ ] Wide-spread markets: mid-price sampling may need longer monitoring or wider premium bounds (known limitation of `strategy`).
