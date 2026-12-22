# Linux with containers: IB Gateway under Podman & Target Machine Setup

Status: **Gateway containers verified with live login and daily auto-restart; weekly stop/start timer rehearsed.** Gateway + IBC run in rootless Podman containers under systemd (Quadlet); the trading bot farm runs natively as a systemd service on the host. This document contains full instructions for setting up the target Linux machine and registering all systemd units.

## Decision

| Question | Answer |
|---|---|
| Gateway + farm in one container? | **No.** One Gateway container per instance, the farm runs as a normal systemd service on the host and connects to `127.0.0.1:<port>`. The Gateway needs Java, Xvfb and the 2FA lifecycle; the farm needs Python, `logs/`, `data/` and frequent code updates. Separate lifecycles let you restart a sick Gateway without touching the farm, and the other way round. |
| Is IBC needed? | **Yes.** IB Gateway has no unattended login. IBC types user and password, answers dialogs (existing session, disclaimers, 2FA timeout), and its start script `ibcstart.sh` implements the autorestart that avoids daily 2FA (see [`todo.md`](todo.md) item 1). The container's own start script is only a wrapper that starts Xvfb, IBC and a port relay. |
| Which image? | [`gnzsnz/ib-gateway-docker`](https://github.com/gnzsnz/ib-gateway-docker), pinned to `ghcr.io/gnzsnz/ib-gateway:10.50.1l` (IB Gateway 10.50.1l stable, IBC 3.24.2). Own Dockerfile later if you need the newest Gateway: gnzsnz's [`stable/Dockerfile`](https://github.com/gnzsnz/ib-gateway-docker/blob/master/stable/Dockerfile) is about 100 lines and is the template. |
| Why not build now? | Your `ibgateway-stable-standalone-linux-x64.sh` URL has no version in it, so a rebuild silently changes Gateway. gnzsnz pins a version and checks a sha256. The installer URL works without any cookies or headers (`curl -O <url>`, 366 MB, checked 2026-12-19). |

**Risk to track:** the gnzsnz README says the image moves from IBC (archived 2026-09-01) to [`gnzsnz/ibcontroller`](https://github.com/gnzsnz/ibcontroller) on `master`, not before **2027-01-10**, and that this breaks compose and env files. Pin an exact tag (the units do). ibcontroller is young (created 2026-09, v0.2.1, 6 stars), so staying on the pinned IBC tag until it matures is reasonable.

## Your goals

| Goal | How it is met | Verified |
|---|---|---|
| 1. Licence OK for private use | IBC is GPLv3, gnzsnz scripts MIT, IB Gateway is IB's proprietary software under your IB account terms. Private use is the normal case. The image downloads IB's installer from gnzsnz's GitHub release mirror (sha256-checked). Not legal advice. | n/a |
| 2. MFA once a week | IBC `AutoRestartTime` + settings volume: Gateway restarts daily and reuses the stored session (autorestart file in `tws_settings`). Needs `TWOFA_TIMEOUT_ACTION=restart`. | Env wiring only. The `autorestart` mechanism is read from `ibcstart.sh`; not run against IB. |
| 3. Watch and restart | Podman health check on the API port (`HealthOnFailure=kill`) plus systemd `Restart=always`. | Yes: container reached `unhealthy` and was killed after 3 failures in a test with dummy credentials. The probe succeeds on a listening port and fails on a closed one. |
| 4. Mount settings and logs | `~/ib-gateway/<instance>/settings` is mounted at `/home/ibgateway/tws_settings` (jts.ini, autorestart file, `launcher.log`). | Yes, with `UserNS=keep-id:uid=1000,gid=1000`. Without it: `jts.ini: Permission denied`. |
| 5. Several instances | One unit per instance: own container name, host port, settings directory, env file and secret. | Both units generate; two simultaneous Gateways not run. |
| 6. Python to Gateway | Container port 4003 (socat) to Gateway 4001, published as `127.0.0.1:4001` (bot) and `127.0.0.1:4002` (main). `config/*/config.yaml` stays unchanged. | Port mapping from the generated command only. |

## Files

- [`deploy/quadlet/ib-gateway-bot.container`](../deploy/quadlet/ib-gateway-bot.container) and [`ib-gateway-main.container`](../deploy/quadlet/ib-gateway-main.container) (separate IB user, `READ_ONLY_API=no` in both since 2026-12-22): one Quadlet unit per instance. [`ib-gateway-demo.container`](../deploy/quadlet/ib-gateway-demo.container) is the paper-trading unit of instance `demo` (see "Demo instance (paper trading)" below; template for its env file: `demo.env.example`). It is not part of the weekly timers or of the default of `start-gateways.sh`.
- [`deploy/quadlet/bot.env.example`](../deploy/quadlet/bot.env.example): template for the per-instance env file (user id only).
- [`deploy/start-gateways.sh`](../deploy/start-gateways.sh): starts the Gateways **one at a time**, waits until each is logged in before starting the next (one phone receives all 2FA prompts, the last prompt wins).
- [`deploy/force-gateway-restart.sh`](../deploy/force-gateway-restart.sh) `<bot|main|demo>`: restarts one Gateway container by hand (for example a half-dead one after the host slept) and waits until it is logged in, i.e. until you approved the 2FA prompt (`LOGIN_TIMEOUT`, default 600 s). Exit 0 logged in, 1 restart failed or no login in time, 2 bad argument. A running farm reconnects by itself.
- [`deploy/check-gateways.py`](../deploy/check-gateways.py): connects from the host with `ib_async` (read-only, client id 99) and reports per instance.
- [`deploy/probe-gateway.py`](../deploy/probe-gateway.py): the **health probe** (see "Gateway probe" below). Exit 0 healthy, 1 failed.
- [`deploy/systemd/ib-gateway-probe@.service`](../deploy/systemd/ib-gateway-probe@.service) and [`.timer`](../deploy/systemd/ib-gateway-probe@.timer): run the probe every 5 minutes, one instance per Gateway port (`ib-gateway-probe@4001`).
- [`bots/gateway_monitor/`](../bots/gateway_monitor): the **monitor** bot (see "Gateway monitor"): Telegram messages for connection events, half-dead detection, container restart after a grace window (default 5 min). Runs inside the farm.
- [`deploy/systemd/ib-gateway-weekly-stop.{service,timer}`](../deploy/systemd) and [`ib-gateway-weekly-start.{service,timer}`](../deploy/systemd), [`deploy/weekly-gateway-start.sh`](../deploy/weekly-gateway-start.sh), [`deploy/notify-telegram.py`](../deploy/notify-telegram.py): the **weekly stop and start** (see "Weekly stop and start").

Secrets live only in Podman secrets (password) and in `~/.config/ib-gateway/*.env` (user id, mode 600), never in the repository. Type them yourself; do not paste them into a chat or an AI agent's terminal.

## Setup, step by step

Run every command from the repository root unless it says otherwise.

### Step 0: prerequisites

```bash
podman --version                 # 4.4 or newer is needed for Quadlet; tested with 6.1.2
id -u                            # must print 1000 (see "uid" below)
loginctl show-user $USER -p Linger   # must print Linger=yes, otherwise: sudo loginctl enable-linger $USER
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt   # for deploy/check-gateways.py
```

**uid:** the image runs as uid/gid 1000. `UserNS=keep-id:uid=1000,gid=1000` in the units maps your host uid 1000 to it so the bind-mounted settings directory is writable. If `id -u` is not 1000, use `UserNS=auto` and `podman unshare chown 1000:1000 ~/ib-gateway/*/settings` instead.

### Step 1: pull the image

```bash
podman pull ghcr.io/gnzsnz/ib-gateway:10.50.1l
```

The tag is pinned on purpose (see "Risk to track" above). About 1.1 GB.

### Step 2: install the units and directories

```bash
mkdir -p ~/ib-gateway/bot/settings ~/ib-gateway/main/settings \
         ~/.config/ib-gateway ~/.config/containers/systemd
cp deploy/quadlet/ib-gateway-bot.container deploy/quadlet/ib-gateway-main.container ~/.config/containers/systemd/
systemctl --user daemon-reload
systemctl --user list-unit-files 'ib-gateway-*'      # both must be listed as "generated"
```

What these commands do:

- `cp` puts the two Quadlet files where Podman's systemd generator looks for them.
- `systemctl --user daemon-reload` makes systemd re-run that generator, which turns each `.container` file into a service unit (`ib-gateway-bot.service`, `ib-gateway-main.service`). **It starts nothing.** Run it again after every edit of an installed `.container` file.
- `systemctl --user list-unit-files` only lists the generated units. `generated` means "exists, not started, not enabled".

**No autostart at boot:** the unit files have no `[Install]` section, so nothing is wired into `default.target` and neither Gateway starts at boot or at login. Only `deploy/start-gateways.sh` (or `systemctl --user start ib-gateway-<instance>`) starts one. Check it: `ls /run/user/$(id -u)/systemd/generator/default.target.wants/` must not list `ib-gateway-*`. Note that `Restart=always` is still set: it restarts a Gateway that died while it was running, but not at boot.

`~/ib-gateway/<instance>/settings` holds Gateway's `jts.ini`, the `autorestart` file (the thing that saves you the daily 2FA) and `launcher.log`. Keep it between restarts; one directory per instance, never shared.

### Step 3: your IB user names

One env file per instance. It holds only the login name, not the password.

```bash
cp deploy/quadlet/bot.env.example ~/.config/ib-gateway/bot.env
cp deploy/quadlet/bot.env.example ~/.config/ib-gateway/main.env
chmod 600 ~/.config/ib-gateway/*.env
${EDITOR:-nano} ~/.config/ib-gateway/bot.env        # TWS_USERID=<IB user of the bot instance>
${EDITOR:-nano} ~/.config/ib-gateway/main.env   # TWS_USERID=<IB user of main>
```

The two users must be different (the farm already uses separate IB users for `bot` and `main`). Check without printing the names: `grep -c '^TWS_USERID=.\+' ~/.config/ib-gateway/*.env` must print `1` twice, and `grep -L your-ib-login-name ~/.config/ib-gateway/*.env` must list both files.

### Step 4: passwords as Podman secrets

`read -rs` does not echo and does not put the password into your shell history.

```bash
read -rs -p "IB password for bot: " P; echo; printf %s "$P" | podman secret create ib-bot-password - ; unset P
read -rs -p "IB password for main: " P; echo; printf %s "$P" | podman secret create ib-main-password - ; unset P
podman secret ls                  # shows names only, never values
```

Wrong password typed? `podman secret rm ib-bot-password` and create it again. To change it later, stop the service first, then remove and recreate the secret.

Using 1Password:
```bash
op item get "ibkr bot" --fields password --reveal | podman secret create ib-bot-password -
op item get "ibkr bot" --fields password --reveal | podman secret create ib-main-password -
podman secret ls  
```

### Step 5 (recommended for the first run): VNC to see the Gateway window

If no phone prompt arrives you need to see what Gateway and IBC are showing (a device list, a dialog, a login error). VNC is off by default. Enable it once, on loopback only:

```bash
P=$(LC_ALL=C tr -dc 'A-Za-z0-9' </dev/urandom | head -c 8)
echo "VNC password (copy it now, it is not stored anywhere else): $P"
printf %s "$P" | podman secret create ib-bot-vnc - ; printf %s "$P" | podman secret create ib-main-vnc - ; unset P
sed -i -E 's/^#(PublishPort=127\.0\.0\.1:590[01]:5900|Secret=ib-(bot|main)-vnc|Environment=VNC_SERVER_PASSWORD_FILE=)/\1/' \
    ~/.config/containers/systemd/ib-gateway-*.container
systemctl --user daemon-reload
```

The same generated password is used for both instances. It has 8 characters on purpose: VNC authentication only uses the first 8. Podman cannot show a secret again; if you lose it, run `podman secret rm ib-bot-vnc ib-main-vnc`, repeat the commands above and restart the services.

Ports: `bot` on `127.0.0.1:5900`, `main` on `127.0.0.1:5901`. Connect a VNC viewer to `localhost:5901` (for a remote server use `ssh -L 5901:127.0.0.1:5901 <host>`). When everything works, comment the three lines again in the installed units and `daemon-reload`.

The unit files in the repository keep these lines commented. The edit above only changes the installed copies in `~/.config/containers/systemd/`.

### Step 6: start both Gateways, one after the other

```bash
deploy/start-gateways.sh main bot
```

What it does, per instance: `systemctl --user start` the unit, then wait until the Gateway API port is open **inside the container**, which only happens after login and 2FA succeeded. Only then it starts the next instance. After `LOGIN_TIMEOUT` (default 600 s) without login it stops that instance and does not start the next. The probe runs inside the container because the published host port accepts connections even when nothing listens behind it (seen on 2026-12-19: the host port looked open while Gateway was still at the 2FA dialog).

Approve each phone prompt as it arrives. Second prompt = second instance. Watch in parallel: `journalctl --user -u ib-gateway-main -f`.

### Step 7: verify both are connected

```bash
.venv/bin/python deploy/check-gateways.py          # bot=4001 and main=4002
systemctl --user is-active ib-gateway-bot ib-gateway-main
podman ps --format '{{.Names}} {{.Status}}'        # "healthy" appears after the health check has run once
```

Expected: `OK` for both ports, with a server version and one or more accounts. `FAIL ... ConnectionRefused` means not logged in yet (or the API is not reachable); look at the journal and, with step 5, at the VNC window.

### If no 2FA prompt arrives on the phone

The journal shows `detected dialog entitled: Second Factor Authentication` and `You should specify the required second factor device using the SecondFactorDevice setting` (seen on 2026-12-19). IBC reached the 2FA step, so user name and password were accepted. Check, in this order:

1. **VNC (step 5):** look at the Gateway window. A list of devices that waits for a selection means no push was sent yet.
2. **Several 2FA devices** on the account (journal: `You should specify the required second factor device using the SecondFactorDevice setting`): IBC must pick one entry of the device list. Add the device name to that instance's env file, **exactly as the list shows it** (spelling, case, spaces; see "Configuration reference" below), then restart that instance:

   ```bash
   echo 'TWOFA_DEVICE=<device name as shown in the list>' >> ~/.config/ib-gateway/main.env
   systemctl --user restart ib-gateway-main
   ```

   The name is visible in the Gateway window (VNC, step 5). No quotes around the value: Podman's `--env-file` keeps them as part of the value.
3. **Phone side:** the prompt comes from the IBKR Mobile app (IB Key). Check notifications are allowed and that you are logged in there with the account of *this* instance. A second login for another account within seconds may replace the first prompt: start one instance only (`deploy/start-gateways.sh main`) until it works.
4. **Account:** a login failure or "existing session" dialog is visible only via VNC or `launcher.log` in the settings directory.

### Rename an instance (done once, 2026-12-22: `live-read` to `main`, `live` to `bot`)

A rename needs a full 2FA, because stopping a Gateway removes its autorestart file. Podman secrets cannot be renamed: copy each one and compare hashes without printing it (`podman secret inspect --showsecret --format '{{.SecretData}}' OLD | head -c -1 | podman secret create NEW -`; `head -c -1` drops only the newline the template adds, an original secret may itself end in a newline). Keep your local edits (for example the VNC lines) by regenerating the installed units from the installed files with the same renames, then stop, move `~/ib-gateway/<old>` and the env file, `daemon-reload`, `deploy/start-gateways.sh main bot`, `deploy/check-gateways.py`, and only then remove the old secrets and env files.

If the 2FA push does not arrive, `deploy/start-gateways.sh` waits `LOGIN_TIMEOUT` (600 s) and then **stops that container**. Start it again for a fresh push; a plain second start worked on 2026-12-22 after a first push that never reached the phone (cause unknown).

### Stop, reset, remove

```bash
systemctl --user stop ib-gateway-bot ib-gateway-main      # stop
podman secret rm ib-bot-password ib-main-password         # remove secrets
rm -rf ~/ib-gateway/bot ~/ib-gateway/main                 # forget the session: next start needs 2FA
```

Autostart at boot is deliberately off (no `[Install]` section in the units). To enable it later, add `[Install]` with `WantedBy=default.target` to the installed units and `daemon-reload`; mind that both Gateways would then start at the same time and send two 2FA prompts at once.

Validate edited units without starting anything: `QUADLET_UNIT_DIRS=<dir> /usr/lib/systemd/user-generators/podman-user-generator -dryrun`. Quoting matters: `Environment="AUTO_RESTART_TIME=07:01 AM"` needs the quotes, otherwise systemd splits at the space.

## Demo instance (paper trading)

Instance `demo` runs against an **IB paper trading account** and has its own Gateway container, so strategies can be tested without risking money. It is separate from `bot` and `main` in everything: Quadlet unit [`ib-gateway-demo.container`](../deploy/quadlet/ib-gateway-demo.container), env file, Podman secret, settings directory, config directory [`config/demo`](../config/demo), database `data/demo_positions.db`.

| | `bot` | `main` | `demo` |
|---|---|---|---|
| Account | live | live | **paper** (`DU...`) |
| `TRADING_MODE` | live | live | `paper` |
| Gateway API port **inside** the container | 4001 | 4001 | **4002** |
| socat relay (container) → host port | 4003 → `127.0.0.1:4001` | 4003 → `127.0.0.1:4002` | **4004** → `127.0.0.1:4003` |
| Unit / container | `ib-gateway-bot` | `ib-gateway-main` | `ib-gateway-demo` |
| Env file / secret | `bot.env` / `ib-bot-password` | `main.env` / `ib-main-password` | `demo.env` / `ib-demo-password` |
| Weekly stop/start timers | yes | yes | **no** (start and stop by hand) |

The scripts [`start-gateways.sh`](../deploy/start-gateways.sh) and [`force-gateway-restart.sh`](../deploy/force-gateway-restart.sh) know `demo` and probe the paper port inside the container. `demo` is **not** in the default list of `start-gateways.sh` and not in the weekly stop unit, so the live routine does not touch it.

Sample bot configs in `config/demo` (all options explained in comments): [`strategy_demo.yaml`](../config/demo/strategy_demo.yaml) (with `exit_conditions`) and [`optionomega_demo.yaml`](../config/demo/optionomega_demo.yaml) (with `profit_target`, `stop_loss` and the deadline close). Every `*.yaml` in the directory except `config.yaml` is started as a bot, so delete or rename (`.bak`) the ones you do not want.

### Step D0: what you need from IB (once)

1. **A paper trading account.** IB Account Management > Settings > Account Settings > Paper Trading Account. There you also see the **paper user name** and set its **password**. Use this paper user name for the Gateway: it differs from the live user name, so it does not collide with the sessions of `bot` and `main`, and it normally does not ask for 2FA (if it does, the phone prompt works like for the other instances).
2. **Market data.** The paper account gets real-time data only if you switch on "Share real-time market data subscription with paper trading account" (same settings page) and the live account has the subscriptions. **The shared subscription cannot be used by two sessions at once:** while the live user whose data is shared is logged in anywhere (here: the `bot` or `main` Gateway), every request on the paper Gateway fails with IB error 10197 "No market data during competing live session" and no tick arrives (seen 2026-12-22: the `strategy` bot only logged `Could not get valid current price from ticker: last=None, close=None`, the error itself was not in its log). Fix: stop the Gateway of the shared live user while you test (`systemctl --user stop ib-gateway-bot`, or `main`), or set the sharing to "No" (the paper account then gets delayed data and the bots would have to request it, see `docs/todo.md`). Without data the `strategy` exit condition cannot evaluate: it needs option Greeks (`modelGreeks`) and skips the position (warning in the log) when they are missing.
3. **API orders on index options** may need the one-time "verify in Client Portal" confirmation (error 201, see [`memory-bank/bots/strategy.md`](../memory-bank/bots/strategy.md)) for the paper account too.

### Step D1: user name and password (type them yourself, not in a chat)

```bash
mkdir -p ~/ib-gateway/demo/settings ~/.config/ib-gateway ~/.config/containers/systemd
cp deploy/quadlet/demo.env.example ~/.config/ib-gateway/demo.env
chmod 600 ~/.config/ib-gateway/demo.env
${EDITOR:-nano} ~/.config/ib-gateway/demo.env        # TWS_USERID=<IB paper user name>
read -rs -p "IB password for demo (paper): " P; echo; printf %s "$P" | podman secret create ib-demo-password - ; unset P
podman secret ls                                     # names only
```

### Step D2: install the unit

```bash
cp deploy/quadlet/ib-gateway-demo.container ~/.config/containers/systemd/
systemctl --user daemon-reload
systemctl --user list-unit-files 'ib-gateway-demo*'   # must be listed as "generated"
```

Like the others the unit has no `[Install]` section: nothing starts at boot. The image is the same pinned one as for `bot` and `main` (already pulled in Step 1). Optional VNC: create the secret `ib-demo-vnc` and remove the `#` of the three VNC lines in the installed copy (host port 5902), as in Step 5.

### Step D3: start the paper Gateway

```bash
deploy/start-gateways.sh demo
.venv/bin/python deploy/check-gateways.py demo=4003
```

`check-gateways.py` prints the account the Gateway reports: it must start with `DU`. If it starts with `U` you logged in to a live account, stop the unit (`systemctl --user stop ib-gateway-demo`) and fix `demo.env`. Do not share the output publicly (it contains the account id). Logs: `journalctl --user -u ib-gateway-demo -f`.

### Step D4: farm secrets

```bash
cp config/demo/.secret-config.yaml.example config/demo/.secret-config.yaml
chmod 600 config/demo/.secret-config.yaml
${EDITOR:-nano} config/demo/.secret-config.yaml      # selected_account: the DU... id from Step D3
```

`.secret-config.yaml` is gitignored. The `strategy` and `optionomega` bots send no Telegram messages, so the Telegram block can stay out.

### Step D5: first run without orders

Set `test_mode: true` in both bot files and run the farm in a terminal from the repository root (Ctrl+C stops it):

```bash
.venv/bin/python trading_bot_farm.py --config config/demo
```

Put an `entry_times` entry (`strategy_demo.yaml`) or the `floating_entry` window (`optionomega_demo.yaml`) in the next few minutes, during US market hours (the schedule is New York time; the bot sleeps until then). Logs: `logs/demo/strategy_demo.log`, `logs/demo/optionomega_demo.log` (`-trace.log` has DEBUG). Expected: the underlying price, the chosen expiration and strikes, the sampled mid price and the log line `TEST MODE` / the OptionOmega test-mode result, and no order. A configuration error shows as a validation error at startup (the schema rejects unknown keys).

As a service instead (same unit template as in "Setting Up the Farm Systemd Service"): `systemctl --user start trading-bot-farm@demo` (do not `enable` it).

### Step D6: test the exit conditions

Set `test_mode: false`, restart the farm. A `test_mode` run of `optionomega` already used up the latch of that entry time (key `date HH:MM`; floating entry: the day): use another entry time, or delete the row from the `entry_latches` table of `data/demo_positions.db`. Check the paper account in TWS or Client Portal (or `.venv/bin/python show_db.py data/demo_positions.db --summary`).

- **`strategy` exit condition (`position_delta`).** After the fill the bot places the GTC take profit and stop loss. Every 60 s it computes the position delta from the leg Greeks. To force the close, set the threshold of `exit_conditions` to `operator: ">="`, `threshold: 0.0` (a put credit spread has a positive delta): at the next check the log shows `Exit conditions met for position ...: closing it`, a SELL limit order on the combo at the mid price, price steps, then `Position ... closed at ...`. The take profit and stop loss are cancelled when the close fills. Read the delta of each check in `logs/demo/strategy_demo.log` (`Condition 'delta_grew': Current delta=..., Threshold=...`) to tune the threshold: the sample spread (728/725 put, 0 DTE) showed 0.14 to 0.23 during the first hour after the fill, so a threshold of 0.25 stays quiet on a calm day. Checks come about every 64 s (60 s interval plus the time to read the Greeks). After the close fills, IB logs error 202 "Order Canceled" for the cancelled take profit and stop loss; that is expected, but the `optionomega` bot currently reports it as `PROTECTION REJECTED` (see `docs/todo.md`, restart the farm afterwards).
- **`optionomega` exits.** After the fill the bot places the GTC take profit and stop loss as one OCA group (log `Placed GTC PT ... / SL ... (OCA ...)`; check in TWS that both orders exist and that cancelling/filling one cancels the other). To force the deadline close, raise `close_full_position_before_first_leg_expires_minutes` above the minutes left until the session close (for example `600`): at the next cycle (60 s) the take profit and stop loss are cancelled and the soft-exit limit order starts at the mid price. Not yet verified on any Gateway: this is the release gate in [`docs/todo.md`](todo.md) item 2; note what IB accepts or rejects (BAG order with `SMART`, OCA group on the combo, stop `trigger_method`, XSP option chain / trading class) in [`memory-bank/bots/optionomega.md`](../memory-bank/bots/optionomega.md).
- If the farm is stopped with an open position its GTC orders stay at IB. Clean up in the paper account by hand if needed (cancel orders, close the position) and check `show_db.py` for positions still `OPEN` so they do not block `max_open_positions`.

### Step D7: stop the demo

```bash
systemctl --user stop trading-bot-farm@demo ib-gateway-demo      # or Ctrl+C the farm, then stop the Gateway
```

A stopped Gateway needs a fresh login on the next start (autorestart file removed), as for the other instances. Remove everything: `podman secret rm ib-demo-password`, `rm -rf ~/ib-gateway/demo ~/.config/ib-gateway/demo.env ~/.config/containers/systemd/ib-gateway-demo.container`, `systemctl --user daemon-reload`.


## Configuration reference: three layers

A Gateway setting can live in three places. Know which layer owns it before you change it.

| Layer | What it is | Where you change it | Applied |
|---|---|---|---|
| 1. Image | Start script and templates of `gnzsnz/ib-gateway`: Xvfb, VNC, port relay, creates the two config files below from environment variables | Unit file (`Environment=`) or per-instance env file | at every container start |
| 2. IBC | `config.ini`: logs in, answers dialogs, applies some Gateway settings, handles restarts | Env variable of layer 1 (table below), or your own template | at every container start: `config.ini` is regenerated from the template, **hand edits inside the container are lost** |
| 3. IB Gateway | The Configure dialog (API port, precautions, trusted IPs, ...), stored in the mounted settings directory (`jts.ini` and further files, see below) | Gateway UI (VNC), or an IBC setting from layer 2 that overrides it | stored between runs; IBC overrides win at login |

Environment variables are set in two places: the **unit file** for values that differ between instance types (`READ_ONLY_API`, ports) and the **env file** `~/.config/ib-gateway/<instance>.env` for per-account values (`TWS_USERID`, `TWOFA_DEVICE`). Format of the env file: one `NAME=value` per line, no quotes, no spaces around `=`. After a change: `systemctl --user restart ib-gateway-<instance>` (re-creates the container and re-reads both). Unit file changes also need `cp` to `~/.config/containers/systemd/` and `daemon-reload` first.

### IBC `config.ini` key to image environment variable

Verified on 2026-12-19 against the pinned image `10.50.1l` (IBC 3.24.2): rendered `config.ini` for `READ_ONLY_API`, `BYPASS_WARNING`, `TWS_USERID`, `TRADING_MODE`. Source: [`config.ini.tmpl`](https://github.com/gnzsnz/ib-gateway-docker/blob/master/stable/config/ibc/config.ini.tmpl); variable descriptions in the [image README](https://github.com/gnzsnz/ib-gateway-docker#readme); meaning of each key in the comments of IBC's own `config.ini` and the [IBC user guide](https://github.com/IbcAlpha/IBC/blob/master/userguide.md). An **empty** variable gives an empty key, and IBC then leaves the Gateway's own setting unchanged.

| `config.ini` key | Environment variable | Set in our units |
|---|---|---|
| `IbLoginId` | `TWS_USERID` | env file |
| `IbPassword` | `TWS_PASSWORD` or `TWS_PASSWORD_FILE` | Podman secret, `TWS_PASSWORD_FILE` |
| `TradingMode` | `TRADING_MODE` (`live`, `paper`; `both` starts two Gateways in one container, not used here) | `live` |
| `SecondFactorDevice` | `TWOFA_DEVICE` | not set, add to env file if the account has several devices |
| `ReloginAfterSecondFactorAuthenticationTimeout` | `RELOGIN_AFTER_TWOFA_TIMEOUT` (image default `no`) | not set |
| `SecondFactorAuthenticationExitInterval` | `TWOFA_EXIT_INTERVAL` | not set |
| `ExistingSessionDetectedAction` | `EXISTING_SESSION_DETECTED_ACTION` | `primary` |
| `OverrideTwsMasterClientID` | `TWS_MASTER_CLIENT_ID` | not set |
| `ReadOnlyApi` | `READ_ONLY_API` | `no` (`bot`), `no` (`main`, was `yes` until 2026-12-22 to test `dax_income` order staging) |
| `BypassOrderPrecautions`, `BypassBondWarning`, `BypassNegativeYieldToWorstConfirmation`, `BypassCalledBondWarning`, `BypassSameActionPairTradeWarning`, `BypassPriceBasedVolatilityRiskWarning`, `BypassUSStocksMarketDataInSharesWarning`, `BypassRedirectOrderWarning`, `BypassNoOverfillProtectionPrecaution` | **all nine** from the single `BYPASS_WARNING` (`yes` sets the checkbox, `no` clears it, empty leaves it) | not set |
| `AutoLogoffTime` | `AUTO_LOGOFF_TIME` | not set |
| `AutoRestartTime` | `AUTO_RESTART_TIME` (format `hh:mm AM/PM`) | `07:01 AM` |
| `ColdRestartTime` | `TWS_COLD_RESTART` (`hh:mm`) | not set |
| `AcceptIncomingConnectionAction` | `TWS_ACCEPT_INCOMING` (`accept`, `reject`, `manual`) | `accept` |
| `AllowBlindTrading` | `ALLOW_BLIND_TRADING` | not set |
| `SaveTwsSettingsAt` | `SAVE_TWS_SETTINGS` (for example `Every 30`) | not set |

Image-level variables that are **not** `config.ini` keys:

| Variable | Effect | Set in our units |
|---|---|---|
| `TWS_SETTINGS_PATH` | Settings directory, passed to IBC as `--tws-settings-path` | `/home/ibgateway/tws_settings` (mounted) |
| `TWOFA_TIMEOUT_ACTION` | `restart` or `exit` when 2FA is not approved in time; passed to `ibcstart.sh` as `--on2fatimeout`. `restart` is required for `AUTO_RESTART_TIME` | `restart` |
| `TIME_ZONE` | `TimeZone` in `jts.ini`, **only written if `jts.ini` does not exist yet** (a mounted settings directory with an existing `jts.ini` keeps its value). Set `TZ` too | `America/New_York` |
| `TWS_PASSWORD_FILE`, `VNC_SERVER_PASSWORD_FILE` | Read a secret from a file | both |
| `JAVA_HEAP_SIZE` | Gateway heap in MB (image default 768) | not set |
| `CUSTOM_CONFIG` | `yes` = skip all template steps (see below) | not set |
| `START_SCRIPTS`, `X_SCRIPTS`, `IBC_SCRIPTS` | Run your scripts at start / after Xvfb / after IBC | not set |
| `SSH_*` | SSH tunnel for the API port | not used |

### IBC keys without an environment variable

These keys are hard-coded in the image's template, or left empty: `FIX*`, `SecondFactorAuthenticationTimeout=180`, `ExitAfterSecondFactorAuthenticationTimeout=no`, `AcceptNonBrokerageAccountWarning=yes`, `LoginDialogDisplayTimeout=60`, `IbDir`, `StoreSettingsOnServer`, `MinimizeMainWindow=no`, `OverrideTwsApiPort`, `ReadOnlyLogin=no`, `AcceptBidAskLastSizeDisplayUpdateNotification=accept`, `SendMarketDataInLotsForUSstocks`, `TrustedTwsApiClientIPs`, `ResetOrderIdsAtStart`, `ConfirmOrderIdReset`, `ClosedownAt`, `ConfirmCryptoCurrencyOrders=transmit`, `DismissPasswordExpiryWarning=no`, `DismissNSEComplianceNotice=yes`, `CommandServerPort=0`, `ControlFrom`, `BindAddress`, `CommandPrompt`, `SuppressInfoMessages=yes`, `LogStructureScope=known`, `LogStructureWhen=never`.

To change one of them, or to set the nine Bypass* keys **individually**, mount your own copy of the template. Variables like `${TWS_USERID}` inside it are still filled in, so only the lines you change are yours:

```bash
mkdir -p ~/ib-gateway/main
podman run --rm --entrypoint cat ghcr.io/gnzsnz/ib-gateway:10.50.1l \
    /home/ibgateway/ibc/config.ini.tmpl > ~/ib-gateway/main/config.ini.tmpl
${EDITOR:-nano} ~/ib-gateway/main/config.ini.tmpl      # for example BypassSameActionPairTradeWarning=yes
```

Add to the unit `[Container]` section (installed copy and repository copy), then `daemon-reload` and restart:

```
Volume=%h/ib-gateway/main/config.ini.tmpl:/home/ibgateway/ibc/config.ini.tmpl:ro,Z
```

Tested 2026-12-19 with dummy credentials: a mounted template with `BypassOrderPrecautions=no` and `BypassSameActionPairTradeWarning=yes` produced exactly those lines, while `BYPASS_WARNING=yes` still filled the other Bypass* keys and `TWS_USERID` / `READ_ONLY_API` were substituted. Keep the template under the image version: when you move to a newer image, re-extract it and re-apply your edits.

`CUSTOM_CONFIG=yes` plus a mounted `config.ini` also works but is the blunt option: the container then skips **all** template steps (user id, trading mode, `jts.ini`), so that file must be complete.

### The Gateway layer: Configure dialog and precautions

Gateway stores what you set in its Configure dialog under the mounted settings directory, so it survives restarts. Which file holds which setting is **not yet verified**: no login has completed, so I have not seen the files. The Gateway 10.50 jars mention `jts.ini`, `tws.xml`, `ibg.xml` and `settings.xml`. After the first login look at `ls -laR ~/ib-gateway/<instance>/settings` and `head -c 300 <file>` to see the layout and whether a file is readable or encrypted.

Do not edit those files by hand: Gateway rewrites them on exit and on its own schedule. Instead, in this order:

1. **IBC override from the table above.** This is what the documentation you found describes: the API precautions are the nine `Bypass*` keys. IBC's own comment says they exist for "new TWS or Gateway instances that are being automatically installed and started without user intervention, or where user settings are not preserved between sessions (eg some Docker containers)". Set `BYPASS_WARNING=yes` in the unit or env file to tick all of them, or use the mounted template above to choose individually. `BYPASS_WARNING=no` **clears** all nine; leave it empty to keep what Gateway has.
2. **Set it once in the UI** (VNC, step 5). Add `SAVE_TWS_SETTINGS=Every 30` so Gateway saves regularly and not only on exit.
3. **`jts.ini` settings** (for example `TrustedIPs`, `UseSSL`): the image only writes `TimeZone` and a few fixed defaults. To change others mount your own `jts.ini` (`Volume=<file>:/home/ibgateway/tws_settings/jts.ini:Z`, or edit the one in the settings directory while the container is stopped).

## First login and weekly 2FA

1. Gateway restarts daily at `AUTO_RESTART_TIME`. IBC then reuses the stored session (the `autorestart` file) and does not ask for 2FA. IB expires the session about Sunday 01:00 ET, so one approval per week remains.
2. If 2FA is not approved within 180 s IBC retries (`TWOFA_TIMEOUT_ACTION=restart`), which sends a new phone prompt each time. The health check kills the container after 15 min plus 10 min of failures; systemd starts it again, which sends another prompt.
3. Proven for `bot` on 2026-12-20 with a test restart time 5 minutes after login: at the scheduled time Gateway restarted itself inside the running container and logged `autorestart file found ... authentication will not be required`, with no 2FA prompt. A farm-side `IBConnectionManager` client was disconnected at that moment and reconnected on its own 11 s later (second attempt; the first hit Gateway while it was still starting). Still open: the Sunday session expiry.
4. Once login works, check on the next day that the journal says `autorestart file found ... authentication will not be required`. That line proves weekly MFA works. `full authentication will be required` after the daily restart means MFA is still daily.

## Gateway probe

The container health check only tests that port 4001 accepts a connection. On 2026-12-19/20 `main` kept the socket open and answered `reqCurrentTime` while contract lookups and account summary timed out, and nobody noticed (no `disconnectedEvent`, IBC silent, container "healthy"). `deploy/probe-gateway.py` catches that state:

1. connects read-only with its own client id (96), so it also works while the farm is hung;
2. makes a **fresh** account summary request (the cached `managedAccounts()` / `accountSummaryAsync()` would pass on a dead Gateway) and requires values with an account id;
3. looks up `Index('SPX', 'CBOE')` (needs IB's servers, no market data subscription) and requires a `conId`.

Each step has its own timeout (default 20 s). A failure is retried (3 attempts, 20 s apart) before it is reported, so a slow reply during IB's nightly reset is not an outage. Output is one line: `OK port=4001 accounts=U... spx_conId=...` or `FAIL port=4001 <step>: <reason>`; the exit code is 0 or 1. It never restarts anything, because a container restart costs a 2FA approval (see "Open points").

```bash
.venv/bin/python deploy/probe-gateway.py --port 4001      # bot
.venv/bin/python deploy/probe-gateway.py --port 4002      # main
```

**Scheduling (systemd, per instance).** The unit is a template, the instance name is the port. Nothing is installed or started by default, and the timer has no `[Install]` section, so it never starts at boot or login.

```bash
mkdir -p ~/.config/systemd/user      # or ~/.local/share/systemd/user if the first is not writable
cp deploy/systemd/ib-gateway-probe@.* ~/.config/systemd/user/
# edit WorkingDirectory/ExecStart in the .service if the repository is not ~/trading-bot-farm-async
systemctl --user daemon-reload

# Test session: runs until you stop it, logout, reboot or WSL shutdown
systemctl --user start ib-gateway-probe@4001.timer
journalctl --user -u ib-gateway-probe@4001 -f
systemctl --user stop ib-gateway-probe@4001.timer          # end of the test
systemctl --user list-timers 'ib-gateway-probe@*'

# Target machine, once it works: make it permanent
mkdir -p ~/.config/systemd/user/ib-gateway-probe@.timer.d
printf '[Install]\nWantedBy=timers.target\n' > ~/.config/systemd/user/ib-gateway-probe@.timer.d/install.conf
systemctl --user daemon-reload
systemctl --user enable --now ib-gateway-probe@4001.timer
loginctl enable-linger "$USER"      # so user timers run without a login session
```

Tested 2026-12-20 on the dev machine: against logged-in `bot` it prints `OK port=4001 accounts=U... spx_conId=416904` in under a second; against a stopped Gateway it fails after 3 attempts (about 40 s) with exit 1. The timer ran by itself (30 s after start, then every 5 minutes). On 2026-12-21 against a paused container (`podman pause ib-gateway-main`) it failed at the `connect` step after 2 attempts with exit 1 (the frozen process does not answer the API handshake) and passed again after the container was restarted ([`docs/gateway_monitor.md`](gateway_monitor.md), section 4). Not exercised: a Gateway that accepts the connection but has lost IB's servers (the unit tests simulate it) and a real alert from the timer.

A failed run of the timer unit only puts `ib-gateway-probe@4001.service` into the `failed` state; nothing watches that. For alerting and the restart use the `gateway_monitor` bot below instead of the timer.

## Gateway monitor

The `gateway_monitor` bot ([`docs/gateway_monitor.md`](gateway_monitor.md), `bots/gateway_monitor/`) watches the Gateway while the farm runs. It sends Telegram messages for connection drops and reconnects, repeats the SPX contract lookup of the probe on the farm's own connection, and restarts the container when the Gateway stays half-dead. It needs no systemd unit of its own and no `OnFailure=`: it lives and dies with the farm, which is the intent.

1. Probe every `interval_seconds` (default 60) with a fresh `Index('SPX', 'CBOE')` lookup.
2. **First half-dead result:** Telegram message that the connection is half-dead and that the container is restarted if it stays so for `grace_seconds`.
3. A later probe passes: Telegram "recovered after N", nothing restarted.
4. **Still failing after `grace_seconds`** (default 300 = 5 min): Telegram "restarting the container now", then `restart_command` (`systemctl --user restart ib-gateway-<instance>.service` in the shipped configs). Empty `restart_command` = alert only.

If the connection is down, the monitor does nothing but send the disconnect message: the reconnect loop of `IBConnectionManager` owns that case (nightly restart, container restart, waiting for 2FA), and a restart there would only cost another 2FA prompt. The restart is a cold start: expect one 2FA approval on the phone (see "Open points").

Install: nothing beyond `config/<instance>/gateway_monitor.yaml`. The farm user must be able to run `restart_command` (`systemctl --user` works when the farm runs as the same user as the Quadlet units, as planned).

The probe script and timer above stay as a manual tool (for example after a laptop resume). The bot does not check the account summary: on the shared connection that request would clear the cache `account_service.py` reads, and the SPX lookup is the check that timed out in the half-dead state. Tested 2026-12-20 on `main` with a real forced half-dead state: `podman pause ib-gateway-main` at 17:03:47 (farm and monitor kept running). Half-dead detected 17:04:54 (SPX lookup unanswered, 2 tries, about 70 s after the pause), warning sent; "still half-dead" probes at 17:06:44 and 17:08:35 sent nothing more; at 17:10:25 (331 s: the last probe ran past the 300 s window) "restarting now" was sent and `systemctl --user restart ib-gateway-main.service` ran; the farm logged the disconnect; 2FA dialog 17:10:32, login completed 17:11:05, farm reconnected 17:11:12 (connect message; its first send hit "Connection reset by peer" and went out on the client's retry), probe passes again. All Telegram messages arrived. Pause/unpause is the repeatable way to force the state; short laptop sleeps (about 3 min) did not cause it.

## Weekly stop and start

Goal: the Gateways run all week, are stopped on purpose shortly before IB expires the session, and are started again on Sunday at noon with a Telegram warning that a 2FA approval is coming. In between, the connection is down but the farm keeps running and reconnects by itself.

| When | What | Unit |
|---|---|---|
| Sunday 00:30 `America/New_York` (06:30 Berlin; 05:30 for the few weeks when only the US is on summer time) | `systemctl --user stop ib-gateway-bot ib-gateway-main`, 30 min before IB's session expiry (about 01:00 ET) | `ib-gateway-weekly-stop.timer` |
| Sunday 12:00 `Europe/Berlin` | Telegram notice, then `deploy/start-gateways.sh main bot` (one at a time, 2 phone prompts), then a Telegram "done" or "FAILED" message | `ib-gateway-weekly-start.timer` |

Why this shape:

- **Between stop and start the API stays closed for about 5.5 hours.** From Monday to Saturday plus Sunday after 12:00 the Gateways are up, so account balance queries and analytic bots work over most of the weekend. The farm sees a normal disconnect (`gateway_monitor` sends "connection dropped") and retries 5 s doubling to 60 s.
- **The stop is a plain `systemctl stop`.** The Quadlet units have `Restart=always`, which does not restart after an explicit stop, so they stay down until the start unit runs. The stopped units show `failed` in `systemctl --user status` (Gateway exits with status 1 on SIGTERM); this is harmless. Orders working at IB (GTC protective orders) stay on IB's book. A stop **always** costs the next start a 2FA approval (`autorestart file not found`), which is the point: the weekly approval happens when you expect it.
- **The time zones are in the timers.** `OnCalendar=Sun 00:30 America/New_York` and `Sun 12:00 Europe/Berlin` are evaluated by systemd in those zones, so both DST changes are followed (check with `systemd-analyze calendar "Sun 00:30 America/New_York"`).
- **No `Persistent=`.** If the machine was off at the trigger, nothing fires late. Start by hand with `deploy/weekly-gateway-start.sh` (or `deploy/start-gateways.sh`).
- **The farm is not touched** by either unit. The first start of a farm while a Gateway is down also waits (see "Open points"). If you approve nothing, `start-gateways.sh` stops that instance after `LOGIN_TIMEOUT` (600 s), does not start the next one, and the Telegram message says "FAILED" with the command to start by hand.
- **Telegram:** `deploy/notify-telegram.py` loads `config/bot/.secret-config.yaml` like the farm (override with `NOTIFY_CONFIG=config/main`) and sends plain text. It never prints the credentials. A failed send is logged and does not stop the start.

Install (the repository copies keep `%h/trading-bot-farm-async` in the start service; adapt it when the repository is somewhere else, like `~/git/trading-bot-farm-async`):

```bash
mkdir -p ~/.config/systemd/user      # or ~/.local/share/systemd/user if the first is not writable
cp deploy/systemd/ib-gateway-weekly-* ~/.config/systemd/user/
# edit ExecStart in ib-gateway-weekly-start.service if the repository path differs
systemctl --user daemon-reload

# practice run, any time (stops and restarts both Gateways, needs 2 approvals):
systemctl --user start ib-gateway-weekly-stop.service
systemctl --user start --no-block ib-gateway-weekly-start.service
journalctl --user -u ib-gateway-weekly-start -f

# go live:
systemctl --user enable --now ib-gateway-weekly-stop.timer ib-gateway-weekly-start.timer
systemctl --user list-timers 'ib-gateway-weekly-*'
```

`enable --now` of a timer starts only the timer, not the service. With `loginctl enable-linger` (already needed above) the timers run without a login session. On a laptop or WSL2 the VM must be awake at both times: a sleeping machine misses them.

**Cold start with 2FA while the farm waits (tested 2026-12-21, `main`, dev machine):** `ib-gateway-main` was stopped, then the `main` farm was started (as a transient unit via `systemd-run --user`) at 09:56:19 with the Gateway down. All 5 bots started at once and the connection manager retried at 5, 10 and 20 s (`ConnectionRefusedError`). `deploy/start-gateways.sh main` started the container at 09:56:50 and the 2FA prompt was approved; the script saw the API open at 09:58:21 (91 s). The farm's attempts at 09:56:54 and 09:57:42 ended in `TimeoutError` instead of a refusal: Podman's port forwarder accepts the TCP connection while Gateway is not yet listening behind it. The next attempt at 09:58:42 (backoff at the 60 s cap) connected, `Synchronization complete` followed at 09:58:46, `gateway_monitor` and `dax_spread_monitor` logged `Connected to shared IBKR connection` and entered their monitoring loops, and the three `verify` bots ran to `completed successfully` (market data warnings are the known missing subscriptions). No traceback, no farm restart; `deploy/check-gateways.py` reported `OK` for both ports afterwards. Takeaway: once the Gateway is logged in the farm needs up to 60 s (the backoff cap) to connect. Not covered: the `bot` instance (strategy bots) and a cold start through the weekly start timer.

**Practice run, 2026-12-21 (Monday, dev machine, units installed in `~/.local/share/systemd/user`, timers not enabled):** a `main` farm (`trading_bot_farm.py --config config/main`, read-only) was started against a logged-in `main` Gateway. At 09:31:05 `ib-gateway-weekly-stop.service` stopped both containers in under a second; the farm logged `IBKR connection dropped` and kept running. At 09:31:53 `ib-gateway-weekly-start.service` ran: `main` logged in, then `bot`, both after one approval each (35 s in total), `deploy/check-gateways.py` reported `OK` for both ports, and the farm logged `IBKR connection established` at 09:32:24 without a restart. Telegram: the notifier reported success for both messages (no "not sent" in the journal); the messages themselves were not looked at on the phone by the agent. **Not covered:** the `bot` farm (only the `main` farm ran), the timers firing by themselves, a missed approval, and the real Sunday. A first attempt that started the farm with `nohup ... &` inside an agent tool call was killed when that call ended (no farm log of a disconnect), so it proved nothing; run the farm under systemd or a real terminal for such tests.

## Target Linux Machine Setup & Systemd Registration

This section covers the host setup and registration of all systemd units required on the target Linux production machine.

### Systemd Units Overview & Registration Checklist

All services and timers run as user units (`--user`). User lingering (`loginctl enable-linger $USER`) is required so they execute without an active login session.

| Component | Files | Install Destination | Action |
|---|---|---|---|
| **1. Gateway Quadlets** | `deploy/quadlet/ib-gateway-bot.container`<br>`deploy/quadlet/ib-gateway-main.container` | `~/.config/containers/systemd/` | `systemctl --user daemon-reload`<br>Generated as `ib-gateway-bot.service`, `ib-gateway-main.service` |
| **2. Gateway Probe** | `deploy/systemd/ib-gateway-probe@.service`<br>`deploy/systemd/ib-gateway-probe@.timer` | `~/.config/systemd/user/` | Optional standalone health check every 5 min (`ib-gateway-probe@4001.timer`, `ib-gateway-probe@4002.timer`) |
| **3. Weekly Stop/Start** | `deploy/systemd/ib-gateway-weekly-stop.{service,timer}`<br>`deploy/systemd/ib-gateway-weekly-start.{service,timer}` | `~/.config/systemd/user/` | `systemctl --user enable --now ib-gateway-weekly-stop.timer ib-gateway-weekly-start.timer` |
| **4. Trading Bot Farm** | `trading-bot-farm@.service` (template below) | `~/.config/systemd/user/` | `systemctl --user enable --now trading-bot-farm@bot.service`<br>`systemctl --user enable --now trading-bot-farm@main.service` |

### Setting Up the Farm Systemd Service

Create the unit template `~/.config/systemd/user/trading-bot-farm@.service`:

```ini
[Unit]
Description=Trading Bot Farm (%i)
After=network.target ib-gateway-%i.service
Wants=ib-gateway-%i.service

[Service]
Type=simple
WorkingDirectory=%h/git/trading-bot-farm-async
ExecStart=%h/git/trading-bot-farm-async/.venv/bin/python trading_bot_farm.py --config config/%i
Restart=on-failure
RestartSec=10
TimeoutStopSec=60
KillMode=mixed
KillSignal=SIGTERM

# Environment & limits
Environment=PYTHONUNBUFFERED=1
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=default.target
```

**Unit properties explained:**
- `WorkingDirectory`: Must be the repository root because `logs/<instance>/` and `data/` paths are relative to the working directory.
- `After=ib-gateway-%i.service`: Ensures the Gateway service is ordered before the farm at boot. The farm's connection manager automatically waits on a backoff loop if Gateway 2FA is pending.
- `Restart=on-failure`: Restarts the farm if Python exits with an error or unhandled exception.
- `TimeoutStopSec=60`: Gives the farm time to cancel tasks, save state, and keep protective bracket orders intact upon `systemctl stop`.

Register and enable:
```bash
mkdir -p ~/.config/systemd/user
cp <unit-definition> ~/.config/systemd/user/trading-bot-farm@.service
systemctl --user daemon-reload
systemctl --user enable trading-bot-farm@bot.service trading-bot-farm@main.service
```

### Host Environment & Secrets Setup

1. **User lingering:**
   ```bash
   loginctl enable-linger $USER
   ```
2. **File permissions:**
   Ensure farm secret files are only readable by the service user:
   ```bash
   chmod 600 config/bot/.secret-config.yaml config/main/.secret-config.yaml
   chmod 600 ~/.config/ib-gateway/*.env
   ```
3. **Time zone:**
   Ensure host and Python runtime have access to zoneinfo/tzdata (`pytz`/`tzdata` in `.venv`).

### Database Migration & Initial Import

When moving historical position and trade data to the target Linux host:

```bash
# On source machine: export database to compressed JSON
python db_tool.py export data/bot_positions.db bot_positions_export.json.gz

# On target Linux machine: validate with dry run first, then import
.venv/bin/python db_tool.py import data/bot_positions.db bot_positions_export.json.gz --dry-run
.venv/bin/python db_tool.py import data/bot_positions.db bot_positions_export.json.gz
```

### Operating Runbook

#### 1. First-Time System Startup
1. Start Gateway containers sequentially and approve 2FA:
   ```bash
   deploy/start-gateways.sh main bot
   ```
2. Verify connections:
   ```bash
   .venv/bin/python deploy/check-gateways.py
   ```
3. Start the farm instances:
   ```bash
   systemctl --user start trading-bot-farm@bot.service trading-bot-farm@main.service
   ```
4. Check farm logs:
   ```bash
   journalctl --user -u trading-bot-farm@bot -f
   ```

#### 2. Weekly Operating Routine
- Monday through Saturday: Daily auto-restarts happen automatically at `07:01 AM NY` inside the containers without requiring 2FA (`autorestart` file reused).
- Sunday 00:30 ET: `ib-gateway-weekly-stop.timer` stops the containers before IB session expiration.
- Sunday 12:00 Berlin: `ib-gateway-weekly-start.timer` sends a Telegram notification, executes `deploy/weekly-gateway-start.sh`, and starts containers sequentially.
- Approve the 2FA prompts on mobile (first prompt = `main`, second prompt = `bot`).
- The running farm instances automatically reconnect when the ports open.

#### 3. Image & Gateway Upgrades
- The Gateway image is pinned to `ghcr.io/gnzsnz/ib-gateway:10.50.1l`.
- To upgrade: pull new image tag, update `Image=` in `deploy/quadlet/*.container`, copy to `~/.config/containers/systemd/`, run `systemctl --user daemon-reload`, and restart instances with `deploy/start-gateways.sh`.
- *Note:* gnzsnz's image moves to `ibcontroller` on `master` from 2027-01-10 (breaking changes). Stay pinned to IBC tags until reviewing the migration documentation.

#### 4. Backup & Restore
- Back up `data/*.db` databases and mounted settings (`~/ib-gateway/*/settings`).
- Use `python db_tool.py export` for reproducible logical backups.

---

## Gateway Operational Considerations

- **Health check kill tolerance:** The Quadlet units use `HealthOnFailure=kill`. A health-check kill inside an active IB session costs one 2FA approval on the next cold start.
- **Settings files:** Stored in `~/ib-gateway/<instance>/settings` (`jts.ini`, `autorestart`, `launcher.log`). Do not edit while containers run.
- **Restart time:** `AUTO_RESTART_TIME` is `07:01 AM` in `America/New_York`.

### Container projects considered

Research from 2026-12-19. gnzsnz's image was pulled and started with dummy credentials under Podman 6.1.2; the others are from READMEs only.

| Project | Notes |
|---|---|
| [gnzsnz/ib-gateway-docker](https://github.com/gnzsnz/ib-gateway-docker) | Most used (1.3k stars), MIT, active. Gateway or TWS + IBC + Xvfb + socat relay. Env vars include `AUTO_RESTART_TIME`, `TWS_COLD_RESTART`, `TWOFA_TIMEOUT_ACTION`, `READ_ONLY_API`, `TWS_SETTINGS_PATH`, `*_FILE` secrets; optional VNC. README does not mention Podman. Its scripts are also a reference for a native Linux install. |
| [UnusualAlpha/ib-gateway-docker](https://github.com/UnusualAlpha/ib-gateway-docker) | Related lineage, smaller feature set. |
| [heshiming/ibga](https://github.com/heshiming/ibga) | Headless, claims daily restart handling and 2FA support; README is thin. |
| [code-hustler-ft3d/ibg-controller](https://github.com/code-hustler-ft3d/ibg-controller) | Not IBC: Python controller plus a Java agent. TOTP 2FA, adopts Gateway's own daily restart, `/health` endpoint. Created 2026-04, MIT, young. |
