# Backlog

Open work, roughly in priority order. Only open items are listed; finished work is in `memory-bank/history.md`.

## 1. Weekly MFA: Gateway lifecycle decoupled, weekly cycle still to prove

**Problem:** IB forces a daily Gateway restart, and each one used to end in a full login with 2FA on the phone. The target is MFA once a week (IB expires the session on Sunday, about 01:00 ET).

**Cause (from the code, never confirmed in logs):** the farm started IBC through `ib_async.Watchdog`. At the daily auto-restart the API socket dropped, the Watchdog called `IBC.terminateAsync()` and killed IBC's start script, which is the process that relaunches Gateway with `-Drestart=...` (no authentication). Then it cold-started IBC again: full login and 2FA.

**Fix (done 2026-12-19/20, details in `memory-bank/history.md`):** the farm never starts, stops or restarts Gateway. Gateway + IBC run in a Podman container per instance under systemd ([`linux-containers.md`](linux-containers.md)); the farm only connects and reconnects. The daily restart without 2FA is proven on `live` (2026-12-20, `autorestart file found ... authentication will not be required`), and the farm-side reconnect was seen across that real restart.

### Still to prove

- [ ] **Weekly stop/start timers, first real Sunday.** The timers are written and rehearsed on 2026-12-21 ([`linux-containers.md`](linux-containers.md), "Weekly stop and start") but **not enabled yet**: `systemctl --user enable --now ib-gateway-weekly-stop.timer ib-gateway-weekly-start.timer`. First real run: Sunday 2026-12-27 (stop 06:30 CET, start 12:00 CET; the Gateways were cold-started on 2026-12-20). Then check: both stop at 00:30 ET without error, the Telegram notice arrives before the first prompt, both approvals work, the farm reconnects (`live` too, only `live-read` was rehearsed). Also check the journal of both units: `autorestart file found` on Monday to Saturday at the real `AUTO_RESTART_TIME` (07:01 AM New York) and `full authentication will be required` after the Sunday start. Do the two `autorestart` files clash? What happens if nobody approves (`start-gateways.sh` stops that instance after `LOGIN_TIMEOUT`, the second one is not started)?
- [ ] **Cold start with 2FA while the farm waits** (farm started first, container started and approved afterwards). The wait itself is checked through a delayed forwarder only.
- [ ] **A real Gateway restart with a working order** (`strategy` bot): fill during the outage, and the SPX option order (IB error 201: product verification in Client Portal).
- [ ] **Connection state and alerts:** expose `connected`, last connect time and last disconnect reason; log stable tokens. The `gateway_monitor` bot reports drops, connects and a half-dead Gateway, but it starts after the first connect, so a farm that waits for a Gateway at start (2FA pending) is only visible in the log. Decide how you learn that 2FA is pending.
- [ ] **Half-dead Gateway after a real laptop sleep.** Sleep (WSL2 VM freeze) is not an outage the Gateway notices: on 2026-12-20 `live` came back by itself without 2FA, but on 2026-12-19 `live-read` came back half-dead (socket open, contract lookups timed out, container "healthy"). The probe (`deploy/probe-gateway.py`) and the `gateway_monitor` bot (alert, then container restart after `grace_seconds`; one 2FA prompt) are done and verified with `podman pause`; not yet seen after a real sleep. Still to consider: a container health check that does the same, and a forced reconnect without a container restart. A real server must not sleep; on the laptop run the probe after every resume.
Dropped as superseded by the container setup: confirming the Watchdog cause in the logs (the code is gone), and a Windows Task Scheduler task for standalone IBC (Linux units replace it; reopen only if Windows must run Gateway again).

## 2. Run on Linux

**Goal:** run the farm and its IB Gateway on a Linux machine (cheaper). **Chosen approach (2026-12-19): IB Gateway + IBC in one rootless Podman container per instance, run by systemd through Quadlet; the farm runs natively under systemd on the host.** Decision, evidence and install steps: [`linux-containers.md`](linux-containers.md). Units: [`deploy/quadlet/`](../deploy/quadlet). A native Gateway install is the fallback. Both containers (`live`, `live-read`) have been running side by side with real logins since 2026-12-20; the weekly proof is item 1.

**Gateway side**

- [ ] Health check kill: confirm that a health-check kill inside one IB session does not force 2FA. If it does, lengthen the health tolerance or drop `HealthOnFailure=kill`.
- [ ] Gateway version: decide when to move off the pinned `10.50.1l` image; build an own image from gnzsnz's `stable/Dockerfile` if needed. gnzsnz's image switches from IBC to `ibcontroller` on `master` not before 2027-01-10 (breaking change): stay on a pinned tag until you have read the migration guide.
- [ ] Settings files: [`linux-containers.md`](linux-containers.md) still says no login has completed and that the layout of the settings directory is unknown. Look at `~/ib-gateway/<instance>/settings` and update the doc.

**Farm side**

- [ ] Run the farm under systemd per instance (`WorkingDirectory` = repo root because `logs/` and `data/` are relative; `Restart=on-failure`, `After=` the Gateway service, `TimeoutStopSec` above the shutdown time). No farm unit exists in `deploy/` yet. Add a smoke check for it.
- [ ] Signal handling: `trading_bot_farm.py` (lines 66-67) uses `signal.signal` with an `asyncio.Event`; switch to `loop.add_signal_handler` for SIGTERM/SIGINT on POSIX (keep the Windows fallback) so `systemctl stop` shuts down gracefully and protective orders stay.
- [ ] Config: `connection.host` stays `127.0.0.1` (the container publishes the ports on loopback only). Farm secrets in files readable by the service user only. Time zone and `tzdata` must match what the config expects.
- [ ] Logs: files under `logs/<instance>/` already; add a stdout/journald-friendly option if wanted.
- [ ] Migrate data: stop on Windows, `python db_tool.py export data/live_positions.db out.json.gz`, import on Linux with `--dry-run` first.
- [ ] Write the runbook: first start, the weekly routine (restart everything together once a week: Gateway units first, then the farm, approve the 2FA while the farm waits; decided 2026-12-20), upgrade of Gateway and IBC, backup and restore of `data/`.

`python -m pytest tests -q` passes on Linux (210 passed).

### Container projects considered

Research from 2026-12-19. gnzsnz's image was pulled and started with dummy credentials under Podman 6.1.2; the others are from READMEs only.

| Project | Notes |
|---|---|
| [gnzsnz/ib-gateway-docker](https://github.com/gnzsnz/ib-gateway-docker) | Most used (1.3k stars), MIT, active (pushed 2026-12-18). Gateway or TWS + IBC + Xvfb + socat relay. Env vars include `AUTO_RESTART_TIME`, `TWS_COLD_RESTART`, `TWOFA_TIMEOUT_ACTION`, `READ_ONLY_API`, `TWS_SETTINGS_PATH`, `*_FILE` secrets; optional VNC. README does not mention Podman. Its scripts are also a reference for a native Linux install. |
| [UnusualAlpha/ib-gateway-docker](https://github.com/UnusualAlpha/ib-gateway-docker) | Related lineage, smaller feature set. |
| [heshiming/ibga](https://github.com/heshiming/ibga) | Headless, claims daily restart handling and 2FA support; README is thin. |
| [code-hustler-ft3d/ibg-controller](https://github.com/code-hustler-ft3d/ibg-controller) | Not IBC: Python controller plus a Java agent. TOTP 2FA, adopts Gateway's own daily restart, `/health` endpoint. Created 2026-04, MIT, young. |

Answered in [`linux-containers.md`](linux-containers.md): rootless Podman works with `UserNS=keep-id:uid=1000,gid=1000`; the API port is published on `127.0.0.1` only; settings are a bind mount; the password is a Podman secret read through `TWS_PASSWORD_FILE`; a Podman health check on the API port restarts a stuck container. A later web UI or farm container is still open.

## 3. Secrets in git, and the obsolete `ibc_config.ini` files

`config/live/ibc_config.ini` and `config/live-read/ibc_config.ini` are copies of IBC's full sample file. Nothing reads them any more: the farm no longer starts IBC, and the containers get user, password, trading mode and the other IBC settings from environment variables, Podman secrets and the Quadlet units (`linux-containers.md`, "IBC `config.ini` key to image environment variable"). They are only kept for a possible standalone (Windows) IBC. Both have non-empty `IbLoginId` and `IbPassword`.

- [ ] Confirm whether the values are real (history back to `4226a1f`). If so, rotate the IB password and purge history.
- [ ] Stop tracking credentials in any case. Preferred: delete both ini files (the container settings replace them) and update `memory-bank/environment.md`. If a standalone IBC is still wanted: empty values, or `.gitignore` plus a `.example` file, reduced to the keys that Gateway really needs.
- [ ] Make sure no other secret-bearing file is tracked (`git ls-files | grep -i secret` shows none today; `.secret-config.yaml` is ignored).

## 4. Migrate to `ib_async` 3.x

`requirements.txt` pins `ib_async>=2.1.0,<3`. A trial on 3.1.0 (2026-12-19, not committed) showed:

- `from ib_async.order import LimitOrder, StopOrder, MarketOrder` fails. The classes live at the top level, `from ib_async import LimitOrder, StopOrder, MarketOrder`, which already works on 2.1.0 too. Affects `bots/strategy/bot.py:11` and `tests/test_order_service.py:20`. `framework/limit_chaser.py`, `framework/broker_exits.py` and `tests/test_optionomega_services.py` already import from the top level.
- `OrderStatus` numeric fields (`filled`, `remaining`, `avgFillPrice`, `lastFillPrice`) default to `None` instead of `0.0`, so `float(status.filled)` and friends in `framework/order_service.py` (around lines 534 to 597) raise `TypeError`. The trial had 10 failures, all in `test_order_service.py` and `test_optionomega_services.py` (`LimitChaser`).
- Review the 3.x release notes for other behaviour changes (order catalog in `ib_async.ordertypes`), run the full suite on 3.x and on 2.x, and unpin to `>=3`.
- [ ] Do the migration with tests for `None` status fields, then raise the lower bound.

## 5. Other open items

- [ ] Wire exit conditions into later strategies (`framework/exit_conditions.py` is prepared; `strategy` builds the evaluator but never calls it).
- [ ] Finish the `optionomega` bot (strike selection, combo building, entry chase, broker exits, deadline close). See `memory-bank/bots/optionomega.md`.
- [ ] State reconciliation loop: compare virtual positions with `ib.positions()`, handle manual closes, set `NEEDS_RECONCILIATION` / `PARTIALLY_EXPIRED`.
- [ ] Support a frozen data mode (original backlog line).
- [ ] New strategies: see [`todo_new_strategies.md`](todo_new_strategies.md).
- [ ] Remove or use `FlexConfig` (required in config, never read). A daily performance report (opening premium vs exit fills) via Flex queries was an old idea.
- [ ] Paper-validate BAG execution reports and bracket (TP/SL) behaviour; decide how to treat combo vs leg fill rows in `fills`.
- [ ] `show_db.py` summary view (open positions with legs and net leg quantities).
- [ ] Ideas from the old roadmap: scale into butterflies over several entry windows; dynamic adjustments (rolling, delta hedging) when exit thresholds approach; read-only dashboard (will be part of the web UI container).
- [ ] Strategy bot: an order that IB reports `Filled` without `avgFillPrice` after an outage gets no brackets (critical log). If that happens in practice, read the price from `trade.fills` instead.
- [ ] Wide-spread markets: mid-price sampling may need longer monitoring or wider premium bounds (known limitation of `strategy`).
