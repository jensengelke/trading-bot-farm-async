"""Tests for the gateway_monitor bot."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from pydantic import ValidationError

from bots.gateway_monitor.bot import Bot
from bots.gateway_monitor.config import GatewayMonitorConfig
from bots.gateway_monitor import formatters

_patchers = []


def setUpModule():
    # @trace_all_methods asks for the bot logger on every public call; logging is not initialised in tests.
    for target in ("framework.bot_base.get_bot_logger", "framework.decorators.get_bot_logger"):
        p = patch(target, return_value=MagicMock())
        p.start()
        _patchers.append(p)


def tearDownModule():
    for p in _patchers:
        p.stop()


CREDS = {"telegram.connections.default": {"token": "123:ABC", "chat_id": "456"}}
RESTART = "systemctl --user restart ib-gateway-live.service"


def make_bot(**overrides):
    cfg = {"type": "gateway_monitor", "name": "IB Gateway live", "grace_seconds": 300,
           "restart_command": RESTART}
    cfg.update(overrides)
    sys_config = MagicMock()
    sys_config.get.side_effect = lambda k, d=None: {
        **CREDS,
        "connection.host": "127.0.0.1",
        "connection.port": 4001,
        "connection.selected_account": "U1",
    }.get(k, d)
    bot = Bot("gateway_monitor", cfg, sys_config, MagicMock())
    bot.telegram_client.send_message = AsyncMock(return_value=True)
    bot.ib = MagicMock()
    bot.ib.isConnected.return_value = True
    bot.ib.qualifyContractsAsync = AsyncMock(return_value=[SimpleNamespace(conId=416904)])
    bot._retry_delay = 0
    bot.now = 1000.0
    bot._clock = lambda: bot.now
    bot._restart = AsyncMock()
    return bot


def texts(bot):
    return [c.args[0] for c in bot.telegram_client.send_message.await_args_list]


async def hang(*args, **kwargs):
    await asyncio.Event().wait()


class ConfigTest(unittest.TestCase):
    def test_defaults(self):
        cfg = GatewayMonitorConfig(type="gateway_monitor")
        self.assertEqual(cfg.grace_seconds, 300)
        self.assertEqual(cfg.interval_seconds, 60)
        self.assertTrue(cfg.notify_on_connection)
        self.assertIsNone(cfg.restart_command)

    def test_rejects_unknown_and_invalid_values(self):
        for bad in ({"grace_seconds": -1}, {"interval_seconds": 0}, {"probe_timeout_seconds": 0},
                    {"typo": 1}):
            with self.assertRaises(ValidationError):
                GatewayMonitorConfig(type="gateway_monitor", **bad)


class ProbeTest(unittest.IsolatedAsyncioTestCase):
    async def test_healthy_is_silent(self):
        bot = make_bot()
        await bot.check()
        self.assertEqual(texts(bot), [])
        bot._restart.assert_not_awaited()

    async def test_spx_lookup_is_a_plain_index_contract(self):
        bot = make_bot()
        await bot.check()
        contract = bot.ib.qualifyContractsAsync.await_args.args[0]
        self.assertEqual((contract.symbol, contract.secType, contract.exchange), ("SPX", "IND", "CBOE"))

    async def test_lookup_timeout_is_half_dead(self):
        bot = make_bot(probe_timeout_seconds=0.05)
        bot.ib.qualifyContractsAsync = hang
        await bot.check()
        self.assertEqual(len(texts(bot)), 1)
        self.assertIn("half-dead", texts(bot)[0])
        self.assertIn("no answer within 0.05s", texts(bot)[0])
        self.assertIsNotNone(bot.failing_since)

    async def test_unresolved_contract_is_half_dead(self):
        bot = make_bot()
        bot.ib.qualifyContractsAsync = AsyncMock(return_value=[None])
        await bot.check()
        self.assertIn("no contract returned", texts(bot)[0])

    async def test_probe_retries_before_reporting(self):
        bot = make_bot(probe_timeout_seconds=0.05)
        calls = []

        async def flaky(*a, **k):
            calls.append(1)
            if len(calls) == 1:
                await asyncio.Event().wait()
            return [SimpleNamespace(conId=1)]

        bot.ib.qualifyContractsAsync = flaky
        await bot.check()
        self.assertEqual(len(calls), 2)
        self.assertEqual(texts(bot), [])
        self.assertIsNone(bot.failing_since)

    async def test_not_connected_is_ignored(self):
        bot = make_bot()
        bot.ib.isConnected.return_value = False
        bot.failing_since = 900.0
        await bot.check()
        self.assertEqual(texts(bot), [])
        self.assertIsNone(bot.failing_since)
        bot.ib.qualifyContractsAsync.assert_not_called()

    async def test_drop_during_lookup_is_not_half_dead(self):
        bot = make_bot()

        async def drop(*a, **k):
            bot.ib.isConnected.return_value = False
            raise RuntimeError("Peer closed connection")

        bot.ib.qualifyContractsAsync = drop
        await bot.check()
        self.assertEqual(texts(bot), [])
        self.assertIsNone(bot.failing_since)


class StateMachineTest(unittest.IsolatedAsyncioTestCase):
    async def fail(self, bot):
        bot.ib.qualifyContractsAsync = AsyncMock(return_value=[None])
        await bot.check()

    async def test_first_failure_warns_with_window_and_does_not_restart(self):
        bot = make_bot()
        await self.fail(bot)
        self.assertEqual(len(texts(bot)), 1)
        self.assertIn("half-dead", texts(bot)[0])
        self.assertIn("5 min", texts(bot)[0])
        self.assertIn("restarted automatically", texts(bot)[0])
        bot._restart.assert_not_awaited()

    async def test_restarts_after_grace_with_one_warning(self):
        bot = make_bot()
        await self.fail(bot)
        bot.now += 120
        await self.fail(bot)
        bot.now += 179
        await self.fail(bot)
        self.assertEqual(len(texts(bot)), 1)
        bot._restart.assert_not_awaited()

        bot.now += 1  # 300 s after the first failure
        await self.fail(bot)
        bot._restart.assert_awaited_once()
        self.assertEqual(len(texts(bot)), 2)
        self.assertIn("Restarting the container now", texts(bot)[1])

    async def test_telegram_message_goes_out_before_the_restart(self):
        bot = make_bot()
        order = []
        bot.telegram_client.send_message = AsyncMock(side_effect=lambda t: order.append("msg") or True)
        bot._restart = AsyncMock(side_effect=lambda: order.append("restart"))
        await self.fail(bot)
        bot.now += 300
        await self.fail(bot)
        self.assertEqual(order, ["msg", "msg", "restart"])

    async def test_new_window_after_restart(self):
        bot = make_bot()
        await self.fail(bot)
        bot.now += 300
        await self.fail(bot)
        self.assertIsNone(bot.failing_since)
        bot.now += 60
        await self.fail(bot)
        self.assertEqual(len(texts(bot)), 3)
        bot._restart.assert_awaited_once()

    async def test_recovery_inside_grace_cancels_restart(self):
        bot = make_bot()
        await self.fail(bot)
        bot.now += 100
        bot.ib.qualifyContractsAsync = AsyncMock(return_value=[SimpleNamespace(conId=1)])
        await bot.check()
        self.assertEqual(len(texts(bot)), 2)
        self.assertIn("recovered", texts(bot)[1])
        self.assertIn("after 100 s", texts(bot)[1])
        bot.now += 400
        await self.fail(bot)
        bot._restart.assert_not_awaited()

    async def test_disconnect_during_window_resets_it(self):
        bot = make_bot()
        await self.fail(bot)
        bot.now += 200
        bot.ib.isConnected.return_value = False
        await bot.check()
        bot.ib.isConnected.return_value = True
        bot.now += 200
        await self.fail(bot)
        bot._restart.assert_not_awaited()

    async def test_zero_grace_restarts_on_first_failure(self):
        bot = make_bot(grace_seconds=0)
        await self.fail(bot)
        bot._restart.assert_awaited_once()
        self.assertEqual(len(texts(bot)), 2)

    async def test_restart_failure_is_reported_and_monitoring_continues(self):
        bot = make_bot()
        bot._restart = AsyncMock(side_effect=RuntimeError("exited 5: Unit not found"))
        await self.fail(bot)
        bot.now += 300
        await self.fail(bot)
        self.assertIn("restart FAILED", texts(bot)[-1])
        self.assertIn("Unit not found", texts(bot)[-1])
        self.assertIsNone(bot.failing_since)

    async def test_without_restart_command_it_only_alerts(self):
        bot = make_bot(restart_command=None)
        await self.fail(bot)
        self.assertIn("No restart_command", texts(bot)[0])
        bot.now += 300
        await self.fail(bot)
        self.assertEqual(len(texts(bot)), 2)
        self.assertIn("restart the container by hand", texts(bot)[1])

    async def test_next_delay_lands_on_the_deadline(self):
        bot = make_bot()
        self.assertEqual(bot._next_delay(), 60)
        bot.failing_since = bot.now - 250
        self.assertEqual(bot._next_delay(), 50)
        bot.failing_since = bot.now - 10
        self.assertEqual(bot._next_delay(), 60)

    async def test_html_in_reason_is_escaped(self):
        bot = make_bot()
        bot.ib.qualifyContractsAsync = AsyncMock(side_effect=RuntimeError("<b>boom</b> & co"))
        await bot.check()
        self.assertIn("&lt;b&gt;boom&lt;/b&gt; &amp; co", texts(bot)[0])

    async def test_probe_error_does_not_end_the_loop(self):
        bot = make_bot(interval_seconds=0.01)
        bot.ib_connection_manager.connect = AsyncMock(return_value=bot.ib)
        bot.ib.connectedEvent = MagicMock()
        bot.ib.disconnectedEvent = MagicMock()
        calls = []

        async def boom():
            calls.append(1)
            raise RuntimeError("unexpected")

        bot.check = boom
        task = asyncio.create_task(bot.start())
        await asyncio.sleep(0.1)
        await bot.stop()
        task.cancel()
        self.assertGreater(len(calls), 1)


class ConnectionEventsTest(unittest.IsolatedAsyncioTestCase):
    async def test_disconnect_and_connect_send_messages(self):
        bot = make_bot()
        bot._running = True
        bot._on_disconnected()
        bot._on_connected()
        await asyncio.wait(set(bot._tasks), timeout=1)
        sent = texts(bot)
        self.assertEqual(len(sent), 2)
        self.assertIn("IBKR Disconnected", sent[0])
        self.assertIn("127.0.0.1:4001", sent[0])
        self.assertIn("IBKR Connected", sent[1])

    async def test_disconnect_resets_the_window(self):
        bot = make_bot()
        bot._running = True
        bot.failing_since = 900.0
        bot._on_disconnected()
        self.assertIsNone(bot.failing_since)
        await asyncio.wait(set(bot._tasks), timeout=1)

    async def test_notify_on_connection_false_is_silent(self):
        bot = make_bot(notify_on_connection=False)
        bot._running = True
        bot._on_disconnected()
        bot._on_connected()
        self.assertEqual(bot._tasks, set())
        self.assertEqual(texts(bot), [])

    async def test_events_ignored_when_not_running(self):
        bot = make_bot()
        bot._on_disconnected()
        self.assertEqual(bot._tasks, set())

    async def test_start_registers_events_and_stop_removes_them(self):
        bot = make_bot(interval_seconds=0.01)
        bot.ib_connection_manager.connect = AsyncMock(return_value=bot.ib)
        bot.ib.connectedEvent = MagicMock()
        bot.ib.disconnectedEvent = MagicMock()
        task = asyncio.create_task(bot.start())
        await asyncio.sleep(0.05)
        self.assertTrue(bot._events_registered)
        await bot.stop()
        task.cancel()
        self.assertFalse(bot._events_registered)
        self.assertIn("Gateway monitor started", texts(bot)[0])

    async def test_waiting_for_gateway_message_during_the_first_connect(self):
        bot = make_bot(interval_seconds=0.01)
        bot.ib.connectedEvent = MagicMock()
        bot.ib.disconnectedEvent = MagicMock()
        registered = []
        bot.ib_connection_manager.add_waiting_listener = registered.append

        async def slow_connect(*args):
            registered[0](125.0, 4, "ConnectionRefusedError('2FA <pending>')")
            await asyncio.sleep(0.01)
            return bot.ib

        bot.ib_connection_manager.connect = slow_connect
        task = asyncio.create_task(bot.start())
        await asyncio.sleep(0.1)
        await bot.stop()
        task.cancel()

        waiting = [t for t in texts(bot) if "waiting for the Gateway" in t]
        self.assertEqual(len(waiting), 1)
        self.assertIn("125 s", waiting[0])
        self.assertIn("127.0.0.1:4001", waiting[0])
        self.assertIn("&lt;pending&gt;", waiting[0])
        bot.ib_connection_manager.remove_waiting_listener.assert_called()

    async def test_waiting_message_respects_notify_on_connection(self):
        bot = make_bot(notify_on_connection=False)
        bot._running = True
        bot._on_waiting_for_gateway(125.0, 4, "x")
        self.assertEqual(bot._tasks, set())


class RestartTest(unittest.IsolatedAsyncioTestCase):
    async def test_runs_the_configured_command_without_a_shell(self):
        bot = make_bot()
        del bot._restart  # use the real method
        seen = {}

        class Proc:
            returncode = 0

            async def communicate(self):
                return b"", b""

        async def fake_exec(*args, **kwargs):
            seen["args"] = args
            return Proc()

        with patch("bots.gateway_monitor.bot.asyncio.create_subprocess_exec", fake_exec):
            await bot._restart()
        self.assertEqual(seen["args"], ("systemctl", "--user", "restart", "ib-gateway-live.service"))

    async def test_nonzero_exit_raises_with_stderr(self):
        bot = make_bot()
        del bot._restart

        class Proc:
            returncode = 5

            async def communicate(self):
                return b"", b"Unit not found.\n"

        async def fake_exec(*args, **kwargs):
            return Proc()

        with patch("bots.gateway_monitor.bot.asyncio.create_subprocess_exec", fake_exec):
            with self.assertRaisesRegex(RuntimeError, "exited 5: Unit not found"):
                await bot._restart()

    async def test_missing_command_is_reported_not_raised_out_of_check(self):
        bot = make_bot(restart_command="no-such-program-xyz --now")
        del bot._restart
        bot.ib.qualifyContractsAsync = AsyncMock(return_value=[None])
        await bot.check()
        bot.now += 300
        await bot.check()
        self.assertIn("restart FAILED", texts(bot)[-1])


class FormatterTest(unittest.TestCase):
    def test_format_duration(self):
        self.assertEqual(formatters.format_duration(300), "5 min")
        self.assertEqual(formatters.format_duration(90), "90 s")
        self.assertEqual(formatters.format_duration(45), "45 s")

    def test_format_waiting_for_gateway(self):
        text = formatters.format_waiting_for_gateway("IB <live>", 120, "127.0.0.1", 4001, "refused")
        self.assertIn("IB &lt;live&gt;", text)
        self.assertIn("127.0.0.1:4001", text)
        self.assertIn("2 min", text)
        self.assertIn("2FA", text)


if __name__ == "__main__":
    unittest.main()
