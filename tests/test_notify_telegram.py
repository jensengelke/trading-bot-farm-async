"""Tests for deploy/notify-telegram.py (the file name has a hyphen, so it is loaded by path)."""
import importlib.util
import io
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import AsyncMock, patch

import framework.telegram_client as tc

_PATH = Path(__file__).resolve().parent.parent / "deploy" / "notify-telegram.py"
_spec = importlib.util.spec_from_file_location("notify_telegram", _PATH)
notify_telegram = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(notify_telegram)

CONFIG = """connection: {host: 127.0.0.1, port: 4001, client_id: 1, selected_account: U1}
flex: {flex_token: t, flex_query_id: q}
database: {path: data/x.db}
"""
SECRET = """telegram:
  connections:
    default: {token: "123:dummy", chat_id: "42"}
"""


class NotifyTelegramTest(unittest.TestCase):
    def _config_dir(self, tmp: str) -> str:
        Path(tmp, "config.yaml").write_text(CONFIG, encoding="utf-8")
        Path(tmp, ".secret-config.yaml").write_text(SECRET, encoding="utf-8")
        return tmp

    def test_sends_escaped_text_with_farm_credentials(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            tc.TelegramClient, "send_message", new_callable=AsyncMock, return_value=True
        ) as send:
            rc = notify_telegram.main(["--config", self._config_dir(tmp), "2FA <now> & soon"])
        self.assertEqual(rc, 0)
        send.assert_awaited_once_with("2FA &lt;now&gt; &amp; soon")

    def test_not_delivered_returns_1(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            tc.TelegramClient, "send_message", new_callable=AsyncMock, return_value=False
        ), redirect_stderr(io.StringIO()):
            self.assertEqual(notify_telegram.main(["--config", self._config_dir(tmp), "hi"]), 1)

    def test_unknown_connection_returns_2_without_leaking_credentials(self):
        err = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, redirect_stderr(err):
            rc = notify_telegram.main(["--config", self._config_dir(tmp), "--connection", "nope", "hi"])
        self.assertEqual(rc, 2)
        self.assertNotIn("123:dummy", err.getvalue())

    def test_missing_config_dir_returns_2(self):
        with redirect_stderr(io.StringIO()):
            self.assertEqual(notify_telegram.main(["--config", "/nonexistent/dir", "hi"]), 2)


if __name__ == "__main__":
    unittest.main()
