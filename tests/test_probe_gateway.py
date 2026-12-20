"""Tests for deploy/probe-gateway.py (the file name has a hyphen, so it is loaded by path)."""
import asyncio
import importlib.util
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

_PATH = Path(__file__).resolve().parent.parent / "deploy" / "probe-gateway.py"
_spec = importlib.util.spec_from_file_location("probe_gateway", _PATH)
probe_gateway = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(probe_gateway)


class FakeIB:
    """Stands in for ib_async.IB. Behaviour is chosen per class attribute by each test."""

    instances = []
    connect_error = None
    summary_values = [SimpleNamespace(account="U1")]
    summary_hangs = False
    qualify_result = [SimpleNamespace(conId=416904)]
    qualify_hangs = False

    def __init__(self):
        self.wrapper = SimpleNamespace(acctSummary={})
        self.connected = False
        self.disconnected = False
        self.connect_kwargs = None
        FakeIB.instances.append(self)

    async def connectAsync(self, host, port, **kwargs):
        if FakeIB.connect_error:
            raise FakeIB.connect_error
        self.connected = True
        self.connect_kwargs = {"host": host, "port": port, **kwargs}

    def isConnected(self):
        return self.connected

    def disconnect(self):
        self.connected = False
        self.disconnected = True

    async def reqAccountSummaryAsync(self):
        if FakeIB.summary_hangs:
            await asyncio.Event().wait()  # never answers
        for i, v in enumerate(FakeIB.summary_values):
            self.wrapper.acctSummary[i] = v

    async def qualifyContractsAsync(self, *contracts):
        if FakeIB.qualify_hangs:
            await asyncio.Event().wait()  # never answers
        return FakeIB.qualify_result


class ProbeTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        FakeIB.instances = []
        FakeIB.connect_error = None
        FakeIB.summary_values = [SimpleNamespace(account="U1"), SimpleNamespace(account="U1")]
        FakeIB.summary_hangs = False
        FakeIB.qualify_result = [SimpleNamespace(conId=416904)]
        FakeIB.qualify_hangs = False
        patcher = patch.object(probe_gateway, "IB", FakeIB)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_healthy_gateway(self):
        result = await probe_gateway.probe_once("127.0.0.1", 4001, 96, 1)
        self.assertEqual(result, "ok accounts=U1 spx_conId=416904")
        ib = FakeIB.instances[0]
        self.assertTrue(ib.connect_kwargs["readonly"])
        self.assertEqual(ib.connect_kwargs["clientId"], 96)
        self.assertTrue(ib.disconnected)

    async def test_pseudo_account_all_is_not_an_account(self):
        FakeIB.summary_values = [SimpleNamespace(account="All"), SimpleNamespace(account="U1")]
        result = await probe_gateway.probe_once("127.0.0.1", 4001, 96, 1)
        self.assertEqual(result, "ok accounts=U1 spx_conId=416904")

        FakeIB.summary_values = [SimpleNamespace(account="All")]
        with self.assertRaisesRegex(probe_gateway.ProbeFailed, "no account id"):
            await probe_gateway.probe_once("127.0.0.1", 4001, 96, 1)

    async def test_cached_account_values_are_not_trusted(self):
        FakeIB.summary_values = []

        original = FakeIB.__init__

        def init_with_cache(self_):
            original(self_)
            self_.wrapper.acctSummary["stale"] = SimpleNamespace(account="U1")

        with patch.object(FakeIB, "__init__", init_with_cache):
            with self.assertRaisesRegex(probe_gateway.ProbeFailed, "no values"):
                await probe_gateway.probe_once("127.0.0.1", 4001, 96, 1)

    async def test_account_summary_timeout_fails(self):
        FakeIB.summary_hangs = True
        with self.assertRaisesRegex(probe_gateway.ProbeFailed, "account summary: no answer within 0.2s"):
            await probe_gateway.probe_once("127.0.0.1", 4001, 96, 0.2)
        self.assertTrue(FakeIB.instances[0].disconnected)

    async def test_half_dead_gateway_contract_lookup_timeout_fails(self):
        # The state seen on live-read: socket open, account answered, contract lookup silent.
        FakeIB.qualify_hangs = True
        with self.assertRaisesRegex(probe_gateway.ProbeFailed, "contract lookup SPX: no answer"):
            await probe_gateway.probe_once("127.0.0.1", 4001, 96, 0.2)
        self.assertTrue(FakeIB.instances[0].disconnected)

    async def test_unresolved_contract_fails(self):
        FakeIB.qualify_result = [None]
        with self.assertRaisesRegex(probe_gateway.ProbeFailed, "no contract returned"):
            await probe_gateway.probe_once("127.0.0.1", 4001, 96, 1)

    async def test_connect_failure_fails(self):
        FakeIB.connect_error = ConnectionRefusedError("refused")
        with self.assertRaisesRegex(probe_gateway.ProbeFailed, "connect: ConnectionRefusedError"):
            await probe_gateway.probe_once("127.0.0.1", 4001, 96, 1)

    async def test_retry_recovers_after_transient_failure(self):
        FakeIB.qualify_hangs = True
        calls = []
        real_sleep = asyncio.sleep

        async def flip_and_sleep(delay):
            calls.append(delay)
            FakeIB.qualify_hangs = False  # Gateway came back during the pause
            await real_sleep(0)

        with patch.object(probe_gateway.asyncio, "sleep", flip_and_sleep):
            result = await probe_gateway.probe("127.0.0.1", 4001, 96, 0.2, attempts=3, retry_delay=7)
        self.assertIn("ok", result)
        self.assertEqual(calls, [7])
        self.assertEqual(len(FakeIB.instances), 2)

    async def test_gives_up_after_all_attempts(self):
        FakeIB.qualify_hangs = True

        async def no_sleep(delay):
            return None

        with patch.object(probe_gateway.asyncio, "sleep", no_sleep):
            with self.assertRaisesRegex(probe_gateway.ProbeFailed, "contract lookup SPX"):
                await probe_gateway.probe("127.0.0.1", 4001, 96, 0.2, attempts=2, retry_delay=0)
        self.assertEqual(len(FakeIB.instances), 2)


class MainTest(unittest.TestCase):
    def test_exit_codes_and_output(self):
        with patch.object(probe_gateway, "probe", new=lambda *a: _done("ok accounts=U1 spx_conId=1")):
            with patch("builtins.print") as printed:
                self.assertEqual(probe_gateway.main(["--port", "4002"]), 0)
        printed.assert_called_with("OK port=4002 accounts=U1 spx_conId=1")

        failing = patch.object(probe_gateway, "probe", new=lambda *a: _fail("connect: boom"))
        with failing, patch("builtins.print") as printed:
            self.assertEqual(probe_gateway.main([]), 1)
        printed.assert_called_with("FAIL port=4001 connect: boom")

    def test_zero_attempts_is_a_usage_error(self):
        with self.assertRaises(SystemExit) as ctx:
            probe_gateway.main(["--attempts", "0"])
        self.assertEqual(ctx.exception.code, 2)


async def _done(value):
    return value


async def _fail(message):
    raise probe_gateway.ProbeFailed(message)


if __name__ == "__main__":
    unittest.main()
