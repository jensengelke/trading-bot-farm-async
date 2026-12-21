import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock, patch
from eventkit import Event
from framework.ib_connection import IBConnectionManager, get_ib_connection_manager
from framework.logging_config import initialize_logging, get_logging_config


class TestIBConnectionManager(unittest.IsolatedAsyncioTestCase):
    """Test IBConnectionManager connection lifecycle, reuse, and error dispatching."""

    @classmethod
    def setUpClass(cls):
        initialize_logging("test_ib_connection")

    @classmethod
    def tearDownClass(cls):
        cfg = get_logging_config()
        if cfg:
            cfg.shutdown()

    def setUp(self):
        self.mgr = IBConnectionManager()

    @patch("framework.ib_connection.IB")
    async def test_connect_success(self, mock_ib_class):
        mock_ib = MagicMock()
        mock_ib.connectAsync = AsyncMock()
        mock_ib.isConnected.return_value = True
        mock_ib_class.return_value = mock_ib

        ib = await self.mgr.connect("127.0.0.1", 4001, 1)

        self.assertIs(ib, mock_ib)
        mock_ib.connectAsync.assert_awaited_once_with("127.0.0.1", 4001, clientId=1)
        self.assertTrue(self.mgr.is_connected())
        self.assertIs(self.mgr.get_connection(), mock_ib)

    @patch("framework.ib_connection.IB")
    async def test_connect_reuse_existing(self, mock_ib_class):
        mock_ib = MagicMock()
        mock_ib.connectAsync = AsyncMock()
        mock_ib.isConnected.return_value = True
        mock_ib_class.return_value = mock_ib

        ib1 = await self.mgr.connect("127.0.0.1", 4001, 1)
        ib2 = await self.mgr.connect("127.0.0.1", 4001, 1)

        self.assertIs(ib1, ib2)
        mock_ib.connectAsync.assert_awaited_once()

    @patch("framework.ib_connection.IB")
    async def test_first_connect_retries_until_gateway_is_up(self, mock_ib_class):
        mock_ib = MagicMock()
        mock_ib.connectAsync = AsyncMock(
            side_effect=[ConnectionRefusedError("down"), TimeoutError("2FA pending"), None]
        )
        mock_ib.disconnectedEvent = Event()
        mock_ib.isConnected.return_value = True
        mock_ib_class.return_value = mock_ib
        mgr = IBConnectionManager(reconnect_initial_delay=0.01, reconnect_max_delay=0.02)

        ib = await mgr.connect("127.0.0.1", 4001, 1)

        self.assertIs(ib, mock_ib)
        self.assertEqual(mock_ib.connectAsync.await_count, 3)  # 2 failures + success
        mock_ib_class.assert_called_once()  # one IB object for all attempts
        self.assertTrue(mgr.is_connected())
        self.assertEqual(len(mock_ib.disconnectedEvent), 1)  # reconnect loop armed after the success

    @patch("framework.ib_connection.IB")
    async def test_first_connect_backoff_doubles_up_to_the_cap(self, mock_ib_class):
        mock_ib = MagicMock()
        mock_ib.connectAsync = AsyncMock(side_effect=[OSError("down")] * 4 + [None])
        mock_ib.isConnected.return_value = True
        mock_ib_class.return_value = mock_ib
        mgr = IBConnectionManager(reconnect_initial_delay=5, reconnect_max_delay=12)

        with patch("framework.ib_connection.asyncio.sleep", new=AsyncMock()) as sleep:
            await mgr.connect("127.0.0.1", 4001, 1)

        self.assertEqual([c.args[0] for c in sleep.await_args_list], [5, 10, 12, 12])

    @patch("framework.ib_connection.IB")
    async def test_concurrent_first_connects_share_one_attempt_loop(self, mock_ib_class):
        mock_ib = MagicMock()
        mock_ib.connectAsync = AsyncMock(side_effect=[OSError("down"), None])
        mock_ib.isConnected.return_value = True
        mock_ib_class.return_value = mock_ib
        mgr = IBConnectionManager(reconnect_initial_delay=0.01)

        ibs = await asyncio.gather(*(mgr.connect("127.0.0.1", 4001, 1) for _ in range(3)))

        self.assertTrue(all(ib is mock_ib for ib in ibs))
        self.assertEqual(mock_ib.connectAsync.await_count, 2)  # not 3 loops of attempts

    @patch("framework.ib_connection.IB")
    async def test_cancelling_the_first_connect_ends_the_wait_and_resets_state(self, mock_ib_class):
        mock_ib = MagicMock()
        mock_ib.connectAsync = AsyncMock(side_effect=ConnectionRefusedError("down"))
        mock_ib_class.return_value = mock_ib
        mgr = IBConnectionManager(reconnect_initial_delay=10)

        task = asyncio.create_task(mgr.connect("127.0.0.1", 4001, 1))
        await asyncio.sleep(0.05)  # first attempt failed, now sleeping before the retry
        self.assertFalse(task.done())
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task

        self.assertFalse(mgr.is_connected())
        self.assertIsNone(mgr.get_connection())
        # the lock was released: a later connect starts from scratch
        mock_ib.connectAsync = AsyncMock()
        mock_ib.isConnected.return_value = True
        self.assertIs(await mgr.connect("127.0.0.1", 4001, 1), mock_ib)

    @patch("framework.ib_connection.IB")
    async def test_disconnect_during_first_connect_wait_stops_the_retries(self, mock_ib_class):
        mock_ib = MagicMock()
        mock_ib.connectAsync = AsyncMock(side_effect=ConnectionRefusedError("down"))
        mock_ib_class.return_value = mock_ib
        mgr = IBConnectionManager(reconnect_initial_delay=0.01)

        task = asyncio.create_task(mgr.connect("127.0.0.1", 4001, 1))
        await asyncio.sleep(0.05)
        task.cancel()  # BotManager.stop_bot cancels the bot task, then disconnect() runs
        with self.assertRaises(asyncio.CancelledError):
            await task
        await mgr.disconnect()

        attempts = mock_ib.connectAsync.await_count
        await asyncio.sleep(0.05)
        self.assertEqual(mock_ib.connectAsync.await_count, attempts)  # nothing keeps retrying
        self.assertFalse(mgr.is_connected())

    @patch("framework.ib_connection.IB")
    async def test_disconnect(self, mock_ib_class):
        mock_ib = MagicMock()
        mock_ib.connectAsync = AsyncMock()
        mock_ib.isConnected.return_value = True
        mock_ib_class.return_value = mock_ib

        await self.mgr.connect("127.0.0.1", 4001, 1)
        self.assertTrue(self.mgr.is_connected())

        await self.mgr.disconnect()
        mock_ib.disconnect.assert_called_once()
        self.assertFalse(self.mgr.is_connected())
        self.assertIsNone(self.mgr.get_connection())

    @patch("framework.ib_connection.IB")
    async def test_disconnect_event_triggers_reconnect_of_same_ib_object(self, mock_ib_class):
        mock_ib = MagicMock()
        mock_ib.connectAsync = AsyncMock()
        mock_ib.disconnectedEvent = Event()
        mock_ib.isConnected.return_value = True
        mock_ib_class.return_value = mock_ib
        mgr = IBConnectionManager(reconnect_initial_delay=0.01, reconnect_max_delay=0.02)

        await mgr.connect("127.0.0.1", 4001, 1)
        self.assertEqual(len(mock_ib.disconnectedEvent), 1)
        mock_ib.isConnected.return_value = False
        mgr._on_disconnected()
        self.assertFalse(mgr.is_connected())

        await mgr._reconnect_task

        self.assertEqual(mock_ib.connectAsync.await_count, 2)
        mock_ib.connectAsync.assert_awaited_with("127.0.0.1", 4001, clientId=1)
        mock_ib_class.assert_called_once()  # the IB object is reused, not recreated
        mock_ib.isConnected.return_value = True
        self.assertTrue(mgr.is_connected())

    @patch("framework.ib_connection.IB")
    async def test_reconnect_retries_while_gateway_is_down(self, mock_ib_class):
        mock_ib = MagicMock()
        mock_ib.connectAsync = AsyncMock()
        mock_ib.isConnected.return_value = True
        mock_ib_class.return_value = mock_ib
        mgr = IBConnectionManager(reconnect_initial_delay=0.01, reconnect_max_delay=0.02)
        await mgr.connect("127.0.0.1", 4001, 1)

        mock_ib.isConnected.return_value = False
        mock_ib.connectAsync.side_effect = [
            ConnectionRefusedError("down"), ConnectionRefusedError("down"), None,
        ]
        mgr._on_disconnected()
        await mgr._reconnect_task

        self.assertEqual(mock_ib.connectAsync.await_count, 4)  # initial + 2 failures + success
        mock_ib.isConnected.return_value = True
        self.assertTrue(mgr.is_connected())

    @patch("framework.ib_connection.IB")
    async def test_repeated_disconnect_events_start_one_loop(self, mock_ib_class):
        mock_ib = MagicMock()
        mock_ib.connectAsync = AsyncMock()
        mock_ib.isConnected.return_value = True
        mock_ib_class.return_value = mock_ib
        mgr = IBConnectionManager(reconnect_initial_delay=0.01)
        await mgr.connect("127.0.0.1", 4001, 1)

        mock_ib.isConnected.return_value = False
        mgr._on_disconnected()
        first = mgr._reconnect_task
        mgr._on_disconnected()

        self.assertIs(mgr._reconnect_task, first)
        await first

    @patch("framework.ib_connection.IB")
    async def test_disconnect_stops_reconnect_and_does_not_restart_it(self, mock_ib_class):
        mock_ib = MagicMock()
        mock_ib.connectAsync = AsyncMock()
        mock_ib.isConnected.return_value = True
        mock_ib_class.return_value = mock_ib
        mgr = IBConnectionManager(reconnect_initial_delay=10)
        await mgr.connect("127.0.0.1", 4001, 1)

        mock_ib.isConnected.return_value = False
        mgr._on_disconnected()
        task = mgr._reconnect_task
        await mgr.disconnect()

        self.assertTrue(task.cancelled())
        mgr._on_disconnected()  # our own shutdown must not schedule a reconnect
        self.assertTrue(mgr._reconnect_task is None or mgr._reconnect_task.done())
        self.assertEqual(mock_ib.connectAsync.await_count, 1)

    @patch("framework.ib_connection.IB")
    async def test_deliberate_disconnect_does_not_reconnect(self, mock_ib_class):
        mock_ib = MagicMock()
        mock_ib.connectAsync = AsyncMock()
        mock_ib.disconnectedEvent = Event()
        mock_ib.isConnected.return_value = True
        mock_ib_class.return_value = mock_ib
        await self.mgr.connect("127.0.0.1", 4001, 1)

        await self.mgr.disconnect()

        mock_ib.disconnect.assert_called_once()
        self.assertEqual(len(mock_ib.disconnectedEvent), 0)
        self.assertIsNone(self.mgr._reconnect_task)

    def test_state_before_any_connect(self):
        self.assertFalse(self.mgr.connected)
        self.assertIsNone(self.mgr.last_connected_at)
        self.assertIsNone(self.mgr.last_disconnected_at)
        self.assertIsNone(self.mgr.last_disconnect_reason)

    @patch("framework.ib_connection.IB")
    async def test_connect_sets_connected_and_timestamp(self, mock_ib_class):
        mock_ib = MagicMock()
        mock_ib.connectAsync = AsyncMock()
        mock_ib.isConnected.return_value = True
        mock_ib_class.return_value = mock_ib

        await self.mgr.connect("127.0.0.1", 4001, 1)

        self.assertTrue(self.mgr.connected)
        self.assertIsNotNone(self.mgr.last_connected_at)
        self.assertIsNone(self.mgr.last_disconnected_at)

    @patch("framework.ib_connection.IB")
    async def test_drop_records_time_and_reason_from_the_last_connectivity_error(self, mock_ib_class):
        mock_ib = MagicMock()
        mock_ib.connectAsync = AsyncMock()
        mock_ib.isConnected.return_value = True
        mock_ib_class.return_value = mock_ib
        mgr = IBConnectionManager(reconnect_initial_delay=10)
        await mgr.connect("127.0.0.1", 4001, 1)

        mock_ib.isConnected.return_value = False
        mgr._on_ib_error(-1, 1100, "Connectivity between IB and TWS has been lost.", None)
        mgr._on_disconnected()

        self.assertFalse(mgr.connected)
        self.assertIsNotNone(mgr.last_disconnected_at)
        self.assertIn("1100", mgr.last_disconnect_reason)
        await mgr.disconnect()

    @patch("framework.ib_connection.IB")
    async def test_drop_without_error_has_a_generic_reason(self, mock_ib_class):
        mock_ib = MagicMock()
        mock_ib.connectAsync = AsyncMock()
        mock_ib.isConnected.return_value = True
        mock_ib_class.return_value = mock_ib
        mgr = IBConnectionManager(reconnect_initial_delay=10)
        await mgr.connect("127.0.0.1", 4001, 1)

        mock_ib.isConnected.return_value = False
        mgr._on_ib_error(5, 200, "No security definition", None)  # not a connectivity error
        mgr._on_disconnected()

        self.assertIn("no reason reported", mgr.last_disconnect_reason)
        await mgr.disconnect()

    @patch("framework.ib_connection.IB")
    async def test_state_changes_are_logged_with_stable_tokens(self, mock_ib_class):
        mock_ib = MagicMock()
        mock_ib.connectAsync = AsyncMock(side_effect=[ConnectionRefusedError("down"), None, None])  # refused, connect, reconnect
        mock_ib.isConnected.return_value = True
        mock_ib_class.return_value = mock_ib
        mgr = IBConnectionManager(reconnect_initial_delay=0.01, reconnect_max_delay=0.02)

        with self.assertLogs("system", level="INFO") as logs:
            await mgr.connect("127.0.0.1", 4001, 1)
            mock_ib.isConnected.return_value = False
            mgr._on_disconnected()
            await mgr._reconnect_task

        text = "\n".join(logs.output)
        self.assertIn("IB_CONNECTION state=waiting", text)
        self.assertIn("IB_CONNECTION state=connected", text)
        self.assertIn("IB_CONNECTION state=disconnected", text)

    @patch("framework.ib_connection.IB")
    async def test_waiting_listener_fires_once_after_the_notice_delay(self, mock_ib_class):
        mock_ib = MagicMock()
        mock_ib.connectAsync = AsyncMock(side_effect=[OSError("2FA")] * 5 + [None])
        mock_ib.isConnected.return_value = True
        mock_ib_class.return_value = mock_ib
        mgr = IBConnectionManager(
            reconnect_initial_delay=0.01, reconnect_max_delay=0.01, waiting_notice_delay=0.03
        )
        calls = []
        mgr.add_waiting_listener(lambda elapsed, attempt, error: calls.append((elapsed, attempt, error)))

        await mgr.connect("127.0.0.1", 4001, 1)

        self.assertEqual(len(calls), 1)
        self.assertGreaterEqual(calls[0][0], 0.03)
        self.assertIn("2FA", calls[0][2])

    @patch("framework.ib_connection.IB")
    async def test_waiting_listener_is_silent_when_gateway_answers_quickly(self, mock_ib_class):
        mock_ib = MagicMock()
        mock_ib.connectAsync = AsyncMock(side_effect=[OSError("down"), None])
        mock_ib.isConnected.return_value = True
        mock_ib_class.return_value = mock_ib
        mgr = IBConnectionManager(reconnect_initial_delay=0.01, waiting_notice_delay=60)
        calls = []
        mgr.add_waiting_listener(lambda *a: calls.append(a))

        await mgr.connect("127.0.0.1", 4001, 1)

        self.assertEqual(calls, [])

    @patch("framework.ib_connection.IB")
    async def test_waiting_listener_fires_during_a_reconnect_and_errors_are_contained(self, mock_ib_class):
        mock_ib = MagicMock()
        mock_ib.connectAsync = AsyncMock()
        mock_ib.isConnected.return_value = True
        mock_ib_class.return_value = mock_ib
        mgr = IBConnectionManager(
            reconnect_initial_delay=0.01, reconnect_max_delay=0.01, waiting_notice_delay=0.0
        )
        calls = []

        def broken(*a):
            calls.append(a)
            raise RuntimeError("listener bug")

        mgr.add_waiting_listener(broken)
        await mgr.connect("127.0.0.1", 4001, 1)

        mock_ib.isConnected.return_value = False
        mock_ib.connectAsync.side_effect = [ConnectionRefusedError("2FA"), None]
        mgr._on_disconnected()
        await mgr._reconnect_task

        self.assertEqual(len(calls), 1)  # fired once, and its error did not stop the reconnect
        self.assertEqual(mock_ib.connectAsync.await_count, 3)

    def test_remove_waiting_listener(self):
        listener = lambda *a: None  # noqa: E731
        self.mgr.add_waiting_listener(listener)
        self.mgr.remove_waiting_listener(listener)
        self.mgr.remove_waiting_listener(listener)  # no error when absent
        self.assertEqual(self.mgr._waiting_listeners, [])

    @patch("framework.ib_connection.IB")
    async def test_shutdown_disconnect_records_reason(self, mock_ib_class):
        mock_ib = MagicMock()
        mock_ib.connectAsync = AsyncMock()
        mock_ib.isConnected.return_value = True
        mock_ib_class.return_value = mock_ib
        await self.mgr.connect("127.0.0.1", 4001, 1)

        await self.mgr.disconnect()

        self.assertIn("shutdown", self.mgr.last_disconnect_reason)
        self.assertIsNotNone(self.mgr.last_disconnected_at)

    def test_singleton(self):
        mgr1 = get_ib_connection_manager()
        mgr2 = get_ib_connection_manager()
        self.assertIs(mgr1, mgr2)


if __name__ == "__main__":
    unittest.main()
