# History

Completed work, newest first. One or two lines each. Details live in git history, [`docs/`](../docs) and the memory-bank files linked from [README.md](README.md). Entries derived from the earlier memory bank are marked (old notes).

## 2026-12

- 2026-12-20: First connect retried and strategy bot across a Gateway restart. `IBConnectionManager.connect()` waits for Gateway with the reconnect backoff (initial start only; checked against the real `live-read` Gateway through a delayed forwarder). `strategy` waits for the reconnect, re-finds its order by `orderRef` (`ib_async` replaces the `Trade` on a drop), skips an entry whose connection stays down, places brackets only on a live connection. `OrderService` takes a `CANCELLED` position back to `ENTRY_PENDING` or `OPEN` when IB replays the working or filled order. `verify` stays one-shot (decision). The chase has a deadline: after a long outage a still-working order is cancelled, not chased. 27 new tests (206 total). Checked on `live` with a GTC limit buy of 1 IBM @ 270 (cannot fill) across an aborted client socket: reconnect, order found again as a new `Trade`, position state restored, modify and cancel worked.
- 2026-12-19: Reconnect loop. `IBConnectionManager` reconnects the same `IB` object after `disconnectedEvent` (5 s doubling to 60 s, no give-up, cancelled by `disconnect()`). State restored on `connectedEvent`: `OrderService.sync_from_ib`, `MarketDataService` re-subscribe, `telegram` open orders, `dax_spread_observation` market data type. 9 new tests (138 total). 2026-12-20: smoke test on the real `live-read` Gateway passed (two forced socket drops). The first connect at start was not retried then (done 2026-12-20, see the entry above). Found a half-dead Gateway state after laptop sleep that the loop cannot detect (backlog item 1).
- 2026-12-20: Gateway probe: `deploy/probe-gateway.py` (connect, fresh account summary, SPX lookup, retries, exit code), systemd template `deploy/systemd/ib-gateway-probe@.{service,timer}` (no `[Install]`, started by hand), 11 tests (149 total). Checked on real `live` (OK) and stopped `live-read` (FAIL).
- 2026-12-20: `gateway_monitor` bot (`bots/gateway_monitor/`): Telegram messages for connection drop/connect, SPX lookup probe on the shared connection, half-dead warning, `restart_command` after `grace_seconds` (default 300), refused/dropped connection leaves the case to the reconnect loop. Config in `config/live` and `config/live-read`. The `telegram` bot is now unconfigured there (`telegram_notifier.yaml` removed, code and `docs/telegram.md` kept). Replaces a first standalone monitor script. 30 new tests (179 total). Verified end to end on `live-read` with `podman pause` (half-dead found after about 70 s, restart after 331 s, 2FA approved, farm reconnected, Telegram messages arrived).
- 2026-12-20: Second auto-restart run (target = start + 5 min): a detached farm-side `IBConnectionManager` observer saw `disconnectedEvent`, one failed attempt, `connectedEvent` after 11 s, data fine. Real-restart reconnect proven. Laptop sleep freezes the WSL VM (journal silent 14:19-15:07); `live` came back without 2FA.
- 2026-12-20: Auto-restart test on `live` (Podman): `AUTO_RESTART_TIME` set 5 min after login; at that time Gateway restarted inside the container, `autorestart file found`, login in 9 s, no 2FA. Daily MFA avoided; Sunday expiry and farm-client reconnect across it not yet seen.
- 2026-12-19: Removed farm-side Gateway start/stop, IBC and Watchdog code from `IBConnectionManager` and `IbcConfig` from `SystemConfig`. Gateway is managed externally in Podman containers; the farm connects directly to localhost ports.
- 2026-12-19: Linux container decision: gnzsnz `ib-gateway` image under rootless Podman, one Quadlet unit per instance, health-check restart, password as Podman secret. Units pass the Quadlet generator; image starts and IBC reaches the login. No real IB login yet. See `docs/linux-containers.md`.
- 2026-12-19: Memory bank restructured into README, glossary, environment, framework, per-bot files, activeContext and this history; old `projectbrief`, `productContext`, `techContext`, `systemPatterns`, `progress` retired. Agent rules moved to a tool-neutral `AGENTS.md` pointing to `.clinerules`. Versioned schema descriptions added under `docs/schema/`. Backlog written to `docs/todo.md`.
- 2026-12-19: Created branch `refactor`. Deleted `docs/telegram_bot.md`, `docs/todo_virtual_positions.md` and the local `twsapi/` folder. Containerization dropped for now; backlog split into "weekly MFA" and "run on Linux".
- 2026-12-19: Removed `config/demo` and `config/test-live`. Config paths made platform agnostic (forward slashes, `_native_path`). `twsapi` dropped from `requirements.txt` (nothing imports `ibapi`); `ib_async` pinned `<3`. Two IBC ini tests skip when the external Windows file is absent.

## 2026-11

- 2026-11-18 (old notes): Gateway restart-window options added (`start_only_if_not_running`, `gateway_restart_time`, `gateway_restart_duration_minutes`), port probe before starting IBC, Watchdog event names fixed (`startedEvent`, `stoppedEvent`, ...). **Correction:** the restart window only logs; it never suppressed Watchdog restarts. To be replaced in the containerization task.
- 2026-11-04 (old notes): Telegram notifier split into framework services (`account_service`, `formatters`, `option_spreads`, `get_telegram_client`) and bots `telegram` and `dax_spread_observation`. Take-profit audit recognises TWS "Close" combos. DAX options qualified on `EUREX` to receive Greeks. Tests: 123.
- 2026-11-03 (old notes): Bot documentation written for `verify`, `strategy`, `telegram`, `optionomega` in `docs/`.
- 2026-11-03 (old notes): `verify` bot fixed for option chain hang (`underlyingConId`), index and stock underlyings, Friday expiry targeting, ATM quote.
- 2026-11-03 (old notes): `optionomega` Phase 1 foundations: strict config, pricing, `EntryScheduler`, `MarketDataService`, `LimitChaser`, `BrokerExitOrders`, `PositionMonitor`; schema v4 (no migration of v1 to v3), `db_transfer` format 2, `OrderService` gaps filled (cancel confirmation, protection-rejected hook, overfill to `NEEDS_RECONCILIATION`). The bot's trading loop itself is still a skeleton.
- 2026-11-02 (old notes): `OrderService` and schema v3 introduced framework-owned order persistence; export/import tool; `docs/optionomega_bot_plan.md` written and revised.
- 2026-11-02 (old notes): IBC startup investigation on Windows (Java 25 bundled vs Java 27 Semeru, exit code 1107 meaning). Cause not confirmed; recommendation was `ibc.javaPath: ""`.

## Earlier (old notes)

- Singleton `IBConnectionManager` shared by all bots, replacing per-bot connections.
- `RequestTracker` and `ErrorDispatcher` route IB errors to the originating bot.
- SQLite virtual positions (`PositionManager`) so overlapping spreads keep separate identities.
- `strategy` bot: delta strike search, SPX/SPXW handling, mid-price sampling and tick stepping, GTC bracket orders, shutdown that keeps brackets.
- Entry condition evaluators (SMA, intraday move, VIX); exit condition `position_delta` implemented but not evaluated by any bot.
- `show_db.py`, `db_tool.py`.
- Multiple instances: `config/live` (port 4001) and `config/live-read` (port 4002), each with its own IB user and IBC ini.
- Corrections to the old notes: the old "Next Steps" (state reconciliation, bracket execution fills, unit tests, alert webhooks) are partly done (fills and tests exist, Telegram alerts exist) or moved to the backlog (reconciliation).
