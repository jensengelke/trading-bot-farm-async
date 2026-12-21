# Bot: `gateway_monitor`

Observer: watches the IB Gateway the farm is connected to and reports on Telegram. Places no orders. Runs in `live` and `live-read` (`config/<instance>/gateway_monitor.yaml`).

- Code: `bots/gateway_monitor/bot.py`, `config.py` (`GatewayMonitorConfig`), `formatters.py`. Connection messages use `framework.formatters.format_connection_state_change`; credentials via `framework.telegram_client.get_telegram_client`.
- Docs: [`docs/gateway_monitor.md`](../../docs/gateway_monitor.md); the Gateway side is in [`docs/linux-containers.md`](../../docs/linux-containers.md) ("Gateway probe", "Gateway monitor").
- Tests: `tests/test_gateway_monitor.py` (33), `tests/test_instance_config.py`.
- Config: `name`, `connection`, `notify_on_connection` (true), `interval_seconds` (60), `probe_timeout_seconds` (20), `grace_seconds` (300), `restart_command` (empty = alert only). Unknown keys are rejected.

## Behaviour

`start()` connects, subscribes to `connectedEvent` / `disconnectedEvent` (a Telegram message for each, plus one at start). Before `connect()` it registers a waiting listener on `IBConnectionManager`: when the farm has waited 60 s for Gateway (first connect or reconnect, usually 2FA missing) it sends one "farm is waiting for the Gateway" message per wait. Then it loops every `interval_seconds`:

1. If `ib.isConnected()` is false: nothing to probe. The reconnect loop of `IBConnectionManager` owns it. The half-dead window is reset.
2. Otherwise a fresh `qualifyContractsAsync(Index('SPX', 'CBOE'))` with `probe_timeout_seconds`, tried twice (10 s apart). A drop during the lookup counts as "not connected", not as half-dead.
3. First failure: warning message, window starts. A later success: "recovered" message, window cleared. Still failing after `grace_seconds`: message, then `restart_command` (run without a shell, 120 s limit); the window is cleared, so a Gateway that is still half-dead after the restart gets a new warning and a new window. A failing restart command is reported on Telegram and monitoring goes on.
4. The sleep before the next probe is shortened so one probe lands at the end of the window; the restart is never earlier than `grace_seconds`.

## Notes

- Only the SPX lookup is used (the standalone probe also checks the account summary). On the shared `IB` the account summary request would clear `wrapper.acctSummary`, which `framework/account_service.py` reads.
- A restart is a cold start: one 2FA approval on the phone. Measured 2026-12-20: 5 of 5 starts after a clean container stop needed it ([`docs/linux-containers.md`](../../docs/linux-containers.md), "Open points").
- It does not replace the `telegram` bot's order, fill and daily-summary messages; that bot is no longer configured in any instance (see [telegram.md](telegram.md)).
- `restart_command` runs as the farm's user: `systemctl --user ...` works when the Quadlet units belong to that user. Empty `restart_command` = alert only.
- A farm that is hung is not watched (the bot runs inside it).
- Verified 2026-12-20 on `live-read` with `podman pause` (details in [`docs/gateway_monitor.md`](../../docs/gateway_monitor.md), section 4): warning after about 70 s, restart after 331 s, 2FA approved, farm reconnected, all messages arrived. A restart takes up to one probe (about 50 s) longer than `grace_seconds`. Short laptop sleeps do not force the state; `podman pause` does. Repeated 2026-12-21 on `live-read` with the same result (warning after about 80 s, restart after 331 s, reconnect after 2FA). The standalone probe failed with exit 1 at its `connect` step on the paused container, because a frozen process does not answer the API handshake.
