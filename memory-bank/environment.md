# Environment

## Instances

An instance is a directory under `config/`. Three exist. The former `demo` and `test-live` instances were removed (2026-12-19); `demo` came back on 2026-12-22 as the paper-trading instance (different purpose, new Gateway unit).

| Instance | Purpose | IB Gateway port | client_id | IB user | Database | Bots (YAML files) |
|---|---|---|---|---|---|---|
| `demo` | Paper trading (IB paper account) to test bots; fully commented samples | 4003 (host; paper Gateway API 4002 inside the container) | 1 | paper user, configured in `~/.config/ib-gateway/demo.env` | `data/demo_positions.db` | `strategy_demo`, `optionomega_demo` |
| `bot` | Trading | 4001 | 1 | configured in Gateway Podman unit/env | `data/bot_positions.db` | `strategy_fkk`, `strategy_jadelizzard`, `gateway_monitor`, `verify_futures`, `verify_options`, `verify_stocks` |
| `main` | Observation (`dax_spread_monitor`) and `dax_income`; separate IB user | 4002 | 1 | configured in Gateway Podman unit/env | `data/main_positions.db` | `dax_spread_monitor`, `dax_income`, `gateway_monitor`, `verify_futures`, `verify_options`, `verify_stocks` |

All connect to `127.0.0.1` today. Files ending in `.bak` are disabled bots (not `*.yaml`, so not discovered). `demo` has no weekly stop/start timers and is not in the default list of `deploy/start-gateways.sh`; setup is in [`docs/linux-containers.md`](../docs/linux-containers.md), "Demo instance (paper trading)". Its `.secret-config.yaml` is created from `config/demo/.secret-config.yaml.example` (the Telegram block is optional there).

Each instance directory holds:

| File | Tracked in git | Content |
|---|---|---|
| `config.yaml` | yes | `connection.host/port/client_id`, `database.path` |
| `.secret-config.yaml` | no (gitignored) | `connection.selected_account`, `telegram.connections.*` |
| `<bot id>.yaml` | yes | One bot, `type:` selects `bots/<type>/` |

Secret config sections:

- `connection`: `selected_account`
- `telegram`: `connections.<name>.token`, `connections.<name>.chat_id`

## Platform

| | Target Platform |
|---|---|
| Runs on | Linux: farm native under systemd, Gateway + IBC in rootless Podman containers (Quadlet) |
| IB Gateway | Container image `ghcr.io/gnzsnz/ib-gateway:10.50.1l` (both instances run with real logins; weekly stop Sunday 00:30 ET and start Sunday 12:00 Berlin by systemd timers, see [`docs/linux-containers.md`](../docs/linux-containers.md)) |
| IBC | IBC 3.24.2 inside the container image |
| Python | 3.12 target; test suite also passes on 3.14 |

Path rules: write paths in config with forward slashes. Do not add backslash paths.

The `twsapi/` (IB's API installer, ~112 MB) was deleted from the working tree and is gitignored. It was **not needed**: nothing imports `ibapi`, and `ib_async` implements the IB wire protocol itself (`ib_async/client.py` is its own replacement for `ibapi.client.EClient`). `ibapi` is not installed in the test environment and 121 of 123 tests passed before the last test changes.

## Dependencies

`requirements.txt`: `PyYAML>=6.0`, `ib_async>=3`, `pydantic` (v2), `croniter`, `pytz`, `tzdata`, `certifi`. Test runner: `pytest` (not listed in requirements, no plugins needed).

`ib_async` 3.x (tested with 3.1.0): import `LimitOrder`, `StopOrder`, `MarketOrder`, `OrderStatus` from the top-level `ib_async` (not `ib_async.order`). Unset `OrderStatus` numbers (`filled`, `remaining`, `avgFillPrice`, `lastFillPrice`) are `None`, not `0.0`; use `or 0` or `order_service.resolve_fill`. `CommissionReport.commission` is deprecated; use `commissionAndFees`.

## Commands

```bash
python -m venv venv && pip install -r requirements.txt pytest
deploy/update-requirements.sh                              # upgrade all packages, pip check, run tests (--no-tests to skip)

python trading_bot_farm.py --config config/bot            # run an instance
python -m pytest tests -q                                  # 335 passed; unittest also works
python show_db.py data/bot_positions.db                   # inspect a database (full dump)
python show_db.py data/bot_positions.db --summary         # open positions, legs, net leg quantities
python db_tool.py export data/bot_positions.db out.json.gz
python db_tool.py import data/bot_positions.db out.json.gz --dry-run
```

Working directory must be the repo root: logs go to `logs/<instance>/` and databases to `data/...`, both relative.

## Logs

`logs/<instance>/` gets `<name>.log` (INFO+), `<name>-error.log` (WARNING+) and `<name>-trace.log` (DEBUG) for `system` and for every bot id. Existing `*.log` files move to `backup-<timestamp>/` at startup. Console output uses the root logger at INFO.

## Secrets

- `.secret-config.yaml` is gitignored. Never print its values in logs, docs, tests or chat.
- `config/bot/ibc_config.ini` and `config/main/ibc_config.ini` were removed from the tree on 2026-12-21. Their `IbLoginId` and `IbPassword` stay in git history (first committed in `4226a1f`) but were only the default values of the IBC `config.ini` and never valid for any account, so no rotation is needed.
- Gateway credentials live in Podman secrets on Linux (`docs/linux-containers.md`). The farm itself no longer handles or passes Gateway credentials.
