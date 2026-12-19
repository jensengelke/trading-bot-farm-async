import unittest
from framework.config.system_config import SystemConfig
from framework.bot_manager import BotManager
from framework.logging_config import initialize_logging, get_logging_config


class TestInstanceConfig(unittest.TestCase):
    """Test configuration loading and bot discovery for live and live-read instances."""

    @classmethod
    def setUpClass(cls):
        initialize_logging("test_instance_config")

    @classmethod
    def tearDownClass(cls):
        cfg = get_logging_config()
        if cfg:
            cfg.shutdown()

    def test_live_config(self):
        """Verify config/live has port 4001, database path, and account."""
        sys_config = SystemConfig("config/live")
        port = sys_config.get("connection.port")
        self.assertEqual(port, 4001)

        account = sys_config.get("connection.selected_account")
        self.assertEqual(account, "U22220131")

        db_path = sys_config.get("database.path")
        self.assertEqual(db_path, "data/live_positions.db")

    def test_live_read_config(self):
        """Verify config/live-read has port 4002, database path, and account."""
        sys_config = SystemConfig("config/live-read")
        port = sys_config.get("connection.port")
        self.assertEqual(port, 4002)

        account = sys_config.get("connection.selected_account")
        self.assertEqual(account, "U10702503")

        db_path = sys_config.get("database.path")
        self.assertEqual(db_path, "data/live_read_positions.db")

    def test_live_bot_discovery(self):
        """Verify BotManager discovers all active bots in config/live."""
        bm = BotManager("config/live")
        bots = bm.discover_bots()
        self.assertIn("strategy_fkk", bots)
        self.assertIn("strategy_jadelizzard", bots)
        self.assertIn("telegram_notifier", bots)
        self.assertIn("verify_futures", bots)
        self.assertIn("verify_options", bots)
        self.assertIn("verify_stocks", bots)

    def test_live_read_bot_discovery(self):
        """Verify BotManager discovers telegram_notifier and dax_spread_monitor in config/live-read."""
        bm = BotManager("config/live-read")
        bots = bm.discover_bots()
        self.assertIn("telegram_notifier", bots)
        self.assertIn("dax_spread_monitor", bots)
        self.assertIn("verify_futures", bots)
        self.assertIn("verify_options", bots)
        self.assertIn("verify_stocks", bots)
        bot_cfg = bm.load_bot_config("telegram_notifier")
        self.assertEqual(bot_cfg.get("type"), "telegram")
        dax_cfg = bm.load_bot_config("dax_spread_monitor")
        self.assertEqual(dax_cfg.get("type"), "dax_spread_observation")


if __name__ == "__main__":
    unittest.main()
