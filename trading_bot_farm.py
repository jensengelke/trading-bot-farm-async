#!/usr/bin/env python
"""
Trading Bot Farm - Main Entry Point

Starts the trading bot framework with the specified configuration directory.
"""

import argparse
import asyncio
import signal
import sys
from pathlib import Path

from framework.bot_manager import BotManager
from framework.logging_config import initialize_logging, get_logging_config, get_system_logger


def parse_arguments(args=None):
    """Parse command line arguments."""
    parser = argparse.ArgumentParser(
        description="Trading Bot Farm - Run multiple trading bots with shared configuration"
    )
    parser.add_argument(
        "-c", "--config",
        type=str,
        required=True,
        help="Path to configuration directory (e.g., config/live)"
    )
    return parser.parse_args(args)


def _setup_signal_handlers(
    loop: asyncio.AbstractEventLoop,
    shutdown_event: asyncio.Event,
    logger=None,
):
    """Set up signal handlers for graceful shutdown (POSIX add_signal_handler with Windows fallback)."""
    def _on_signal(sig: signal.Signals):
        sig_name = getattr(sig, "name", str(sig))
        print(f"\nReceived {sig_name}, shutting down...")
        if logger:
            logger.info(f"Received {sig_name}, shutting down")
        shutdown_event.set()

    try:
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, _on_signal, sig)
    except NotImplementedError:
        # Fallback for platforms where loop.add_signal_handler is not implemented (e.g. Windows)
        def _sync_signal_handler(sig, frame):
            try:
                sig_enum = signal.Signals(sig)
                sig_name = sig_enum.name
            except (ValueError, AttributeError):
                sig_name = str(sig)
            print(f"\nReceived {sig_name}, shutting down...")
            if logger:
                logger.info(f"Received {sig_name}, shutting down")
            shutdown_event.set()

        signal.signal(signal.SIGINT, _sync_signal_handler)
        signal.signal(signal.SIGTERM, _sync_signal_handler)


async def main(args=None):
    """Main entry point for the trading bot farm."""
    parsed_args = parse_arguments(args)
    
    config_dir = parsed_args.config
    
    # Verify config directory exists
    config_path = Path(config_dir)
    if not config_path.exists():
        print(f"Error: Configuration directory does not exist: {config_dir}")
        sys.exit(1)
    
    # Extract instance name from config directory (e.g., 'live' from 'config/live')
    instance_name = config_path.name
    
    # Initialize logging
    initialize_logging(instance_name)
    logger = get_system_logger()
    
    print(f"Trading Bot Farm starting with config: {config_dir}")
    print("=" * 60)
    logger.info(f"Trading Bot Farm starting with config: {config_dir}")
    
    # Create bot manager
    bot_manager = BotManager(config_dir)
    
    # Set up signal handlers for graceful shutdown (POSIX add_signal_handler, Windows fallback)
    shutdown_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    _setup_signal_handlers(loop, shutdown_event, logger)
    
    try:
        # Run the bot manager with shutdown monitoring
        run_task = asyncio.create_task(bot_manager.run())
        shutdown_task = asyncio.create_task(shutdown_event.wait())
        
        # Wait for either completion or shutdown signal
        done, pending = await asyncio.wait(
            [run_task, shutdown_task],
            return_when=asyncio.FIRST_COMPLETED
        )
        
        # Cancel pending tasks
        for task in pending:
            task.cancel()
    except KeyboardInterrupt:
        print("\nKeyboard interrupt received, shutting down...")
        logger.info("Keyboard interrupt received, shutting down")
    except Exception as e:
        print(f"Error running bot manager: {e}")
        logger.error(f"Error running bot manager: {e}", exc_info=True)
        import traceback
        traceback.print_exc()
    finally:
        # Ensure all bots are stopped
        await bot_manager.stop_all_bots()
        
        # Shutdown logging
        logging_config = get_logging_config()
        if logging_config:
            logging_config.shutdown()
        
        print("=" * 60)
        print("Trading Bot Farm stopped")
        logger.info("Trading Bot Farm stopped")


if __name__ == "__main__":
    # Run the async main function
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nShutdown complete")
