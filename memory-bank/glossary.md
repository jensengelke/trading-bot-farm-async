# Glossary

| Term | Meaning |
|---|---|
| **Farm** | The running application: `trading_bot_farm.py --config config/<instance>`. |
| **Instance** | One directory under `config/` (for example `live`, `live-read`). Its name is the instance name. It selects the IB connection, the database file (`database.path`) and the log directory (`logs/<instance>/`). |
| **Bot** | A class named `Bot` in `bots/<type>/bot.py`, extending `BotBase`. |
| **Bot type** | The `type:` value in a bot YAML. It must equal the directory name under `bots/`. |
| **Bot id** | The bot YAML file name without `.yaml`. Used in logs, `orderRef` and the database. |
| **System config** | `config.yaml` (public) deep-merged with `.secret-config.yaml` (secret wins). Validated by `ConfigModel`. |
| **Bot config** | `config/<instance>/<bot id>.yaml`. Every `*.yaml` except `config.yaml` and `.secret-config.yaml` is a bot. Rename a file to something else (for example `.bak`) to disable a bot. |
| **live / live-read** | The two instances in use. `live` trades (port 4001); `live-read` only observes (port 4002, separate IB user). |
| **IB Gateway / TWS** | Interactive Brokers' headless / full desktop API server. The farm connects to it by socket. |
| **IBC** | "IB Controller": automates Gateway login and dialogs. Its repository was archived in September 2026. |
| **Watchdog** | `ib_async.Watchdog`: starts Gateway through IBC, and on any disconnect kills and restarts it. Its restart of IBC causes the daily 2FA; to be removed (see backlog). |
| **2FA / MFA** | IB's second factor at login (phone approval). IB forces a full re-authentication weekly (Sunday around 01:00 ET); a nightly auto-restart should not require it. |
| **Maintenance window** | `ibc.maintain_connection_from/until` on `trading_days`: when the farm keeps the connection up. |
| **Restart window** | `ibc.gateway_restart_time` plus `gateway_restart_duration_minutes`: when Gateway is expected to restart by itself. |
| **client_id** | IB API client id. One shared connection per instance, so one client id. |
| **Shared connection** | The single `IB` object from `IBConnectionManager`, used by all bots of an instance. |
| **reqId** | IB request id. `RequestTracker` maps it to a bot so errors go to the right log. |
| **Virtual position** | A strategy-level position stored in SQLite (`virtual_positions` plus `position_legs`). It keeps identity when IB nets overlapping contracts together. |
| **orderRef** | `<bot_id>:<position_id>:<role>`. Set by `OrderService`, never by bots. |
| **Role** | `open`, `takeprofit`, `stoploss`, `close`. `takeprofit` and `stoploss` are *protective* and survive a bot shutdown. |
| **Combo / BAG** | IB multi-leg order contract (`secType=BAG`) with `ComboLeg` entries. |
| **Leg** | One option contract of a spread: right, strike, expiry, ratio, action. |
| **Signed price** | Combo price with IB's sign: credit negative, debit positive, as IB reports it. |
| **Premium** | Net price of a combo. `min_premium` / `max_premium` bound it in the strategy bot. |
| **DTE** | Days to expiration. |
| **Mid / natural** | Mid = average of bid and ask. Natural = the side you cross to fill (ask when buying, bid when selling). |
| **Chase / chaser** | Stepping a limit price toward a fill in small increments. `LimitChaser` is the bounded framework version. |
| **Bracket / protective orders** | GTC take-profit and stop-loss orders placed after entry. |
| **OCA** | One-Cancels-All group: when one member fills the others are cancelled by the broker. |
| **Entry latch** | A row in `entry_latches` that allows at most one floating entry per bot and New York trading day. |
| **Soft exit** | A planned close (deadline, delta, time) done with the limit chaser, never a market order. |
| **Hard stop** | The broker stop-loss order. |
| **SPX / SPXW** | SPX index monthly options / weekly options trading class. Must be disambiguated when qualifying contracts. |
| **Flex** | IB Flex Web Service (reports). Credentials are required by `ConfigModel` but not used by bots today. |
| **Telegram connection** | A named `{token, chat_id}` pair in `telegram.connections` of the secret config. Bots refer to it by name (`default`). |
| **Schema version** | `PRAGMA user_version` of the SQLite database. See [`docs/schema/`](../docs/schema/README.md). |
| **Export/import** | `db_tool.py`: JSON(.gz) dump and merge of a database between machines. |
