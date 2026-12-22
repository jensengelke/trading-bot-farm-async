# DAX Income Bot (`dax_income`)

Put credit spread income strategy on the DAX. The strategy is specified in [`DAX_Income_strategy.md`](DAX_Income_strategy.md) (the last section wins). The bot proposes trades by Telegram and places an order only after you press a button.

## What it does

| When | Action |
|---|---|
| From `proposal_time` (10:00 Berlin), once per day | Checks the entry conditions. If they hold, it sends one message with up to 5 ranked put credit spreads and the buttons **Accept 1..N**, **Refresh**, **Reject**. |
| **Accept N** | Recomputes the mid price. If the credit is still at least `min_credit`, it places `BUY` combo, limit at -credit, `DAY`, no chasing. The order is persisted as a virtual position through `OrderService`. |
| After the fill | Places the take profit: `SELL` combo, limit -1.00, `GTC`. A Telegram message reports the fill and the take profit. A DAY order that lapses unfilled is reported as "Not filled". |
| Open tranche, no hedge | Proposes the put butterfly hedge with the same buttons (**Accept hedge**, **Refresh**, **Reject**), once per day. |
| `vix_alarm_time` (22:30 Berlin) | If VIX9D closed above VIX today and the bot has open positions: message "Alarm, close all your open positions at tomorrow's open." Nothing is closed automatically. |

Not automated (open, see [`todo.md`](todo.md)): closing a tranche or the hedge after the VIX alarm, dissolving the hedge, rolling the hedge at 7 DTE.

## Entry conditions (all must hold)

- VDAX (`V1X`, live or delayed, else the last close) below `vdax_max` (30).
- RSI(14) of the DAX daily closes between `rsi_min` and `rsi_max` (30 and 70). EMA50 above EMA200. Closed days only.
- VIX9D close below VIX close (last closed day).
- Fewer than `max_tranches` (4) tranches open and none opened today.
- Net liquidation in the contract currency (EUR) gives at least one contract (`nav_per_contract` 25 000 per contract, rounded down).

If the conditions fail the bot logs why and sends nothing. They are evaluated once per day.

## Candidates

Fridays at least `min_dte` (7) days away, up to `max_weeks` (4) weeks after the current week, that exist in the `ODAX` chain. The short put needs |delta| between `delta_min` and `delta_max` (0.095 and 0.11); the long put is `wing_width` (250) points lower. Mid credit must be at least `min_credit` (11.60).

Score = term points + strike points - 1 for each open tranche on the same expiry (so new tranches spread over the expiries). Term points go over the expiries that have at least one spread in the delta band: the shortest expiry gets the highest number, the longest 1. Strike points: 3 if the short strike divides by 250, 1 if only by 50, else 0. Ties go to the shorter expiry, the smaller bid/ask width, then the larger open interest. Spreads with a delta in the band but a credit below the minimum still count for the term points and are then dropped.

The hedge is a put butterfly on the Friday nearest to `hedge_target_dte` (30): buy 1 at the next 50-point strike below the index, sell 2 at 5 % below, buy 1 at 8 % below (each rounded down to a multiple of 50). A message warns when the tranches hold more than `hedge_warn_contracts` (6) contracts.

## Trade string in the messages

Every candidate and the hedge carry a line in the compact leg syntax, as tap-to-copy code, with the leg mids as prices:

```
DAX:-270122P24400x3@72.1,270122P24150x3@59
```

`-` marks a sell, the date is YYMMDD, `P` a put, then strike, `x` quantity and `@` price per option. The line is left out while a leg has no price. It is updated on Refresh. The hedge string has quantities 1, 2, 1.

## Buttons and safety

- Only taps from the configured `chat_id` (user and chat) are accepted; others are logged and ignored.
- **Accept** is valid `accept_valid_seconds` (300) after the last refresh, otherwise "Expired, press Refresh". Refresh and Reject have no time limit.
- A proposal is single use. After Accept or Reject the buttons disappear.
- Proposals live in memory. After a restart old buttons answer "Outdated proposal" and the bot may send the daily message again.
- Stopping the bot cancels a working entry order (`cancel_unprotected_orders`); a placed take profit stays.

## Configuration

`config/main/dax_income.yaml` (no secrets). Every key and default is in `bots/dax_income/config.py`. The Telegram credentials are a separate connection in `config/main/.secret-config.yaml`:

```yaml
telegram:
  connections:
    dax_strategy:
      token: "..."
      chat_id: "..."
```

The bot reads `getUpdates` with that token, so no other process may use it ([`telegram.md`](telegram.md)). `market_data_type: 3` gives live ODAX quotes where subscribed and delayed index ticks elsewhere.

## Live checks

Seen live on `main` (2026-12-22): the proposal message, Accept placing the combo order (`combo_exchange` `SMART`, leg exchange `EUREX`, limit rounded to `price_tick` 0.1, accepted by IB), sizing from `NetLiquidation` in EUR, the delta-band search (about 50 s, a few dozen market data lines per pass, 3 passes per expiry) and a manual cancel in TWS (reported as "Not filled").

Only checked with simulated IB data (`tests/test_dax_income.py`), so watch them on the first real occurrence: the fill with the GTC take profit placed after it, the hedge proposal and order, the VIX alarm at `vix_alarm_time`, and a restart with an open tranche.

Each proposal logs many IB error 200 lines ("No security definition") because the chain lists strikes that do not exist for every expiry. The bot skips them; it is noise only.

## Tests

`python -m pytest tests/test_dax_income.py -q`: scoring and rules, button handling (foreign sender, expiry, below-minimum credit, double accept), order and take profit placement, VIX alarm, delta-band search, entry conditions, polling.
