# Bot: `telegram`

**Not configured in any instance since 2026-12-20** (`telegram_notifier.yaml` removed from `config/live` and `config/live-read`; the code is kept and works if a YAML with `type: telegram` is added again). The [`gateway_monitor`](gateway_monitor.md) bot now sends the connection drop/connect messages; order, fill and daily-summary messages are not sent by anything else.

Observer: sends Telegram messages for connection changes, order lifecycle, fills with commissions, and an optional daily account summary. Places no orders.

- Code: `bots/telegram/bot.py`, `config.py` (`TelegramBotConfig`, `OrderNotificationsConfig`, `DailySummaryConfig`, `ObservationsConfig`), `formatters.py`. Shared pieces: `framework/telegram_client.py` (`get_telegram_client`), `account_service.py`, `formatters.py`, `option_spreads.py`.
- Docs: [`docs/telegram.md`](../../docs/telegram.md) (current, with alert samples).
- Tests: `tests/test_telegram_bot.py` (13).
- Credentials: `telegram.connections.<name>.{token, chat_id}` in `.secret-config.yaml`; the bot YAML names one in `connection` (default `default`).

## Behaviour

`start()` connects, calls `reqAutoOpenOrders(True)` and `reqAllOpenOrders()` (so it sees orders from other clients), subscribes to `openOrderEvent`, `orderStatusEvent`, `execDetailsEvent`, `connectedEvent`, `disconnectedEvent`, sends a readiness message (balances, positions, open orders) unless `silent_startup`, starts the daily summary loop if enabled, then idles. Filters: `filter_accounts` (defaults to `connection.selected_account`), `include_order_refs`, `exclude_order_refs`. Sending is non-blocking (`TelegramClient`).

## Notes

- This is the only bot that reacts to `disconnectedEvent`; it is the user's only signal that the connection dropped.
- `observations` (scheduled portfolio rules) are defined in config; the `dax_spread_observation` bot is the concrete implementation for DAX spreads.
