import unittest
from unittest.mock import AsyncMock, MagicMock, patch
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

    def test_singleton(self):
        mgr1 = get_ib_connection_manager()
        mgr2 = get_ib_connection_manager()
        self.assertIs(mgr1, mgr2)


if __name__ == "__main__":
    unittest.main()
