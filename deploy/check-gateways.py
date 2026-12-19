#!/usr/bin/env python3
"""Check that the Gateway containers accept API connections from the host.

Usage: .venv/bin/python deploy/check-gateways.py [live=4001] [live-read=4002] ...
Uses client id 99 so it does not clash with the farm (client id 1). Prints the account ids
the Gateway reports (managed accounts), so do not paste the output into public places.
"""
import sys

from ib_async import IB

DEFAULTS = ["live=4001", "live-read=4002"]


def check(name: str, port: int) -> bool:
    ib = IB()
    try:
        ib.connect("127.0.0.1", port, clientId=99, timeout=15, readonly=True)
        accounts = ib.managedAccounts()
        print(f"OK    {name:10} port {port}: connected, server version {ib.client.serverVersion()}, "
              f"account(s): {', '.join(accounts) if accounts else 'none reported'}")
        return True
    except Exception as e:  # noqa: BLE001 - report any failure, this is a diagnostic
        print(f"FAIL  {name:10} port {port}: {type(e).__name__}: {e}")
        return False
    finally:
        if ib.isConnected():
            ib.disconnect()


if __name__ == "__main__":
    targets = sys.argv[1:] or DEFAULTS
    results = [check(n, int(p)) for n, p in (t.split("=") for t in targets)]
    sys.exit(0 if all(results) else 1)
