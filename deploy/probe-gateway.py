#!/usr/bin/env python3
"""Probe that an IB Gateway really works, not only that its port is open.

Exit code 0 = healthy, 1 = failed, 2 = bad usage. One line on stdout, details on stderr.

Why: a Gateway can lose its session with IB while the local API socket stays open. The container
health check (TCP connect) and IBC do not notice. In that state `reqCurrentTime` still answers
(the Gateway itself replies), but anything that needs IB's servers times out. So the probe does:

  1. connect (read-only, own client id)                  -> API socket and handshake
  2. fresh account summary request                       -> account data from IB, never from cache
  3. fresh contract lookup (Index SPX on CBOE)           -> needs IB's servers, no market data subscription

`managedAccounts()` and `accountSummaryAsync()` are NOT used for the check: ib_async answers them
from a local cache once filled, so they would pass on a dead Gateway. The probe is a short-lived
process with its own client id, so it also works when the farm itself is hung.

Usage:
  deploy/probe-gateway.py [--port 4001] [--host 127.0.0.1] [--client-id 96] [--timeout 20]
                          [--attempts 3] [--retry-delay 20]

Failures are retried (--attempts) because IB resets servers nightly and a single slow reply is not
an outage. The probe never restarts anything: a container restart costs a 2FA approval, so the
decision to restart stays with the operator (see docs/linux-containers.md).
"""
import argparse
import asyncio
import sys
from typing import Optional

from ib_async import IB, Index, StartupFetchNONE

# Client id 99 is check-gateways.py, 98/97 were used for manual tests, 1 is the farm.
DEFAULT_CLIENT_ID = 96


class ProbeFailed(Exception):
    """A probe step failed; the message names the step."""


async def _step(name: str, awaitable, timeout: float):
    try:
        return await asyncio.wait_for(awaitable, timeout)
    except asyncio.TimeoutError:
        raise ProbeFailed(f"{name}: no answer within {timeout:g}s") from None
    except ProbeFailed:
        raise
    except Exception as e:  # noqa: BLE001 - report any failure as a probe failure
        raise ProbeFailed(f"{name}: {type(e).__name__}: {e}") from None


async def probe_once(host: str, port: int, client_id: int, timeout: float) -> str:
    """Run the three checks once. Returns a short success summary, raises ProbeFailed."""
    ib = IB()
    try:
        # fetchFields=NONE: skip the startup sync (positions, orders, account updates). Those
        # are slow and a timeout there would only log, not fail; the explicit steps below decide.
        await _step(
            "connect",
            ib.connectAsync(host, port, clientId=client_id, timeout=timeout,
                            readonly=True, fetchFields=StartupFetchNONE),
            timeout + 5,
        )

        # Fresh request: clear what may be cached from the connect so the answer must come from IB.
        ib.wrapper.acctSummary.clear()
        await _step("account summary", ib.reqAccountSummaryAsync(), timeout)
        values = list(ib.wrapper.acctSummary.values())
        if not values:
            raise ProbeFailed("account summary: answered, but with no values")
        # IB also reports a pseudo account "All" (the summary group); it is not an account id.
        accounts = sorted({v.account for v in values if v.account and v.account != "All"})
        if not accounts:
            raise ProbeFailed("account summary: values carry no account id")

        contracts = await _step(
            "contract lookup SPX",
            ib.qualifyContractsAsync(Index("SPX", "CBOE")),
            timeout,
        )
        if not contracts or contracts[0] is None or not contracts[0].conId:
            raise ProbeFailed("contract lookup SPX: no contract returned")

        return f"ok accounts={','.join(accounts)} spx_conId={contracts[0].conId}"
    finally:
        if ib.isConnected():
            ib.disconnect()


async def probe(host: str, port: int, client_id: int, timeout: float,
                attempts: int, retry_delay: float) -> str:
    """Retry probe_once; raise ProbeFailed with the last failure if all attempts fail."""
    last: Optional[ProbeFailed] = None
    for attempt in range(1, attempts + 1):
        try:
            return await probe_once(host, port, client_id, timeout)
        except ProbeFailed as e:
            last = e
            print(f"attempt {attempt}/{attempts} failed: {e}", file=sys.stderr)
            if attempt < attempts:
                await asyncio.sleep(retry_delay)
    assert last is not None
    raise last


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Probe an IB Gateway (connect, account summary, SPX lookup).")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=4001, help="4001 live, 4002 live-read (default 4001)")
    p.add_argument("--client-id", type=int, default=DEFAULT_CLIENT_ID)
    p.add_argument("--timeout", type=float, default=20.0, help="seconds per step (default 20)")
    p.add_argument("--attempts", type=int, default=3, help="tries before reporting failure (default 3)")
    p.add_argument("--retry-delay", type=float, default=20.0, help="seconds between tries (default 20)")
    args = p.parse_args(argv)
    if args.attempts < 1:
        p.error("--attempts must be at least 1")

    try:
        summary = asyncio.run(probe(args.host, args.port, args.client_id,
                                    args.timeout, args.attempts, args.retry_delay))
    except ProbeFailed as e:
        print(f"FAIL port={args.port} {e}")
        return 1
    print(f"OK port={args.port} {summary.removeprefix('ok ')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
