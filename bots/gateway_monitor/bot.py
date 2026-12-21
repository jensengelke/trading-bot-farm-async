"""
Gateway Monitor Bot Implementation.

Watches the IB Gateway the farm is connected to, and tells you on Telegram when something is wrong:

- Connection events: the shared IB connection dropped or was established (reconnect loop).
- Half-dead Gateway: the API socket is open (and `reqCurrentTime` still answers), but IB's servers
  do not answer. `ib_async` sees no disconnect, IBC logs nothing, the container health check only
  tests the TCP port. The bot detects it with a fresh contract lookup (Index SPX on CBOE; it needs
  IB's servers, no market data subscription, and `ib_async` never answers it from a cache).

Half-dead flow: first failed probe -> Telegram warning. A probe succeeds again within `grace_seconds`
-> "recovered", nothing restarted. Still failing after `grace_seconds` -> Telegram message, then
`restart_command` (for example `systemctl --user restart ib-gateway-live.service`). A restart is a
cold start and costs one 2FA approval on the phone.

If the connection is down, the reconnect loop of `IBConnectionManager` owns the problem (nightly
restart, container restart, waiting for 2FA): the bot sends the disconnect message, resets its
window and does not probe or restart.
"""

import asyncio
import shlex
import time
from typing import Any, Awaitable, Callable, Dict, Optional, Set

from ib_async import IB, Index

from framework.bot_base import BotBase
from framework.decorators import trace_all_methods
from framework.formatters import format_connection_state_change
from framework.telegram_client import get_telegram_client
from bots.gateway_monitor.config import GatewayMonitorConfig
from bots.gateway_monitor.formatters import (
    format_half_dead_warning,
    format_not_restarting,
    format_recovered,
    format_restart_failed,
    format_restarting,
    format_waiting_for_gateway,
)

# One probe run retries once: IB resets its servers nightly and one slow reply is not an outage.
PROBE_ATTEMPTS = 2
PROBE_RETRY_DELAY = 10.0
# `systemctl restart` of the container unit returns when the container is started, not when the
# Gateway is logged in, so it takes seconds; this only stops a hung command.
RESTART_TIMEOUT = 120.0


class ProbeFailed(Exception):
    """IB did not answer the probe (the message says how)."""


class NotConnected(Exception):
    """The IB connection is down: the reconnect loop owns this, not the monitor."""


@trace_all_methods
class Bot(BotBase):
    """Gateway Monitor Bot: connection messages, half-dead detection, container restart."""

    def __init__(
        self,
        bot_id: str,
        config: Dict[str, Any],
        system_config: Any,
        ib_connection_manager: Any,
    ):
        super().__init__(bot_id, config, system_config, ib_connection_manager)

        self.validated_config = GatewayMonitorConfig(**config)
        self.ib: Optional[IB] = None
        self._running = False
        self._events_registered = False
        self._tasks: Set[asyncio.Task] = set()
        self._clock: Callable[[], float] = time.monotonic
        self._retry_delay = PROBE_RETRY_DELAY
        # Start of the current half-dead state; None while healthy or disconnected.
        self.failing_since: Optional[float] = None

        cmd = self.validated_config.restart_command
        self._restart_argv = shlex.split(cmd) if cmd else []

        self.telegram_client = get_telegram_client(
            self.system_config,
            connection_name=self.validated_config.connection,
            logger=self.logger,
        )
        self.logger.info(
            f"Initialized Gateway Monitor '{self.bot_id}' using Telegram connection "
            f"'{self.validated_config.connection}', grace {self.validated_config.grace_seconds:g}s, "
            f"restart command: {'set' if self._restart_argv else 'not set (alert only)'}"
        )

    # ------------------------------------------------------------------ lifecycle

    async def start(self) -> None:
        """Connect, announce, then probe until stopped."""
        self.logger.info(f"Starting Gateway Monitor bot: {self.bot_id}")
        self._running = True

        host = self.system_config.get("connection.host")
        port = self.system_config.get("connection.port")
        client_id = self.system_config.get("connection.client_id")
        # Registered before connect(): the first connect may wait a long time for 2FA, and this
        # is the only place that can tell you then (the other messages need a connection).
        self.ib_connection_manager.add_waiting_listener(self._on_waiting_for_gateway)
        try:
            self.ib = await self.ib_connection_manager.connect(host, port, client_id)
        finally:
            self.ib_connection_manager.remove_waiting_listener(self._on_waiting_for_gateway)
        # Later waits (reconnect loop after a drop) are reported too.
        self.ib_connection_manager.add_waiting_listener(self._on_waiting_for_gateway)
        self.logger.info("Connected to shared IBKR connection")

        self._register_events()
        if self.validated_config.notify_on_connection:
            self._dispatch(self._connection_message(True, "Gateway monitor started"))

        cfg = self.validated_config
        self.logger.info(
            f"Monitoring loop active (interval {cfg.interval_seconds:g}s, probe timeout "
            f"{cfg.probe_timeout_seconds:g}s, grace {cfg.grace_seconds:g}s)"
        )
        while self._running:
            try:
                await self.check()
            except Exception as e:  # noqa: BLE001 - one bad cycle must not end the monitor
                self.logger.error(f"Error in gateway monitoring cycle: {e}", exc_info=True)
            await asyncio.sleep(self._next_delay())

    async def stop(self) -> None:
        """Stop probing and let queued Telegram messages go out."""
        self.logger.info(f"Stopping Gateway Monitor bot: {self.bot_id}")
        self._running = False
        self.ib_connection_manager.remove_waiting_listener(self._on_waiting_for_gateway)
        self._unregister_events()
        if self._tasks:
            await asyncio.wait(set(self._tasks), timeout=5.0)

    def _register_events(self) -> None:
        if not self.ib or self._events_registered:
            return
        self.ib.connectedEvent += self._on_connected
        self.ib.disconnectedEvent += self._on_disconnected
        self._events_registered = True

    def _unregister_events(self) -> None:
        if not self.ib or not self._events_registered:
            return
        try:
            self.ib.connectedEvent -= self._on_connected
            self.ib.disconnectedEvent -= self._on_disconnected
        except Exception as e:  # noqa: BLE001
            self.logger.warning(f"Error unregistering IB events: {e}")
        self._events_registered = False

    # ------------------------------------------------------------------ connection events

    def _connection_message(self, connected: bool, details: str = "") -> str:
        return format_connection_state_change(
            connected=connected,
            host=str(self.system_config.get("connection.host", "") or ""),
            port=int(self.system_config.get("connection.port", 0) or 0),
            account=str(self.system_config.get("connection.selected_account", "") or ""),
            details=details,
        )

    def _on_waiting_for_gateway(self, elapsed: float, attempt: int, error: str) -> None:
        """Gateway has not answered for a while (usually: 2FA not approved yet)."""
        if not self._running or not self.validated_config.notify_on_connection:
            return
        self.logger.warning(f"waiting for Gateway for {elapsed:.0f}s (attempt {attempt}): {error}")
        self._dispatch(
            format_waiting_for_gateway(
                self.validated_config.name,
                elapsed,
                str(self.system_config.get("connection.host", "") or ""),
                int(self.system_config.get("connection.port", 0) or 0),
                error,
            )
        )

    def _on_connected(self) -> None:
        if not self._running:
            return
        self.logger.info("IBKR connection established event received")
        if self.validated_config.notify_on_connection:
            self._dispatch(self._connection_message(True))

    def _on_disconnected(self) -> None:
        if not self._running:
            return
        self.logger.warning("IBKR connection dropped event received")
        self.failing_since = None
        if self.validated_config.notify_on_connection:
            self._dispatch(self._connection_message(False, "Connection to Gateway/TWS dropped"))

    # ------------------------------------------------------------------ probe and state machine

    def _next_delay(self) -> float:
        """Seconds until the next probe; shortened so one probe lands at the end of the window."""
        interval = self.validated_config.interval_seconds
        if self.failing_since is None:
            return interval
        remaining = self.failing_since + self.validated_config.grace_seconds - self._clock()
        return min(interval, max(1.0, remaining))

    async def _probe_once(self) -> str:
        """Fresh SPX lookup on the shared connection. Raises ProbeFailed or NotConnected."""
        if not self.ib or not self.ib.isConnected():
            raise NotConnected()
        timeout = self.validated_config.probe_timeout_seconds
        try:
            contracts = await asyncio.wait_for(
                self.ib.qualifyContractsAsync(Index("SPX", "CBOE")), timeout
            )
        except asyncio.TimeoutError:
            if not self.ib.isConnected():
                raise NotConnected() from None
            raise ProbeFailed(f"contract lookup SPX: no answer within {timeout:g}s") from None
        except Exception as e:  # noqa: BLE001
            if not self.ib.isConnected():
                raise NotConnected() from None
            raise ProbeFailed(f"contract lookup SPX: {type(e).__name__}: {e}") from None
        if not contracts or contracts[0] is None or not getattr(contracts[0], "conId", 0):
            raise ProbeFailed("contract lookup SPX: no contract returned")
        return f"spx_conId={contracts[0].conId}"

    async def _probe(self) -> str:
        """Run the probe with its retries. Raises ProbeFailed or NotConnected."""
        last: Optional[ProbeFailed] = None
        for attempt in range(1, PROBE_ATTEMPTS + 1):
            try:
                return await self._probe_once()
            except ProbeFailed as e:
                last = e
                self.logger.warning(f"probe attempt {attempt}/{PROBE_ATTEMPTS} failed: {e}")
                if attempt < PROBE_ATTEMPTS:
                    await asyncio.sleep(self._retry_delay)
        assert last is not None
        raise last

    async def check(self) -> None:
        """Run one probe and act on the result."""
        try:
            result = await self._probe()
        except NotConnected:
            if self.failing_since is not None:
                self.logger.info("connection is down, window reset: reconnect loop owns it")
            self.failing_since = None
            return
        except ProbeFailed as e:
            await self._on_half_dead(str(e))
            return
        await self._on_healthy(result)

    async def _on_half_dead(self, reason: str) -> None:
        cfg = self.validated_config
        name = cfg.name
        now = self._clock()
        if self.failing_since is None:
            self.failing_since = now
            self.logger.warning(f"half-dead: {reason}")
            await self._notify(
                format_half_dead_warning(name, reason, cfg.grace_seconds, bool(self._restart_argv))
            )
        else:
            self.logger.warning(f"still half-dead: {reason}")

        elapsed = now - self.failing_since
        if elapsed < cfg.grace_seconds:
            return

        self.failing_since = None  # a new window starts if it is still half-dead after the restart
        if not self._restart_argv:
            self.logger.error(f"half-dead for {elapsed:.0f}s and no restart_command configured")
            await self._notify(format_not_restarting(name, elapsed))
            return
        self.logger.error(f"half-dead for {elapsed:.0f}s: restarting the container")
        await self._notify(format_restarting(name, elapsed))
        try:
            await self._restart()
        except Exception as e:  # noqa: BLE001 - tell the operator, keep monitoring
            self.logger.error(f"restart failed: {e}")
            await self._notify(format_restart_failed(name, e))

    async def _on_healthy(self, result: str) -> None:
        if self.failing_since is None:
            self.logger.debug(f"healthy: {result}")
            return
        elapsed = self._clock() - self.failing_since
        self.failing_since = None
        self.logger.info(f"recovered after {elapsed:.0f}s: {result}")
        await self._notify(format_recovered(self.validated_config.name, elapsed))

    async def _restart(self) -> None:
        """Run restart_command. Raises RuntimeError when it fails or hangs."""
        proc = await asyncio.create_subprocess_exec(
            *self._restart_argv,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            _, stderr = await asyncio.wait_for(proc.communicate(), RESTART_TIMEOUT)
        except asyncio.TimeoutError:
            proc.kill()
            raise RuntimeError(f"restart command did not finish within {RESTART_TIMEOUT:g}s") from None
        if proc.returncode != 0:
            raise RuntimeError(
                f"restart command exited {proc.returncode}: {stderr.decode(errors='replace').strip()}"
            )

    # ------------------------------------------------------------------ telegram

    async def _notify(self, text: str) -> None:
        """Send now (used inside the probe loop); never raises."""
        try:
            if not await self.telegram_client.send_message(text):
                self.logger.error("Telegram message was not delivered")
        except Exception as e:  # noqa: BLE001
            self.logger.error(f"Telegram send failed: {e}")

    def _dispatch(self, text: str) -> None:
        """Send from a synchronous event handler without blocking it."""
        task = asyncio.get_running_loop().create_task(self._notify(text))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
