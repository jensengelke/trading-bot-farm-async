#!/usr/bin/env bash
# Start the Gateway containers one at a time. The next one starts only after the previous
# one is logged in, i.e. after you approved its 2FA prompt.
# Usage: deploy/start-gateways.sh [instance ...]   (default: main bot; "demo" = paper, not in the default)
# Env:   LOGIN_TIMEOUT seconds to wait per instance (default 600)
#
# "Logged in" = the Gateway API port is open INSIDE the container. Probing the published host
# port is wrong: Podman's port forwarder accepts connections even when nothing listens behind it.
set -uo pipefail

LOGIN_TIMEOUT="${LOGIN_TIMEOUT:-600}"
instances=("$@")
[ ${#instances[@]} -eq 0 ] && instances=(main bot)

api_open_in_container() {
	local port=4001	# live Gateway API port inside the container; the paper Gateway (demo) uses 4002
	[ "$1" = demo ] && port=4002
	podman exec "ib-gateway-$1" bash -c "timeout 2 bash -c 'exec 3<>/dev/tcp/127.0.0.1/$port'" 2>/dev/null
}

for inst in "${instances[@]}"; do
	case "$inst" in bot | main | demo) ;; *) echo "unknown instance: $inst" >&2; exit 2 ;; esac
	unit="ib-gateway-${inst}.service"
	echo ">> starting $unit. Approve the 2FA prompt on your phone when it arrives."
	systemctl --user start --no-block "$unit"
	deadline=$((SECONDS + LOGIN_TIMEOUT))
	until api_open_in_container "$inst"; do
		if [ "$SECONDS" -ge "$deadline" ]; then
			echo "!! $inst: not logged in after ${LOGIN_TIMEOUT}s. Stopping it, not starting further instances." >&2
			echo "   logs: journalctl --user -u $unit -n 50" >&2
			systemctl --user stop "$unit"
			exit 1
		fi
		sleep 5
	done
	echo ">> $inst: logged in, API open"
done
echo ">> all requested gateways are up"
