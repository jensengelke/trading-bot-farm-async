#!/usr/bin/env python3
"""Send one Telegram message with the farm's own credentials (for deploy scripts and timers).

Usage: deploy/notify-telegram.py [--config config/live] [--connection default] "text"

Reads `<config>/config.yaml` and `<config>/.secret-config.yaml` exactly like the farm does and uses
`telegram.connections.<connection>`. The text is sent as plain text (HTML characters are escaped).
Exit code: 0 sent, 1 not sent, 2 bad usage or unusable configuration. The token and chat id are
never printed.
"""
import argparse
import asyncio
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from framework.config.system_config import SystemConfig  # noqa: E402
from framework.telegram_client import escape_html, get_telegram_client  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("text", help="message text")
    parser.add_argument("--config", default="config/live",
                        help="instance directory with the secret config (default config/live; "
                             "relative paths are resolved against the repository root)")
    parser.add_argument("--connection", default="default",
                        help="telegram.connections.<name> (default: default)")
    args = parser.parse_args(argv)

    config_dir = Path(args.config)
    if not config_dir.is_absolute():
        config_dir = REPO_ROOT / config_dir
    try:
        system_config = SystemConfig(str(config_dir))
    except Exception as e:  # noqa: BLE001 - validation errors can quote config values, print the type only
        print(f"cannot load config {args.config}: {type(e).__name__}", file=sys.stderr)
        return 2
    try:
        client = get_telegram_client(system_config, connection_name=args.connection)
    except ValueError as e:
        print(str(e), file=sys.stderr)
        return 2

    if asyncio.run(client.send_message(escape_html(args.text))):
        return 0
    print("Telegram message was not delivered", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
