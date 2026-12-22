import unittest
from framework.config.system_config import SystemConfig
from framework.bot_manager import BotManager
from framework.logging_config import initialize_logging, get_logging_config


class TestInstanceConfig(unittest.TestCase):
    """Test configuration loading and bot discovery for bot and main instances."""

    @classmethod
    def setUpClass(cls):
        initialize_logging("test_instance_config")

    @classmethod
    def tearDownClass(cls):
        cfg = get_logging_config()
        if cfg:
            cfg.shutdown()

    def test_bot_config(self):
        """Verify config/bot has port 4001, database path, and account."""
        sys_config = SystemConfig("config/bot")
        port = sys_config.get("connection.port")
        self.assertEqual(port, 4001)

        account = sys_config.get("connection.selected_account")
        self.assertEqual(account, "U22220131")

        db_path = sys_config.get("database.path")
        self.assertEqual(db_path, "data/bot_positions.db")

    def test_main_config(self):
        """Verify config/main has port 4002, database path, and account."""
        sys_config = SystemConfig("config/main")
        port = sys_config.get("connection.port")
        self.assertEqual(port, 4002)

        account = sys_config.get("connection.selected_account")
        self.assertEqual(account, "U10702503")

        db_path = sys_config.get("database.path")
        self.assertEqual(db_path, "data/main_positions.db")

    def test_bot_bot_discovery(self):
        """Verify BotManager discovers all active bots in config/bot."""
        bm = BotManager("config/bot")
        bots = bm.discover_bots()
        self.assertIn("strategy_fkk", bots)
        self.assertIn("strategy_jadelizzard", bots)
        self.assertIn("gateway_monitor", bots)
        self.assertNotIn("telegram_notifier", bots)
        self.assertIn("verify_futures", bots)
        self.assertIn("verify_options", bots)
        self.assertIn("verify_stocks", bots)
        cfg = bm.load_bot_config("gateway_monitor")
        self.assertEqual(cfg.get("type"), "gateway_monitor")
        self.assertIn("ib-gateway-bot.service", cfg.get("restart_command"))

    def test_main_bot_discovery(self):
        """Verify BotManager discovers gateway_monitor and dax_spread_monitor in config/main."""
        bm = BotManager("config/main")
        bots = bm.discover_bots()
        self.assertIn("gateway_monitor", bots)
        self.assertNotIn("telegram_notifier", bots)
        self.assertIn("dax_spread_monitor", bots)
        self.assertIn("verify_futures", bots)
        self.assertIn("verify_options", bots)
        self.assertIn("verify_stocks", bots)
        bot_cfg = bm.load_bot_config("gateway_monitor")
        self.assertEqual(bot_cfg.get("type"), "gateway_monitor")
        self.assertIn("ib-gateway-main.service", bot_cfg.get("restart_command"))
        dax_cfg = bm.load_bot_config("dax_spread_monitor")
        self.assertEqual(dax_cfg.get("type"), "dax_spread_observation")


if __name__ == "__main__":
    unittest.main()
