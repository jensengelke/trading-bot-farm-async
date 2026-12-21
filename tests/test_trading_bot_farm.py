"""Tests for trading_bot_farm.py main entry point and signal handling."""
import asyncio
import signal
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import trading_bot_farm


class TradingBotFarmTest(unittest.IsolatedAsyncioTestCase):
    def test_parse_arguments(self):
        args = trading_bot_farm.parse_arguments(["-c", "config/live"])
        self.assertEqual(args.config, "config/live")

        args = trading_bot_farm.parse_arguments(["--config", "config/live-read"])
        self.assertEqual(args.config, "config/live-read")

    def test_parse_arguments_missing_required(self):
        with self.assertRaises(SystemExit):
            with patch("sys.stderr"):
                trading_bot_farm.parse_arguments([])

    def test_setup_signal_handlers_posix(self):
        loop = MagicMock(spec=asyncio.AbstractEventLoop)
        shutdown_event = asyncio.Event()
        logger = MagicMock()

        registered_handlers = {}

        def mock_add_signal_handler(sig, callback, *args):
            registered_handlers[sig] = (callback, args)

        loop.add_signal_handler = MagicMock(side_effect=mock_add_signal_handler)

        trading_bot_farm._setup_signal_handlers(loop, shutdown_event, logger)

        self.assertIn(signal.SIGINT, registered_handlers)
        self.assertIn(signal.SIGTERM, registered_handlers)

        # Trigger SIGTERM handler
        callback, args = registered_handlers[signal.SIGTERM]
        callback(*args)

        self.assertTrue(shutdown_event.is_set())
        logger.info.assert_called_with("Received SIGTERM, shutting down")

    def test_setup_signal_handlers_windows_fallback(self):
        loop = MagicMock(spec=asyncio.AbstractEventLoop)
        loop.add_signal_handler.side_effect = NotImplementedError
        shutdown_event = asyncio.Event()
        logger = MagicMock()

        registered_signals = {}

        def mock_signal(sig, handler):
            registered_signals[sig] = handler

        with patch("signal.signal", side_effect=mock_signal):
            trading_bot_farm._setup_signal_handlers(loop, shutdown_event, logger)

        self.assertIn(signal.SIGINT, registered_signals)
        self.assertIn(signal.SIGTERM, registered_signals)

        # Trigger SIGINT fallback handler
        handler = registered_signals[signal.SIGINT]
        handler(signal.SIGINT, None)

        self.assertTrue(shutdown_event.is_set())
        logger.info.assert_called_with("Received SIGINT, shutting down")

    async def test_main_nonexistent_config_exits(self):
        with self.assertRaises(SystemExit) as cm:
            await trading_bot_farm.main(["-c", "nonexistent_directory_xyz"])
        self.assertEqual(cm.exception.code, 1)

    async def test_main_runs_and_stops_on_shutdown(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            config_dir = Path(tmp_dir) / "live"
            config_dir.mkdir()

            mock_bot_manager = MagicMock()
            stop_called = asyncio.Event()

            async def mock_run():
                # Simulate running until cancelled
                try:
                    await asyncio.sleep(10)
                except asyncio.CancelledError:
                    pass

            async def mock_stop_all():
                stop_called.set()

            mock_bot_manager.run = AsyncMock(side_effect=mock_run)
            mock_bot_manager.stop_all_bots = AsyncMock(side_effect=mock_stop_all)

            with patch("trading_bot_farm.BotManager", return_value=mock_bot_manager), \
                 patch("trading_bot_farm.initialize_logging"), \
                 patch("trading_bot_farm.get_system_logger", return_value=MagicMock()), \
                 patch("trading_bot_farm.get_logging_config", return_value=MagicMock()):

                # Run main in a task and trigger shutdown
                main_task = asyncio.create_task(trading_bot_farm.main(["-c", str(config_dir)]))
                # Allow main to start and register shutdown_event
                await asyncio.sleep(0.05)

                # Cancel main_task
                main_task.cancel()
                try:
                    await main_task
                except asyncio.CancelledError:
                    pass

                self.assertTrue(mock_bot_manager.stop_all_bots.called)

    async def test_main_sigterm_triggers_clean_shutdown(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            config_dir = Path(tmp_dir) / "live"
            config_dir.mkdir()

            mock_bot_manager = MagicMock()
            sig_handler = None

            def mock_setup_signals(loop, shutdown_event, logger=None):
                nonlocal sig_handler
                def trigger_sigterm():
                    shutdown_event.set()
                sig_handler = trigger_sigterm

            async def mock_run():
                try:
                    await asyncio.sleep(10)
                except asyncio.CancelledError:
                    pass

            mock_bot_manager.run = AsyncMock(side_effect=mock_run)
            mock_bot_manager.stop_all_bots = AsyncMock()

            with patch("trading_bot_farm.BotManager", return_value=mock_bot_manager), \
                 patch("trading_bot_farm._setup_signal_handlers", side_effect=mock_setup_signals), \
                 patch("trading_bot_farm.initialize_logging"), \
                 patch("trading_bot_farm.get_system_logger", return_value=MagicMock()), \
                 patch("trading_bot_farm.get_logging_config", return_value=MagicMock()):

                main_task = asyncio.create_task(trading_bot_farm.main(["-c", str(config_dir)]))
                await asyncio.sleep(0.05)

                # Trigger SIGTERM shutdown
                self.assertIsNotNone(sig_handler)
                sig_handler()

                # main_task should complete cleanly without cancellation
                await asyncio.wait_for(main_task, timeout=1.0)

                mock_bot_manager.stop_all_bots.assert_awaited_once()
