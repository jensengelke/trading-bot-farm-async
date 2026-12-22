# Bot: `dax_income`

DAX put credit spread income strategy with Telegram confirmation. Runs in `main` as `dax_income` (`config/main/dax_income.yaml`). Places orders only after a button tap. Spec: [`docs/DAX_Income_strategy.md`](../../docs/DAX_Income_strategy.md), user doc: [`docs/dax_income.md`](../../docs/dax_income.md).

- Code: `bots/dax_income/bot.py`, `config.py` (`DaxIncomeConfig`), `logic.py` (pure rules: scoring, Fridays, hedge strikes, sizing), `formatters.py`. Uses `OrderService`, `MarketDataService`, `framework/daily_closes.py`, `framework/indicators.py`, `account_service.py`, `TelegramClient`.
- Tests: `tests/test_dax_income.py` (47).
- Telegram: its own connection (`dax_strategy`, own token). The bot polls `getUpdates` (callback queries only), so no other reader may use that token.

## Behaviour

- Loop every `loop_interval_seconds` (30): report filled or lapsed entry orders, place missing take profits, VIX alarm check, then (Mon-Fri, `proposal_time` to `proposal_cutoff`) tranche proposal and hedge proposal, each at most once per day.
- Tranche = virtual position of this bot with 2 legs, hedge = 3 legs ([`is_hedge_legs`](../../bots/dax_income/logic.py)). Only the bot's own positions count; manual trades are ignored.
- Accept: `create_position` + `place_order(ROLE_OPEN)`: `BUY` BAG, `LMT` at -credit (tranche) or +debit (hedge), `DAY`. The take profit (`ROLE_TAKE_PROFIT`, `SELL` BAG, `LMT` -1.00, `GTC`) is placed by the loop for every `OPEN` tranche without one, so it also happens after a restart.
- Score = term + strike points, minus 1 for each open tranche on the same expiry (`score_candidates(open_expiries=...)`).
- Candidate search per expiry: 3 passes (coarse 100-point strikes for delta, fine strikes between the neighbours of the band, then price short and long leg). Market data is subscribed in small batches and cancelled again.
- VIX alarm: at `vix_alarm_time`, asks the daily bars as of tomorrow so today's closed bar is included; no alarm when a series has no bar for today (holiday) or the bot has no open positions. Message only.
- Messages carry a copyable leg string per candidate and for the hedge (`trade_string` in `logic.py`, e.g. `DAX:-270122P24400x3@72.1,270122P24150x3@59`), built from the leg mids.
- State in memory: proposals (by Telegram message id), handled days, pending entry orders. A restart can resend the daily message.

## Not implemented

Closing orders (VIX alarm exit, hedge dissolve, roll at 7 DTE), spreading new tranches over expiries, the hedge variants (one butterfly is offered). Backlog: [`docs/todo.md`](../../docs/todo.md).
