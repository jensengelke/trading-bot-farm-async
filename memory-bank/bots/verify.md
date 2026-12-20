# Bot: `verify`

Connectivity and market data check. Runs once and ends; not a trading bot. Used as `verify_stocks`, `verify_options`, `verify_futures` in both instances (all three are active YAML files, so they run at every farm start).

- Code: `bots/verify/bot.py`, `bots/verify/config.py` (`VerifyBotConfig`, `SymbolConfig`).
- Docs: [`docs/verify.md`](../../docs/verify.md).
- Tests: `tests/test_verify_bot.py` (9).

## Behaviour

`start()` connects, then for each configured symbol qualifies the contract (with timeouts), requests historical bars and prints/logs the last 15, and for options also resolves the underlying (index or stock auto-detected), picks this Friday's expiry (`_find_target_friday_expiration`, with holiday fallback), picks the ATM strike from the live underlying price (fallback: middle strike) and logs bid/ask of the ATM call. Then it returns ("completed successfully"). `stop()` does nothing besides logging.

## Notes

- Option chain lookup uses the qualified `underlyingConId` (not 0) and `futFopExchange=""`; `0` caused IB warning 321 and a hang.
- `BotManager` runs `start()` once as a task; nothing restarts a bot whose `start()` returned.
- **One-shot by design (decided 2026-12-20).** It checks that the connection and market data subscriptions work after a framework start; it does not need to survive a Gateway restart and has no reconnect handling. A connection loss during its run fails the request (`reqHistoricalDataAsync` raises, the error is logged and `start()` ends with it); run it again by restarting the farm. At farm start it waits for Gateway like every bot (`IBConnectionManager.connect()` retries the first connect), so its checks run once Gateway is logged in.
