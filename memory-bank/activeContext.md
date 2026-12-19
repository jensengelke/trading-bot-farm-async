# Active context

Short on purpose. Finished work goes to [history.md](history.md) as one line. Start with [README.md](README.md) for the reading order.

## Current focus (2026-12-19)

1. **Repo tidy-up (done, branch `refactor`):** memory bank restructured, agent instructions made tool-neutral, demo and test-live instances removed, schema documented, `twsapi` folder and obsolete docs removed, `ib_async` pinned below 3. See [history.md](history.md).
2. **Next: weekly MFA.** Daily 2FA is caused by the farm's `Watchdog` killing IBC's start script at Gateway's auto-restart, which turns it into a cold start. Fix: IBC runs on its own, the farm only connects and reconnects. Analysis and tasks: [`docs/todo.md`](../docs/todo.md) item 1. The Gateway restart handling, connection monitoring and reconnect logic are part of it; do not fix them separately.
3. **Then: run on Linux.** Decided 2026-12-19: Gateway + IBC in a rootless Podman container per instance (Quadlet units in [`deploy/quadlet/`](../deploy/quadlet), pinned `ghcr.io/gnzsnz/ib-gateway:10.50.1l`), farm native under systemd. Verified up to the 2FA dialog (IBC logs in; no phone prompt arrived on the first try, cause open). Step-by-step setup, `deploy/start-gateways.sh` (sequential start, one phone) and `deploy/check-gateways.py` are in the doc. First completed login and weekly-MFA proof are open. See [`docs/linux-containers.md`](../docs/linux-containers.md), [`docs/todo.md`](../docs/todo.md) item 2.

## Where things are

| Need | Go to |
|---|---|
| Terms | [glossary.md](glossary.md) |
| Instances, config files, platform, commands, secrets | [environment.md](environment.md) |
| Framework components, order and position flow, connection behaviour, known gaps | [framework.md](framework.md) |
| One bot | [bots/strategy.md](bots/strategy.md), [bots/optionomega.md](bots/optionomega.md), [bots/verify.md](bots/verify.md), [bots/telegram.md](bots/telegram.md), [bots/dax_spread_observation.md](bots/dax_spread_observation.md) |
| Database layout and how to change it | [`docs/schema/`](../docs/schema/README.md) |
| Backlog | [`docs/todo.md`](../docs/todo.md) |
| Past work | [history.md](history.md) |

## Open decisions

- IBC was archived 2026-09-01. The pinned image bundles IBC 3.24.2; gnzsnz's image moves to `ibcontroller` not before 2027-01-10. Decide then whether to stay on the pinned tag, build an own image, or follow.
- How the farm learns that Gateway needs 2FA (alerting path) once IBC runs on its own.

## Things to remember

- `config/live/ibc_config.ini` and `config/live-read/ibc_config.ini` are tracked and contain credentials fields with values. Do not print them; resolve per backlog item 3.
- Tests: `python -m pytest tests -q` gives 123 passed, 2 skipped on `ib_async` 2.1.0. `python -m unittest discover -s tests` works too; the async tests are `IsolatedAsyncioTestCase`, so no pytest plugin is needed.
- Paths in config use forward slashes (works on Windows and Linux).
- Exit conditions are prepared in the framework but not evaluated by any bot yet; the `optionomega` bot is a skeleton.
