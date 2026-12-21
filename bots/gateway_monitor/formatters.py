"""
Telegram message formatters for the Gateway Monitor bot (HTML parse mode).

Connection up/down messages come from `framework.formatters.format_connection_state_change`.
"""

from framework.telegram_client import escape_html


def format_duration(seconds: float) -> str:
    """'5 min' for whole minutes, otherwise '45 s'."""
    seconds = int(round(seconds))
    if seconds >= 60 and seconds % 60 == 0:
        return f"{seconds // 60} min"
    return f"{seconds} s"


def format_waiting_for_gateway(name: str, elapsed_seconds: float, host: str, port: int, error: str) -> str:
    """The farm cannot connect to the Gateway (not started, or waiting for 2FA approval)."""
    target = f" at {escape_html(host)}:{port}" if host and port else ""
    return (
        f"⏳ <b>{escape_html(name)}: farm is waiting for the Gateway</b>{target} "
        f"for {format_duration(elapsed_seconds)}.\n"
        f"Usually the 2FA approval on your phone is missing, or the container is not running.\n"
        f"Last error: {escape_html(error)}"
    )


def format_half_dead_warning(name: str, reason: str, grace_seconds: float, will_restart: bool) -> str:
    """First failed probe: the socket is open but IB does not answer."""
    if will_restart:
        action = (
            f"If SPX contracts still cannot be resolved after {format_duration(grace_seconds)}, "
            f"the container is restarted automatically (approve 2FA on your phone)."
        )
    else:
        action = (
            f"If this lasts longer than {format_duration(grace_seconds)} you are alerted again. "
            f"No restart_command is configured: restart the container by hand."
        )
    return (
        f"⚠️ <b>{escape_html(name)}: connection is half-dead.</b>\n"
        f"The API socket is open, but IB does not answer: {escape_html(reason)}\n"
        f"{action}"
    )


def format_restarting(name: str, elapsed_seconds: float) -> str:
    """The window is over and the restart command is about to run."""
    return (
        f"🔄 <b>{escape_html(name)}: still half-dead after {format_duration(elapsed_seconds)}. "
        f"Restarting the container now.</b>\n"
        f"Approve 2FA on your phone."
    )


def format_not_restarting(name: str, elapsed_seconds: float) -> str:
    """The window is over, but no restart command is configured."""
    return (
        f"🔴 <b>{escape_html(name)}: still half-dead after {format_duration(elapsed_seconds)}.</b>\n"
        f"No restart_command is configured: restart the container by hand."
    )


def format_restart_failed(name: str, error: object) -> str:
    """The restart command failed or timed out."""
    return (
        f"🔴 <b>{escape_html(name)}: restart FAILED.</b>\n"
        f"{escape_html(error)}\n"
        f"Restart the container by hand."
    )


def format_recovered(name: str, elapsed_seconds: float) -> str:
    """A probe succeeded again inside the window."""
    return (
        f"🟢 <b>{escape_html(name)}: connection recovered</b> after {format_duration(elapsed_seconds)}. "
        f"No restart."
    )
