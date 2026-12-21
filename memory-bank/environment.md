# Environment

## Instances

An instance is a directory under `config/`. Only two exist. The former `demo` and `test-live` instances were removed (2026-12-19).

| Instance | Purpose | IB Gateway port | client_id | IB user | Database | Bots (YAML files) |
|---|---|---|---|---|---|---|
| `live` | Trading | 4001 | 1 | configured in Gateway Podman unit/env | `data/live_positions.db` | `strategy_fkk`, `strategy_jadelizzard`, `gateway_monitor`, `verify_futures`, `verify_options`, `verify_stocks` |
| `live-read` | Read-only observation, separate IB user | 4002 | 1 | configured in Gateway Podman unit/env | `data/live_read_positions.db` | `dax_spread_monitor`, `gateway_monitor`, `verify_futures`, `verify_options`, `verify_stocks` |

Both connect to `127.0.0.1` today. Files ending in `.bak` are disabled bots (not `*.yaml`, so not discovered).

Each instance directory holds:

| File | Tracked in git | Content |
|---|---|---|
| `config.yaml` | yes | `connection.host/port/client_id`, `database.path` |
| `.secret-config.yaml` | no (gitignored) | `connection.selected_account`, `flex.*`, `telegram.connections.*` |
| `ibc_config.ini` | **yes** | IBC settings file (for standalone/container Gateway); see "Secrets" below |
| `<bot id>.yaml` | yes | One bot, `type:` selects `bots/<type>/` |

Secret config sections:

- `connection`: `selected_account`
- `flex`: `flex_token`, `flex_query_id`
- `telegram`: `connections.<name>.token`, `connections.<name>.chat_id`

## Platform

| | Today | Planned |
|---|---|---|
| Runs on | Windows server (production), WSL2 Linux (development, no IB Gateway) | Linux: farm native under systemd, Gateway + IBC in rootless Podman containers (Quadlet) |
| IB Gateway | Windows install `C:/Jts`, version 1050, bundled JRE | Container image `ghcr.io/gnzsnz/ib-gateway:10.50.1l` (both instances run with real logins; weekly stop Sunday 00:30 ET and start Sunday 12:00 Berlin by systemd timers, see [`docs/linux-containers.md`](../docs/linux-containers.md)) |
| IBC | `C:/IBC` | IBC 3.24.2 inside that image (IBC archived 2026-09-01) |
| Python | 3.12 target; test suite also passes on 3.14 | |

Path rules: write paths in config with forward slashes. Python accepts them on Windows and Linux. Do not add new backslash paths.

The `twsapi/` (IB's API installer, ~112 MB) was deleted from the working tree and is gitignored. It was **not needed**: nothing imports `ibapi`, and `ib_async` implements the IB wire protocol itself (`ib_async/client.py` is its own replacement for `ibapi.client.EClient`). `ibapi` is not installed in the test environment and 121 of 123 tests passed before the last test changes.

## Dependencies

`requirements.txt`: `PyYAML>=6.0`, `ib_async>=2.1.0,<3`, `pydantic` (v2), `croniter`, `pytz`, `tzdata`, `certifi`. Test runner: `pytest` (not listed in requirements, no plugins needed).

`ib_async` is pinned below 3 because 3.x no longer provides `LimitOrder`/`StopOrder` in `ib_async.order`. Migration is a backlog item.

## Commands

```bash
python -m venv venv && pip install -r requirements.txt pytest

python trading_bot_farm.py --config config/live            # run an instance
python -m pytest tests -q                                  # 210 passed; unittest also works
python show_db.py data/live_positions.db                   # inspect a database
python db_tool.py export data/live_positions.db out.json.gz
python db_tool.py import data/live_positions.db out.json.gz --dry-run
```

Working directory must be the repo root: logs go to `logs/<instance>/` and databases to `data/...`, both relative.

## Logs

`logs/<instance>/` gets `<name>.log` (INFO+), `<name>-error.log` (WARNING+) and `<name>-trace.log` (DEBUG) for `system` and for every bot id. Existing `*.log` files move to `backup-<timestamp>/` at startup. Console output uses the root logger at INFO.

## Secrets

- `.secret-config.yaml` is gitignored. Never print its values in logs, docs, tests or chat.
- **Open issue:** `config/live/ibc_config.ini` and `config/live-read/ibc_config.ini` are tracked and contain a non-empty `IbLoginId` and `IbPassword` (first committed in `4226a1f`). Treat them as exposed: confirm whether the values are real, rotate if so, and stop tracking credentials. Tracked in [`docs/todo.md`](../docs/todo.md).
- Gateway credentials live in Podman secrets on Linux (`docs/linux-containers.md`). The farm itself no longer handles or passes Gateway credentials.
