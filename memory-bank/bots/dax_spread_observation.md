# Bot: `dax_spread_observation`

Read-only risk monitor for manually opened DAX credit spreads (bear call, bull put), with Telegram alerts. Runs in `live-read` as `dax_spread_monitor`. Places no orders.

- Code: `bots/dax_spread_observation/bot.py`, `config.py` (`DaxSpreadObservationConfig`), `formatters.py`. Uses `framework/option_spreads.py` (`identify_spread_positions`, `audit_take_profit_orders`, `is_dax_trade`), `account_service.py`, `telegram_client.py`.
- Docs: [`docs/dax_spread_observation.md`](../../docs/dax_spread_observation.md) (parameters, alert samples, pairing rules).
- Tests: `tests/test_dax_spread_observation.py` (10).
- Defaults: symbol `DAX`, exchange `EUREX`, currency `EUR`, `max_short_delta` 0.38, `strike_tested_buffer_points` 50, interval 60 s, timezone `Europe/Berlin`, `alert_cooldown_minutes` 60, `market_data_type` 3 (delayed).

## Behaviour

Every `monitoring_interval_seconds`: read `ib.portfolio()`, pair legs into spreads, subscribe option market data (exchange qualified as `EUREX` so Greeks arrive), and alert on short-leg delta above the threshold, short strike tested or breached, long strike tested or breached. GTC take-profit orders from `ib.openTrades()` are audited, including TWS "Close" combos (BAG, outer action SELL, negative limit). Daily summaries at `daily_summary_schedule` list spreads, unrealized P&L, delta, buffers and open DAX orders. Alerts repeat only after the cooldown.
