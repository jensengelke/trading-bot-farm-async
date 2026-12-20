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
    async def test_connect_failure_resets_state(self, mock_ib_class):
        mock_ib = MagicMock()
        mock_ib.connectAsync = AsyncMock(side_effect=ConnectionRefusedError("Connection refused"))
        mock_ib_class.return_value = mock_ib

        with self.assertRaises(ConnectionRefusedError):
            await self.mgr.connect("127.0.0.1", 4001, 1)

        self.assertFalse(self.mgr.is_connected())
        self.assertIsNone(self.mgr.get_connection())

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

    def test_singleton(self):
        mgr1 = get_ib_connection_manager()
        mgr2 = get_ib_connection_manager()
        self.assertIs(mgr1, mgr2)


if __name__ == "__main__":
    unittest.main()
