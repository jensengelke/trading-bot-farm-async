# Active context

Short on purpose. Finished work goes to [history.md](history.md) as one line. Start with [README.md](README.md) for the reading order.

## Current focus (2026-12-19)

1. **Repo tidy-up (done, branch `refactor`):** memory bank restructured, agent instructions made tool-neutral, demo and test-live instances removed, schema documented, `twsapi` folder and obsolete docs removed, `ib_async` pinned below 3. See [history.md](history.md).
2. **Next: weekly MFA.** Daily 2FA is caused by the farm's `Watchdog` killing IBC's start script at Gateway's auto-restart, which turns it into a cold start. Fix: IBC runs on its own, the farm only connects and reconnects. Analysis and tasks: [`docs/todo.md`](../docs/todo.md) item 1. The Gateway restart handling, connection monitoring and reconnect logic are part of it; do not fix them separately.
3. **Then: run on Linux** (native, systemd). Containers are parked. [`docs/todo.md`](../docs/todo.md) item 2.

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

- IBC was archived 2026-09-01: keep a copy of the last release, or pick a successor, for the Linux setup.
- How the farm learns that Gateway needs 2FA (alerting path) once IBC runs on its own.

## Things to remember

- `config/live/ibc_config.ini` and `config/live-read/ibc_config.ini` are tracked and contain credentials fields with values. Do not print them; resolve per backlog item 3.
- Tests: `python -m pytest tests -q` gives 123 passed, 2 skipped on `ib_async` 2.1.0. `python -m unittest discover -s tests` works too; the async tests are `IsolatedAsyncioTestCase`, so no pytest plugin is needed.
- Paths in config use forward slashes (works on Windows and Linux).
- Exit conditions are prepared in the framework but not evaluated by any bot yet; the `optionomega` bot is a skeleton.
