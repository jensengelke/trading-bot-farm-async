import unittest
from pathlib import Path
from framework.config.system_config import SystemConfig
from framework.bot_manager import BotManager
from framework.logging_config import initialize_logging, get_logging_config


class TestIbcConfig(unittest.TestCase):
    """Test IBC multi-instance configuration for live and live-read."""

    @classmethod
    def setUpClass(cls):
        initialize_logging("test_ibc")

    @classmethod
    def tearDownClass(cls):
        cfg = get_logging_config()
        if cfg:
            cfg.shutdown()

    def test_live_config(self):
        """Verify config/live has port 4001 and matching IBC ini with OverrideTwsApiPort=4001."""
        sys_config = SystemConfig("config/live")
        port = sys_config.get("connection.port")
        self.assertEqual(port, 4001)

        ibc_enabled = sys_config.get("ibc.enabled")
        self.assertTrue(ibc_enabled)

        ibc_ini = sys_config.get("ibc.ibcIni")
        self.assertIsNotNone(ibc_ini)
        ini_path = Path(ibc_ini)
        if not ini_path.exists():
            self.skipTest(f"External IBC ini not available on this machine: {ini_path}")

        # Check OverrideTwsApiPort
        content = ini_path.read_text(encoding="utf-8")
        self.assertIn("OverrideTwsApiPort=4001", content)
        self.assertIn("AcceptIncomingConnectionAction=accept", content)
        self.assertIn("CommandServerPort=0", content)

    def test_live_read_config(self):
        """Verify config/live-read has port 4002 and matching IBC ini with OverrideTwsApiPort=4002."""
        sys_config = SystemConfig("config/live-read")
        port = sys_config.get("connection.port")
        self.assertEqual(port, 4002)

        ibc_enabled = sys_config.get("ibc.enabled")
        self.assertIn(ibc_enabled, [True, False])

        userid = sys_config.get("ibc.userid")
        self.assertEqual(userid, "jensengelke-bot2")

        ibc_ini = sys_config.get("ibc.ibcIni")
        self.assertIsNotNone(ibc_ini)
        ini_path = Path(ibc_ini)
        if not ini_path.exists():
            self.skipTest(f"External IBC ini not available on this machine: {ini_path}")

        # Check OverrideTwsApiPort
        content = ini_path.read_text(encoding="utf-8")
        self.assertIn("OverrideTwsApiPort=4002", content)
        self.assertIn("AcceptIncomingConnectionAction=accept", content)
        self.assertIn("CommandServerPort=0", content)

    def test_live_read_bot_discovery(self):
        """Verify BotManager discovers telegram_notifier and dax_spread_monitor in config/live-read."""
        bm = BotManager("config/live-read")
        bots = bm.discover_bots()
        self.assertIn("telegram_notifier", bots)
        self.assertIn("dax_spread_monitor", bots)
        bot_cfg = bm.load_bot_config("telegram_notifier")
        self.assertEqual(bot_cfg.get("type"), "telegram")
        dax_cfg = bm.load_bot_config("dax_spread_monitor")
        self.assertEqual(dax_cfg.get("type"), "dax_spread_observation")


if __name__ == "__main__":
    unittest.main()


class TestNativePath(unittest.TestCase):
    """Configured paths may use forward slashes on every OS."""

    def test_forward_slashes_become_native(self):
        import os
        from framework.ib_connection import _native_path
        self.assertEqual(_native_path("C:/IBC/scripts"), os.path.normpath("C:/IBC/scripts"))

    def test_empty_values_unchanged(self):
        from framework.ib_connection import _native_path
        self.assertEqual(_native_path(""), "")
        self.assertIsNone(_native_path(None))
