# Memory bank

Project context for any AI coding agent (and for humans). Rules for using it are in [`/.clinerules`](../.clinerules); `/AGENTS.md` points there.

**Trading Bot Farm (async)**: a Python asyncio framework that runs several automated Interactive Brokers (IB) trading and monitoring bots in one process. One process per *instance* (a directory under `config/`). All bots of an instance share one IB connection and one SQLite database.

## Why it exists

- **One process, many strategies.** Several option strategies run side by side on one IB connection instead of one script each.
- **Broker netting.** IB nets positions per contract, which erases which strategy opened what. The farm keeps *virtual positions* in SQLite (legs, fills, protective orders), so overlapping spreads keep their own identity and exits.
- **Execution quality.** Multi-leg combos fill badly at market. The farm samples the combo mid price, places limit orders and steps them toward a fill within bounds.
- **Per-bot error routing.** A shared socket broadcasts IB errors to every listener; `RequestTracker` and `ErrorDispatcher` route them to the originating bot only.
- **Observability and safety.** Telegram alerts, three-tier logs, secrets kept out of git, shutdown that keeps protective GTC orders.

Design principles: fail fast (validate config at startup), explicit separation of system config, bot config and bot code, asyncio throughout.

## What to read

Read the first group at the start of every task. Read the second group only when the task touches that area.

| Always | Purpose |
|---|---|
| [activeContext.md](activeContext.md) | Current focus, open decisions, next steps, pointers |
| [glossary.md](glossary.md) | Terms used in code, config and docs |
| [environment.md](environment.md) | Instances, platform, dependencies, how to run and test, secrets |

| When relevant | Purpose |
|---|---|
| [framework.md](framework.md) | Framework components, services, persistence, known gaps |
| [bots/strategy.md](bots/strategy.md) | `strategy` bot |
| [bots/optionomega.md](bots/optionomega.md) | `optionomega` bot |
| [bots/verify.md](bots/verify.md) | `verify` bot |
| [bots/gateway_monitor.md](bots/gateway_monitor.md) | `gateway_monitor` bot |
| [bots/telegram.md](bots/telegram.md) | `telegram` bot (not configured in any instance) |
| [bots/dax_spread_observation.md](bots/dax_spread_observation.md) | `dax_spread_observation` bot |
| [bots/dax_income.md](bots/dax_income.md) | `dax_income` bot |
| [history.md](history.md) | Dated log of completed work. Not needed for normal tasks |

Related material outside the memory bank:

- [`docs/`](../docs): user-facing bot documentation and design notes. [`docs/todo.md`](../docs/todo.md) is the backlog.
- [`docs/schema/`](../docs/schema/README.md): versioned database schema descriptions.
- [`README.md`](../README.md): setup and configuration basics.

## Maintenance

- Each fact lives in one file. Link instead of copying.
- Describe the code as it is. When code and memory bank disagree, fix the memory bank (or the code, if it is the bug) in the same change.
- `activeContext.md` stays short. Move finished items to `history.md` as one line each.
