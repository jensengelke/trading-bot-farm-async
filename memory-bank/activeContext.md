# Active context

Short on purpose. Finished work goes to [history.md](history.md) as one line. Start with [README.md](README.md) for the reading order.

## Current focus (2026-12-19)

1. **Repo tidy-up (done, branch `refactor`):** memory bank restructured, agent instructions made tool-neutral, demo and test-live instances removed, schema documented, `twsapi` folder and obsolete docs removed, `ib_async` pinned below 3 (migrated to 3.x on 2026-12-21). See [history.md](history.md).
2. **Gateway decoupling (done, 2026-12-19):** Gateway start/stop, IBC and Watchdog code removed from the farm; matching `IbcConfig` removed from `SystemConfig`. Gateway runs in Podman containers; the farm only connects.
3. **Reconnect loop (done, 2026-12-19; smoke-tested on real `main` and seen across a real IBC auto-restart on `bot`, 2026-12-20):** `IBConnectionManager` reconnects the shared `IB` after `disconnectedEvent`; `OrderService`, `MarketDataService`, `telegram` and `dax_spread_observation` restore state on `connectedEvent`. Half-dead Gateway: probe script (`deploy/probe-gateway.py`, manual tool) and the `gateway_monitor` bot (connection messages, Telegram warning, container restart after `grace_seconds`, default 5 min; enabled in both instances, replaces the `telegram` bot there) written, unit-tested and verified on `main` with a forced half-dead state (`podman pause`, 2026-12-20, repeated 2026-12-21 incl. the standalone probe): warning, restart after the window, 2FA, reconnect. **First connect and strategy/verify (done 2026-12-20):** `connect()` waits for Gateway at farm start (initial start only; later drops use the reconnect loop); the `strategy` bot survives a Gateway restart (re-finds its order, brackets only on a live connection); `verify` stays one-shot by decision. **Weekly stop/start (written and rehearsed 2026-12-21, timers installed but not enabled):** Gateways stop Sunday 00:30 ET and start Sunday 12:00 Berlin with a Telegram 2FA notice; the farm keeps running and reconnects ([`docs/linux-containers.md`](../docs/linux-containers.md), "Weekly stop and start"). **Cold start with the farm waiting for 2FA tested 2026-12-21 on `main`** (farm connected 21 s after login, all bots up). **Next: enable the timers and watch the first real Sunday (2026-12-27), connection state/alerts and a real restart with an order working.** Chase across a connection outage with a working option combo order **tested on `bot` 2026-12-21** (XSP put spread, accepted after the Client Portal verification of error 201; order found again, chase continued; [`bots/strategy.md`](bots/strategy.md)); **a fill during an outage tested 2026-12-21** (found and fixed: IB replays it with `avgFillPrice = 0`, now read from `trade.fills`; brackets placed and cancelled, position closed again; [`bots/strategy.md`](bots/strategy.md)). See [`docs/todo.md`](../docs/todo.md) item 1.
4. **Then: run on Linux.** Decided 2026-12-19: Gateway + IBC in a rootless Podman container per instance (Quadlet units in [`deploy/quadlet/`](../deploy/quadlet), pinned `ghcr.io/gnzsnz/ib-gateway:10.50.1l`), farm native under systemd. Both containers run with real logins (2026-12-20). Step-by-step setup, `deploy/start-gateways.sh` (sequential start, one phone) and `deploy/check-gateways.py` are in the doc. The daily restart without 2FA is proven; the first real weekly cycle (2026-12-27) is open. See [`docs/linux-containers.md`](../docs/linux-containers.md), [`docs/todo.md`](../docs/todo.md) item 2.

## Where things are

| Need | Go to |
|---|---|
| Terms | [glossary.md](glossary.md) |
| Instances, config files, platform, commands, secrets | [environment.md](environment.md) |
| Framework components, order and position flow, connection behaviour, known gaps | [framework.md](framework.md) |
| One bot | [bots/strategy.md](bots/strategy.md), [bots/optionomega.md](bots/optionomega.md), [bots/verify.md](bots/verify.md), [bots/telegram.md](bots/telegram.md), [bots/dax_spread_observation.md](bots/dax_spread_observation.md), [bots/dax_income.md](bots/dax_income.md) |
| Database layout and how to change it | [`docs/schema/`](../docs/schema/README.md) |
| Backlog | [`docs/todo.md`](../docs/todo.md) |
| Past work | [history.md](history.md) |

## Open decisions

- IBC was archived 2026-09-01. The pinned image bundles IBC 3.24.2; gnzsnz's image moves to `ibcontroller` not before 2027-01-10. Decide then whether to stay on the pinned tag, build an own image, or follow.
- **`dax_income` bot (written, unit-tested and run live once on `main`, 2026-12-22):** [`bots/dax_income.md`](bots/dax_income.md), user doc [`docs/dax_income.md`](../docs/dax_income.md), config `config/main/dax_income.yaml` (enabled in `main`; needs `telegram.connections.dax_strategy` in `config/main/.secret-config.yaml`). Telegram confirmation, the bot places the orders, take profit after the fill, hedge butterfly with its own confirmation. **Closing orders stay open by decision (2026-12-22):** a VIX alarm only sends the message "close all your open positions at tomorrow's open"; VIX alarm exit, hedge dissolve and roll are not automated. **First live run 2026-12-22:** proposal, Accept (order accepted by IB with `SMART` and a 0.1 tick) and a manual cancel worked; a fill with the take profit, the hedge, the VIX alarm and a restart with an open tranche are not seen live yet. **Next step:** watch a fill and the take profit, then the closing order types. The exit-rule model in [`docs/todo.md`](../docs/todo.md) is not used by the bot and stays open. After a laptop sleep a Gateway can be half-dead: `deploy/force-gateway-restart.sh <instance>`.

## Things to remember

- `ibc_config.ini` files were removed from `config/bot` and `config/main` (2026-12-21). The values in git history (`4226a1f`) were only IBC's defaults and never valid for an account, so nothing needs rotating; still do not print real credentials.
- Tests: `python -m pytest tests -q` gives 377 passed on `ib_async` 3.1.0. `python -m unittest discover -s tests` works too; the async tests are `IsolatedAsyncioTestCase`, so no pytest plugin is needed.
- Paths in config use forward slashes.
- Exit conditions are evaluated by the `strategy` bot (2026-12-22, unit-tested only; no live run yet, no strategy config uses `exit_conditions` today). The `optionomega` bot is written and unit-tested but never run against a Gateway; paper validation is the next step ([`bots/optionomega.md`](bots/optionomega.md)).
