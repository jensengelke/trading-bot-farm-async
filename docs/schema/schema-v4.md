# Database schema v4

- `PRAGMA user_version = 4`, `PRAGMA foreign_keys = ON`.
- Source of truth: `framework/db_schema.py` (DDL strings `_*_DDL`). This file describes it; if they disagree, the code wins and this file has an error.
- Timestamps are naive UTC ISO-8601 strings (`utc_now()`), unless a column says otherwise.
- Export/import: `framework/db_transfer.py`, export format version 2, tables in the order below (parents before children). Tool: `db_tool.py`.
- Databases with `user_version` 1 to 3, or any non-empty database without version 4, are rejected with `sqlite3.DatabaseError`. A newer version than 4 is also rejected.

## Relationships

```mermaid
erDiagram
    bots ||--o{ virtual_positions : "bot_id, bot_version_id"
    virtual_positions ||--|{ position_legs : position_id
    virtual_positions ||--o{ orders : position_id
    orders ||--o{ fills : order_ref
    orders ||--o{ order_events : order_ref
    virtual_positions ||--o{ fills : position_id
    virtual_positions ||--o{ order_events : position_id
```

`entry_latches` is standalone (its `position_id` is informational, not a foreign key).

## Tables

### bots
Configuration versions. A new row appears whenever a bot starts with a YAML content it has not used before.

| Column | Type | Notes |
|---|---|---|
| bot_id | TEXT | PK part. YAML file name without extension |
| version_id | TEXT | PK part. First 16 hex digits of SHA-256 of the canonical config JSON (sorted keys, no whitespace) |
| valid_from | TEXT | Earliest start time seen for this version |
| config | TEXT | Canonical config JSON |

### entry_latches
At most one floating entry per bot and trading day, and one entry per bot, day and listed time for fixed entry times.

| Column | Type | Notes |
|---|---|---|
| bot_id, trading_date | TEXT | PK. `trading_date` is the America/New_York date (`EntryScheduler.get_ny_date_str`) for a floating entry, or `date HH:MM` (for example `2026-12-22 13:40`) for a fixed entry time; the column holds the key, no schema change |
| triggered_at | TEXT | |
| trigger_reason | TEXT | |
| position_id | TEXT | Position created for this latch, if any |

### virtual_positions
| Column | Type | Notes |
|---|---|---|
| position_id | TEXT PK | UUID |
| bot_id | TEXT | |
| bot_version_id | TEXT | FK `(bot_id, bot_version_id)` to `bots` |
| status | TEXT | CHECK, see lifecycle below |
| underlying_symbol | TEXT | |
| quantity | INTEGER | |
| multiplier | REAL | default 100 |
| opening_order_ref | TEXT | `<bot_id>:<position_id>:open` |
| signed_entry_price | REAL | Average fill price of the opening order: `avgFillPrice` of the combo, or the BAG execution price from `fills` when IB reports the order without it (fill during an outage, `resolve_fill`) |
| underlying_entry_price | REAL | |
| opening_fill_time | TEXT | |
| close_before_first_expiry | INTEGER | 0/1; set by optionomega |
| first_expiry_cutoff | TEXT | Deadline for the soft close |
| soft_exit_state | TEXT | Reason string while a soft exit is in progress |
| closing_fill_price | REAL | |
| closing_fill_time | TEXT | |
| created_at, updated_at | TEXT | |

Indexes: `idx_bot_status (bot_id, status)`, `idx_status (status)`.

Status values and transitions (as implemented in `order_service.py` and `position_monitor.py`):

| Status | Meaning | Set by |
|---|---|---|
| ENTRY_PENDING | Row written before the opening order is sent (reservation) | `OrderService.create_position` |
| OPEN | Opening order filled | `OrderService` on fill |
| EXIT_CANCEL_PENDING | Soft exit started; competing broker exits being cancelled | `PositionMonitor` |
| EXIT_WORKING | Soft exit order is being chased | `PositionMonitor` |
| PARTIALLY_EXPIRED | Some legs expired or were assigned | reserved; not yet set by code |
| NEEDS_RECONCILIATION | Overfill or ambiguous state, human or reconciliation job must resolve | `OrderService` (second closing fill on a CLOSED position) |
| CLOSED | Closing fill complete | `OrderService` |
| CANCELLED | Opening order ended without a fill | `OrderService` |

Exposed statuses (count against exposure limits): all except CLOSED and CANCELLED (`EXPOSED_POSITION_STATUSES`).

### position_legs
| Column | Type | Notes |
|---|---|---|
| position_id, leg_id | TEXT | PK. FK `position_id` |
| con_id | INTEGER | IB contract id |
| ratio | INTEGER | |
| action | TEXT | BUY / SELL |
| right | TEXT | C / P |
| strike | REAL | |
| expiry | TEXT | |
| last_trade_cutoff | TEXT | Last time the leg can be traded |
| filled_quantity, remaining_quantity | INTEGER | |
| status | TEXT | CHECK: OPEN, EXPIRED, EXERCISED, ASSIGNED, CLOSED |
| created_at, updated_at | TEXT | |

Index: `idx_legs_position`.

### orders
Framework-tracked orders. Written only through `OrderService`.

| Column | Type | Notes |
|---|---|---|
| order_ref | TEXT PK | `<bot_id>:<position_id>:<role>` |
| position_id | TEXT | FK |
| bot_id | TEXT | |
| role | TEXT | open, takeprofit, stoploss, close |
| order_id, perm_id, client_id | INTEGER | IB identifiers |
| account | TEXT | |
| action, order_type, tif | TEXT | |
| total_quantity | REAL | |
| limit_price, aux_price | REAL | |
| oca_group | TEXT | |
| oca_type, trigger_method | INTEGER | |
| outside_rth | INTEGER | 0/1 |
| reference_price | REAL | Price the bot expected, used to derive slippage |
| modify_count | INTEGER | |
| contract_json | TEXT | Serialized contract (BAG legs included) |
| status | TEXT | IB order status, or `Error` |
| status_message | TEXT | |
| error_code | INTEGER | IB rejection code |
| filled_quantity | REAL | |
| avg_fill_price | REAL | |
| created_at, updated_at | TEXT | |

Indexes: `idx_orders_position`, `idx_orders_bot_status`.

### fills
| Column | Type | Notes |
|---|---|---|
| exec_id | TEXT PK | |
| order_ref, position_id | TEXT | FKs |
| bot_id | TEXT | |
| perm_id, order_id | INTEGER | |
| time | TEXT | |
| con_id | INTEGER | |
| sec_type, symbol, local_symbol | TEXT | A BAG order produces one `BAG` row (combo price) plus one `OPT` row per leg (leg price); seen on the real Gateway 2026-12-21 |
| side | TEXT | |
| shares, price | REAL | |
| cum_qty, avg_price | REAL | |
| exchange, account | TEXT | |
| commission, commission_currency, realized_pnl | REAL / TEXT | Filled in by the commission report, later than the fill; for a BAG order only the leg rows get a commission |
| created_at | TEXT | |

Indexes: `idx_fills_position`, `idx_fills_order`.

### order_events
Append-only audit trail.

| Column | Type | Notes |
|---|---|---|
| event_id | TEXT PK | UUID |
| order_ref, position_id | TEXT | FKs |
| bot_id | TEXT | |
| event_type | TEXT | placed, modified, cancel_requested, status, error |
| status | TEXT | |
| filled_quantity, remaining_quantity, avg_fill_price, limit_price, aux_price | REAL | |
| error_code | INTEGER | |
| message | TEXT | |
| timestamp | TEXT | |

Indexes: `idx_order_events_order`, `idx_order_events_position`.

## Changes from v3
No migration. v4 replaced the v1 to v3 layouts: `virtual_positions` dropped `legs_data`, `expiration`, `tp_order_id`, `sl_order_id` (legs moved to `position_legs`); `PENDING` was renamed `ENTRY_PENDING` and a status CHECK was added; `orders` gained typed columns (`account`, `oca_group`, `oca_type`, `trigger_method`, `outside_rth`, `reference_price`); `entry_latches` and `order_events` were added. Reason: no relevant data existed yet. Older files must be archived or deleted.
