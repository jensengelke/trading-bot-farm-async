#!/usr/bin/env bash
# Weekly Gateway start (Sunday noon, Europe/Berlin): announce the 2FA prompts on Telegram, then
# start the Gateway containers one at a time and wait for each login (deploy/start-gateways.sh).
# The farm is not touched: it reconnects by itself once a Gateway accepts connections.
# Usage: deploy/weekly-gateway-start.sh [instance ...]   (default: live-read live)
# Env:   LOGIN_TIMEOUT seconds to wait per instance (default 600, see start-gateways.sh)
#        NOTIFY_CONFIG instance directory whose Telegram credentials are used (default config/live)
set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root="$(dirname "$here")"
py="$root/.venv/bin/python"
[ -x "$py" ] || py=python3
export LOGIN_TIMEOUT="${LOGIN_TIMEOUT:-600}"

instances=("$@")
[ ${#instances[@]} -eq 0 ] && instances=(live-read live)

notify() {
	"$py" "$here/notify-telegram.py" --config "${NOTIFY_CONFIG:-config/live}" "$1" ||
		echo "!! Telegram message not sent" >&2
}

order="${instances[*]}"
notify "IB Gateway weekly start: 2FA needed. Starting ${order// /, then } now, one after the other: ${#instances[@]} prompt(s) on IBKR Mobile, approve each as it arrives. An instance that is not logged in after ${LOGIN_TIMEOUT} s is stopped and the rest is not started. The farm reconnects by itself."

if "$here/start-gateways.sh" "${instances[@]}"; then
	notify "IB Gateway weekly start done: ${order// /, } logged in. The farm reconnects by itself."
else
	notify "IB Gateway weekly start FAILED: not every Gateway logged in (${order// /, }). Check: journalctl --user -u ib-gateway-<instance>. Start by hand: deploy/start-gateways.sh ${order}"
	exit 1
fi
