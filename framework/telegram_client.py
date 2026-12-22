"""
Telegram Client

Asynchronous Telegram Bot API client for sending formatted messages.
Uses standard library urllib wrapped in asyncio.to_thread for non-blocking I/O.
"""

import asyncio
import json
import logging
import ssl
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple


def escape_html(text: Any) -> str:
    """Escape special characters for Telegram HTML parse mode."""
    if text is None:
        return ""
    s = str(text)
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def get_telegram_client(
    system_config: Any,
    connection_name: str = "default",
    logger: Optional[logging.Logger] = None
) -> "TelegramClient":
    """
    Factory function to initialize a TelegramClient from system configuration.
    
    Resolves credentials from system_config (typically loaded from .secret-config.yaml)
    under telegram.connections.<connection_name>.
    
    Args:
        system_config: SystemConfig instance or dict
        connection_name: Logical connection name (default: "default")
        logger: Optional Logger instance
        
    Returns:
        Configured TelegramClient
        
    Raises:
        ValueError: If connection or credentials cannot be resolved
    """
    telegram_creds = None
    if hasattr(system_config, "get"):
        telegram_creds = system_config.get(f"telegram.connections.{connection_name}")
        if not telegram_creds:
            root_telegram = system_config.get("telegram")
            if isinstance(root_telegram, dict) and "connections" in root_telegram:
                telegram_creds = root_telegram["connections"].get(connection_name)
    elif isinstance(system_config, dict):
        telegram = system_config.get("telegram", {})
        if isinstance(telegram, dict):
            telegram_creds = telegram.get("connections", {}).get(connection_name)

    if not telegram_creds or not isinstance(telegram_creds, dict):
        raise ValueError(
            f"Telegram connection '{connection_name}' not found in system configuration. "
            "Ensure 'telegram.connections' is configured in .secret-config.yaml"
        )

    token = telegram_creds.get("token")
    chat_id = telegram_creds.get("chat_id")
    if not token or not chat_id:
        raise ValueError(
            f"Incomplete Telegram credentials for connection '{connection_name}'. "
            "Both 'token' and 'chat_id' are required."
        )

    ssl_verify = telegram_creds.get("ssl_verify", True)
    return TelegramClient(str(token), str(chat_id), logger=logger, ssl_verify=ssl_verify)



class TelegramClient:
    """Lightweight, asynchronous Telegram Bot API client."""
    
    BASE_URL = "https://api.telegram.org"
    MAX_MESSAGE_LENGTH = 4096
    
    def __init__(
        self,
        token: str,
        chat_id: str,
        logger: Optional[logging.Logger] = None,
        timeout: float = 10.0,
        ssl_verify: bool = True
    ):
        self.token = token.strip()
        self.chat_id = str(chat_id).strip()
        self.logger = logger or logging.getLogger("telegram_client")
        self.timeout = timeout
        self.ssl_verify = ssl_verify
        self._ssl_context = self._build_ssl_context()
        
    def _build_ssl_context(self) -> ssl.SSLContext:
        """Create an SSL context using certifi CA bundle or unverified if disabled."""
        if not self.ssl_verify:
            return ssl._create_unverified_context()
        try:
            import certifi
            return ssl.create_default_context(cafile=certifi.where())
        except Exception:
            return ssl.create_default_context()
        
    def _post_sync(
        self, endpoint: str, payload: Dict[str, Any], timeout: Optional[float] = None
    ) -> Dict[str, Any]:
        """Synchronous POST request to Telegram API."""
        url = f"{self.BASE_URL}/bot{self.token}/{endpoint}"
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST"
        )
        try:
            with urllib.request.urlopen(
                req, timeout=timeout if timeout is not None else self.timeout, context=self._ssl_context
            ) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            err = e.read().decode("utf-8", errors="replace")
            self.logger.error(f"Telegram API HTTP error {e.code} for '{endpoint}': {err}")
            raise RuntimeError(f"Telegram HTTP {e.code}: {err}") from e
        except urllib.error.URLError as e:
            self.logger.error(f"Telegram network error for '{endpoint}': {e.reason}")
            raise RuntimeError(f"Telegram network error: {e.reason}") from e

    async def get_me(self) -> Dict[str, Any]:
        """Verify bot credentials by calling getMe."""
        url = f"{self.BASE_URL}/bot{self.token}/getMe"
        def _get():
            req = urllib.request.Request(url, method="GET")
            with urllib.request.urlopen(req, timeout=self.timeout, context=self._ssl_context) as resp:
                return json.loads(resp.read().decode("utf-8"))
        return await asyncio.to_thread(_get)

    async def send_message(
        self,
        text: str,
        parse_mode: str = "HTML",
        disable_web_page_preview: bool = True,
        disable_notification: bool = False
    ) -> bool:
        """Send a message asynchronously, splitting if exceeding 4096 characters."""
        if not text:
            return False
            
        chunks = self._chunk_message(text, self.MAX_MESSAGE_LENGTH)
        success = True
        
        for chunk in chunks:
            payload = {
                "chat_id": self.chat_id,
                "text": chunk,
                "parse_mode": parse_mode,
                "disable_web_page_preview": disable_web_page_preview,
                "disable_notification": disable_notification
            }
            retries = 2
            sent = False
            for attempt in range(retries + 1):
                try:
                    result = await asyncio.to_thread(self._post_sync, "sendMessage", payload)
                    if result.get("ok"):
                        sent = True
                        break
                    self.logger.warning(f"Telegram returned not ok: {result}")
                except Exception as e:
                    self.logger.error(f"Attempt {attempt + 1} failed sending Telegram message: {e}")
                    if attempt < retries:
                        await asyncio.sleep(1.0 * (attempt + 1))
            if not sent:
                success = False
        return success

    @staticmethod
    def inline_keyboard(rows: List[List[Tuple[str, str]]]) -> Dict[str, Any]:
        """Build a ``reply_markup`` from rows of ``(button text, callback_data)``.

        Telegram limits ``callback_data`` to 64 bytes.
        """
        return {
            "inline_keyboard": [
                [{"text": text, "callback_data": data} for text, data in row] for row in rows
            ]
        }

    async def send_message_with_id(
        self,
        text: str,
        reply_markup: Optional[Dict[str, Any]] = None,
        parse_mode: str = "HTML",
        disable_web_page_preview: bool = True,
    ) -> Optional[int]:
        """Send one message (optionally with inline buttons) and return its ``message_id``.

        The text must fit into a single message (``MAX_MESSAGE_LENGTH``); it is not split.
        Returns ``None`` if sending failed.
        """
        if not text or len(text) > self.MAX_MESSAGE_LENGTH:
            self.logger.error("Telegram message empty or longer than %d characters", self.MAX_MESSAGE_LENGTH)
            return None
        payload: Dict[str, Any] = {
            "chat_id": self.chat_id,
            "text": text,
            "parse_mode": parse_mode,
            "disable_web_page_preview": disable_web_page_preview,
        }
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        try:
            result = await asyncio.to_thread(self._post_sync, "sendMessage", payload)
        except Exception as e:
            self.logger.error(f"Failed sending Telegram message: {e}")
            return None
        if not result.get("ok"):
            self.logger.warning(f"Telegram returned not ok: {result}")
            return None
        return result.get("result", {}).get("message_id")

    async def edit_message_text(
        self,
        message_id: int,
        text: str,
        reply_markup: Optional[Dict[str, Any]] = None,
        parse_mode: str = "HTML",
        disable_web_page_preview: bool = True,
    ) -> bool:
        """Edit a message of the configured chat. Without ``reply_markup`` the buttons are removed."""
        payload: Dict[str, Any] = {
            "chat_id": self.chat_id,
            "message_id": message_id,
            "text": text,
            "parse_mode": parse_mode,
            "disable_web_page_preview": disable_web_page_preview,
        }
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        try:
            result = await asyncio.to_thread(self._post_sync, "editMessageText", payload)
        except Exception as e:
            self.logger.error(f"Failed editing Telegram message {message_id}: {e}")
            return False
        return bool(result.get("ok"))

    async def answer_callback_query(
        self, callback_query_id: str, text: Optional[str] = None, show_alert: bool = False
    ) -> bool:
        """Acknowledge a button press (stops the client's loading indicator)."""
        payload: Dict[str, Any] = {"callback_query_id": callback_query_id, "show_alert": show_alert}
        if text:
            payload["text"] = text
        try:
            result = await asyncio.to_thread(self._post_sync, "answerCallbackQuery", payload)
        except Exception as e:
            self.logger.error(f"Failed answering Telegram callback query: {e}")
            return False
        return bool(result.get("ok"))

    async def get_updates(
        self,
        offset: Optional[int] = None,
        poll_timeout: int = 30,
        allowed_updates: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        """Long-poll ``getUpdates``.

        Pass ``offset = last update_id + 1`` to confirm earlier updates. Only one reader per
        bot token may poll. Raises ``RuntimeError`` on network or API errors; the caller
        decides how to back off.
        """
        payload: Dict[str, Any] = {"timeout": poll_timeout}
        if offset is not None:
            payload["offset"] = offset
        if allowed_updates is not None:
            payload["allowed_updates"] = allowed_updates
        result = await asyncio.to_thread(
            self._post_sync, "getUpdates", payload, poll_timeout + self.timeout
        )
        if not result.get("ok"):
            raise RuntimeError(f"Telegram getUpdates not ok: {result}")
        return result.get("result", [])

    @staticmethod
    def _chunk_message(text: str, max_length: int) -> List[str]:
        """Split text into chunks at newline boundaries if possible."""
        if len(text) <= max_length:
            return [text]
        chunks: List[str] = []
        remaining = text
        while len(remaining) > max_length:
            split_idx = remaining.rfind("\n", 0, max_length)
            if split_idx == -1 or split_idx < max_length // 2:
                split_idx = max_length
            chunks.append(remaining[:split_idx].strip())
            remaining = remaining[split_idx:].strip()
        if remaining:
            chunks.append(remaining)
        return chunks
