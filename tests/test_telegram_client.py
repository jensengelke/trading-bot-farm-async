"""Unit tests for the interactive part of TelegramClient (buttons, getUpdates)."""

import unittest
from unittest.mock import patch

from framework.telegram_client import TelegramClient


class TestInlineKeyboard(unittest.TestCase):
    def test_builds_rows(self):
        markup = TelegramClient.inline_keyboard([[("Accept 1", "a:1"), ("Accept 2", "a:2")], [("Reject", "r")]])
        self.assertEqual(
            markup,
            {
                "inline_keyboard": [
                    [{"text": "Accept 1", "callback_data": "a:1"}, {"text": "Accept 2", "callback_data": "a:2"}],
                    [{"text": "Reject", "callback_data": "r"}],
                ]
            },
        )


class TestInteractiveCalls(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = TelegramClient("tok", "42")

    async def test_send_message_with_id_returns_message_id(self):
        markup = TelegramClient.inline_keyboard([[("Reject", "r")]])
        with patch.object(
            TelegramClient, "_post_sync", return_value={"ok": True, "result": {"message_id": 7}}
        ) as post:
            message_id = await self.client.send_message_with_id("hello", reply_markup=markup)
        self.assertEqual(message_id, 7)
        endpoint, payload = post.call_args.args[:2]
        self.assertEqual(endpoint, "sendMessage")
        self.assertEqual(payload["chat_id"], "42")
        self.assertEqual(payload["reply_markup"], markup)

    async def test_send_message_with_id_omits_markup_when_none(self):
        with patch.object(
            TelegramClient, "_post_sync", return_value={"ok": True, "result": {"message_id": 1}}
        ) as post:
            await self.client.send_message_with_id("hello")
        self.assertNotIn("reply_markup", post.call_args.args[1])

    async def test_send_message_with_id_failure_returns_none(self):
        with patch.object(TelegramClient, "_post_sync", side_effect=RuntimeError("down")):
            self.assertIsNone(await self.client.send_message_with_id("hello"))

    async def test_send_message_with_id_rejects_too_long_text(self):
        with patch.object(TelegramClient, "_post_sync") as post:
            result = await self.client.send_message_with_id("x" * (TelegramClient.MAX_MESSAGE_LENGTH + 1))
        self.assertIsNone(result)
        post.assert_not_called()

    async def test_edit_message_text(self):
        with patch.object(TelegramClient, "_post_sync", return_value={"ok": True}) as post:
            self.assertTrue(await self.client.edit_message_text(7, "new"))
        endpoint, payload = post.call_args.args[:2]
        self.assertEqual(endpoint, "editMessageText")
        self.assertEqual(payload["message_id"], 7)
        self.assertNotIn("reply_markup", payload)

    async def test_edit_message_text_error_returns_false(self):
        with patch.object(TelegramClient, "_post_sync", side_effect=RuntimeError("not modified")):
            self.assertFalse(await self.client.edit_message_text(7, "same"))

    async def test_answer_callback_query(self):
        with patch.object(TelegramClient, "_post_sync", return_value={"ok": True}) as post:
            self.assertTrue(await self.client.answer_callback_query("cb1", text="Expired", show_alert=True))
        endpoint, payload = post.call_args.args[:2]
        self.assertEqual(endpoint, "answerCallbackQuery")
        self.assertEqual(payload, {"callback_query_id": "cb1", "show_alert": True, "text": "Expired"})

    async def test_get_updates_passes_offset_and_extends_http_timeout(self):
        updates = [{"update_id": 5, "callback_query": {"id": "cb1"}}]
        with patch.object(TelegramClient, "_post_sync", return_value={"ok": True, "result": updates}) as post:
            result = await self.client.get_updates(offset=5, poll_timeout=20, allowed_updates=["callback_query"])
        self.assertEqual(result, updates)
        endpoint, payload, http_timeout = post.call_args.args
        self.assertEqual(endpoint, "getUpdates")
        self.assertEqual(payload, {"timeout": 20, "offset": 5, "allowed_updates": ["callback_query"]})
        self.assertEqual(http_timeout, 20 + self.client.timeout)

    async def test_get_updates_not_ok_raises(self):
        with patch.object(TelegramClient, "_post_sync", return_value={"ok": False}):
            with self.assertRaises(RuntimeError):
                await self.client.get_updates()

    async def test_get_updates_network_error_propagates(self):
        with patch.object(TelegramClient, "_post_sync", side_effect=RuntimeError("network")):
            with self.assertRaises(RuntimeError):
                await self.client.get_updates()


if __name__ == "__main__":
    unittest.main()
