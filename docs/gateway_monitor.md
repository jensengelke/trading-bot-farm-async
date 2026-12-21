# Gateway Monitor Bot (`gateway_monitor`)

## 1. Overview

The `gateway_monitor` bot tells you on Telegram when the IB Gateway behind the farm has a problem, and restarts the Gateway container when it stays broken. It runs inside the farm, so it only watches while the farm runs.

It covers two cases:

- **Connection events.** The shared IB connection drops or is established again (Gateway restart, network, container restart). One message each. The farm reconnects by itself; the message only tells you.
- **Half-dead Gateway.** The API socket is open, but IB's servers do not answer. Seen on 2026-12-20 after the laptop slept: `reqCurrentTime` still answered, contract lookups and account summary timed out, there was no disconnect event, IBC logged nothing and the container health check (a TCP connect) said "healthy". The bot finds it with a fresh lookup of the index `SPX` on `CBOE` (needs IB's servers, no market data subscription, never answered from a cache).

### Half-dead flow

| Step | What happens |
|---|---|
| 1 | Probe every `interval_seconds` (default 60). A lookup that gets no answer within `probe_timeout_seconds` (default 20), twice in a row, is a failure. |
| 2 | First failure: Telegram warning "connection is half-dead", with the time left before the restart. |
| 3 | A later probe succeeds: "recovered after N", nothing is restarted. |
| 4 | Still failing after `grace_seconds` (default 300 = 5 min): Telegram "restarting the container now", then `restart_command`. |
| 5 | Still half-dead after the restart: a new warning and a new window start. |

While the connection is down (`ib.isConnected()` is false) the bot does not probe and does not restart. The reconnect loop in `IBConnectionManager` handles that (nightly restart, container restart, waiting for 2FA); another restart there would only cost another 2FA prompt.

**A restart costs one 2FA approval on your phone.** The "restarting" message says so.

## 2. Configuration Parameters

File: `config/<instance>/gateway_monitor.yaml` (unknown keys are rejected).

| Parameter | Type | Default | Description |
|---|---|---|---|
| `type` | `string` | **Required** | Must be `"gateway_monitor"`. |
| `name` | `string` | `"IB Gateway"` | Name in the messages; put the instance in it (`"IB Gateway live"`). |
| `connection` | `string` | `"default"` | Telegram connection in `.secret-config.yaml` (`telegram.connections.<connection>`). |
| `notify_on_connection` | `boolean` | `true` | Message when the IB connection drops or is established, one at start, and one when the farm has waited 60 s for the Gateway (2FA pending). |
| `interval_seconds` | `number` | `60` | Seconds between probes (> 0). |
| `probe_timeout_seconds` | `number` | `20` | Seconds the SPX lookup may take (> 0). |
| `grace_seconds` | `number` | `300` | How long the Gateway may stay half-dead before the restart; `0` restarts at once (>= 0). |
| `restart_command` | `string` | empty | Command that restarts the container, run without a shell. Empty: alert only. |

Shipped values:

```yaml
# config/live/gateway_monitor.yaml
type: "gateway_monitor"
name: "IB Gateway live"
connection: "default"
notify_on_connection: true
interval_seconds: 60.0
probe_timeout_seconds: 20.0
grace_seconds: 300.0
restart_command: "systemctl --user restart ib-gateway-live.service"
```

`config/live-read/gateway_monitor.yaml` is the same with `ib-gateway-live-read.service`.

### Changing the 5-minute window

Edit `grace_seconds` and restart the farm. The restart is never earlier than the window; it can be late by the length of the last probe (up to about 50 s: two tries of 20 s plus a pause of 10 s).

### Restart command

`restart_command` runs as the user of the farm. For the Quadlet units of [`linux-containers.md`](linux-containers.md) use `systemctl --user restart ib-gateway-<instance>.service`. It is split like a shell would split it, but no shell runs, so pipes and `&&` do not work. If it exits non-zero or takes longer than 120 s you get a "restart FAILED" message and the bot keeps monitoring. Empty `restart_command`: alert only.

## 3. Alert samples

```
⚠️ IB Gateway live: connection is half-dead.
The API socket is open, but IB does not answer: contract lookup SPX: no answer within 20s
If SPX contracts still cannot be resolved after 5 min, the container is restarted automatically (approve 2FA on your phone).

🔄 IB Gateway live: still half-dead after 5 min. Restarting the container now.
Approve 2FA on your phone.

🟢 IB Gateway live: connection recovered after 120 s. No restart.
```

Connection messages look like the ones in [`telegram.md`](telegram.md) ("IBKR Connected & Online", "IBKR Disconnected!").

## 4. Testing it

Force the half-dead state with `podman pause ib-gateway-<instance>` (the process freezes, the published port stays open) and leave the container paused: the bot warns after about a minute, restarts the container after `grace_seconds` and you approve the 2FA prompt. Do not `podman unpause` first if you want to see the restart. Result of the real run on 2026-12-20:

`podman pause ib-gateway-live-read` at 17:03:47 (farm and monitor kept running). Half-dead detected 17:04:54 (SPX lookup unanswered, 2 tries, about 70 s after the pause), warning sent; "still half-dead" probes at 17:06:44 and 17:08:35 sent nothing more; at 17:10:25 (331 s: the last probe ran past the 300 s window) "restarting now" was sent and `systemctl --user restart ib-gateway-live-read.service` ran; the farm logged the disconnect; 2FA dialog 17:10:32, login completed 17:11:05, farm reconnected 17:11:12 (connect message; its first send hit "Connection reset by peer" and went out on the client's retry), probe passes again. All Telegram messages arrived. Pause/unpause is the repeatable way to force the state; short laptop sleeps (about 3 min) did not cause it.

Second run on 2026-12-21 (`live-read`, farm started fresh, default `grace_seconds` 300):

| Time | Event |
|---|---|
| 10:47:44 | `podman pause ib-gateway-live-read` |
| 10:47:45 | `deploy/probe-gateway.py --port 4002 --attempts 2 --retry-delay 5 --timeout 10`: both attempts fail at `connect` ("no answer within 15s", the frozen process never answers the API handshake), prints `FAIL port=4002 connect: ...`, exit code 1, 25 s in total |
| 10:48:31 / 10:49:01 | monitor: SPX lookup unanswered, two tries; "half-dead" warning (about 80 s after the pause). The window started here |
| 10:50:52, 10:52:42 | "still half-dead", no further message |
| 10:54:32 | 331 s after the window started: "restarting the container", `systemctl --user restart ib-gateway-live-read.service`, farm logged the disconnect |
| 10:54:37, 10:54:51, 10:55:15 | reconnect attempts (5 s, 10 s, 20 s backoff) while the container was starting |
| about 10:55 | 2FA approved on the phone, `IBKR connection established` at 10:55:19, all bots running again |
| 11:00 | `deploy/probe-gateway.py --port 4002` against the restarted Gateway: `OK` (all three steps), exit 0 |

The error log of the monitor held only the expected warnings; no "Telegram message was not delivered" or "Telegram send failed" entry (the bot logs those when a send fails). The farm was stopped with `SIGTERM` afterwards (clean exit).

Two things to know about the standalone probe against a **paused** container: it fails at `connect`, not at the account summary or the SPX lookup, because the frozen process does not answer the API handshake. The monitor, which already holds an open connection, fails at the SPX lookup. Both report the failure; the probe's later steps are only reached by a Gateway that accepts the connection but has lost IB's servers (not reproducible with `podman pause`, covered by the unit tests).

A short laptop sleep (about 3 minutes) did not produce the state; after a longer sleep `live-read` was half-dead on 2026-12-19.

## 5. Relation to other parts

- The old `telegram` bot also sent connection messages. It is no longer configured in any instance (see [`telegram.md`](telegram.md)); order, fill and daily-summary messages are therefore not sent at the moment.
- `deploy/probe-gateway.py` stays as a manual check (for example after a laptop resume). It also checks the account summary, which the bot does not: on the shared connection that request would clear the cache `framework/account_service.py` reads.
- The bot cannot see a hung farm, because it runs inside it.
