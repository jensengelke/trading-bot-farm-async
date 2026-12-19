# History

Completed work, newest first. One or two lines each. Details live in git history, [`docs/`](../docs) and the memory-bank files linked from [README.md](README.md). Entries derived from the earlier memory bank are marked (old notes).

## 2026-12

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
