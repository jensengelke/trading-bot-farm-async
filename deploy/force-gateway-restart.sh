#!/usr/bin/env bash
# Force a restart of one Gateway container (for example a half-dead one) and wait until it is
# logged in again, i.e. until you approved its 2FA prompt.
# Usage: deploy/force-gateway-restart.sh <bot|main|demo>
# Env:   LOGIN_TIMEOUT seconds to wait for the login (default 600)
#
# A running farm needs no stop: it reconnects by itself once the Gateway is back.
# "Logged in" = the Gateway API port is open INSIDE the container. Probing the published host
# port is wrong: Podman's port forwarder accepts connections even when nothing listens behind it.
set -uo pipefail

LOGIN_TIMEOUT="${LOGIN_TIMEOUT:-600}"
inst="${1:-}"
case "$inst" in
	bot | main | demo) ;;
	*) echo "usage: $0 <bot|main|demo>" >&2; exit 2 ;;
esac
unit="ib-gateway-${inst}.service"

api_open_in_container() {
	local port=4001	# live Gateway API port inside the container; the paper Gateway (demo) uses 4002
	[ "$1" = demo ] && port=4002
	podman exec "ib-gateway-$1" bash -c "timeout 2 bash -c 'exec 3<>/dev/tcp/127.0.0.1/$port'" 2>/dev/null
}

echo ">> restarting $unit. Approve the 2FA prompt on your phone when it arrives."
if ! systemctl --user restart "$unit"; then
	echo "!! $unit: restart failed. logs: journalctl --user -u $unit -n 50" >&2
	exit 1
fi

deadline=$((SECONDS + LOGIN_TIMEOUT))
until api_open_in_container "$inst"; do
	if [ "$SECONDS" -ge "$deadline" ]; then
		echo "!! $inst: not logged in after ${LOGIN_TIMEOUT}s (2FA not approved?)." >&2
		echo "   The container keeps running. logs: journalctl --user -u $unit -n 50" >&2
		exit 1
	fi
	sleep 5
done
echo ">> $inst: logged in, API open"
