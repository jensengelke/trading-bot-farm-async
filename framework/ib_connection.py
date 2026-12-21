"""
IB Connection Manager

Manages a shared IB connection that can be used by multiple bots.
"""

import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Callable, List, Optional
from ib_async import IB
from framework.request_tracker import get_error_dispatcher

# IB error codes that explain why a connection ended (connectivity lost, socket reset, read error).
# ``disconnectedEvent`` carries no reason, so the last such error just before it is used.
DISCONNECT_ERROR_CODES = {1100, 1300, 509}
# How long before a disconnect an error still counts as its reason (seconds).
DISCONNECT_REASON_WINDOW = 30.0


class IBConnectionManager:
    """
    Manages a shared IB connection for all bots.
    
    Ensures only one connection is created and shared across all bot instances.
    The first ``connect()`` waits for Gateway: while it refuses the connection (not started,
    or waiting for 2FA) it retries with exponential backoff until it succeeds or the farm
    shuts down. When the connection drops later (for example Gateway restarts), a background
    loop reconnects the same ``IB`` object with the same backoff, so the ``self.ib``
    reference every bot holds stays valid. The farm never starts or stops Gateway.
    Components that must restore state after a reconnect subscribe to
    ``ib.connectedEvent``, which ``ib_async`` emits after each successful connect.

    State is exposed as ``connected``, ``last_connected_at``, ``last_disconnected_at`` and
    ``last_disconnect_reason``. Every state change is logged on the ``system`` logger as a line
    starting with ``IB_CONNECTION state=<waiting|connected|disconnected> ...`` (stable tokens
    for log grep and alerting). Listeners added with ``add_waiting_listener`` are called once
    per wait when Gateway has not answered for ``waiting_notice_delay`` seconds (typically
    the 2FA approval is missing).
    """
    
    def __init__(
        self,
        reconnect_initial_delay: float = 5.0,
        reconnect_max_delay: float = 60.0,
        waiting_notice_delay: float = 60.0,
    ):
        """
        Initialize the connection manager.

        Args:
            reconnect_initial_delay: Seconds before the first reconnect attempt; doubles per failure
            reconnect_max_delay: Upper bound for the delay between reconnect attempts
            waiting_notice_delay: Seconds of waiting for Gateway before the waiting listeners run
        """
        self._ib: Optional[IB] = None
        self._connection_lock = asyncio.Lock()
        self._connected = False
        self._host: Optional[str] = None
        self._port: Optional[int] = None
        self._client_id: Optional[int] = None
        self._logger = logging.getLogger("system")
        self._error_dispatcher = get_error_dispatcher()
        self._error_handler_registered = False
        self._disconnect_handler_registered = False
        self._closing = False
        self._reconnect_task: Optional[asyncio.Task] = None
        self._reconnect_initial_delay = reconnect_initial_delay
        self._reconnect_max_delay = reconnect_max_delay
        self._waiting_notice_delay = waiting_notice_delay
        self._waiting_listeners: List[Callable[[float, int, str], None]] = []
        self._last_connected_at: Optional[datetime] = None
        self._last_disconnected_at: Optional[datetime] = None
        self._last_disconnect_reason: Optional[str] = None
        self._last_drop_error: Optional[str] = None
        self._last_drop_error_at = 0.0

    @property
    def connected(self) -> bool:
        """True while the shared IB connection is up."""
        return self.is_connected()

    @property
    def last_connected_at(self) -> Optional[datetime]:
        """UTC time of the last successful connect, None before the first one."""
        return self._last_connected_at

    @property
    def last_disconnected_at(self) -> Optional[datetime]:
        """UTC time of the last disconnect, None if the connection never dropped."""
        return self._last_disconnected_at

    @property
    def last_disconnect_reason(self) -> Optional[str]:
        """Why the last disconnect happened (last connectivity error from IB, or a generic text)."""
        return self._last_disconnect_reason

    def add_waiting_listener(self, listener: Callable[[float, int, str], None]) -> None:
        """
        Call ``listener(elapsed_seconds, attempt, error)`` once per wait for Gateway.

        Fires when connecting (first connect or reconnect) has failed for at least
        ``waiting_notice_delay`` seconds, which usually means Gateway is waiting for 2FA.
        The listener must not block.
        """
        self._waiting_listeners.append(listener)

    def remove_waiting_listener(self, listener: Callable[[float, int, str], None]) -> None:
        """Remove a listener added with ``add_waiting_listener`` (no error if it is not there)."""
        if listener in self._waiting_listeners:
            self._waiting_listeners.remove(listener)

    def _notify_waiting(self, elapsed: float, attempt: int, error: Exception) -> None:
        for listener in list(self._waiting_listeners):
            try:
                listener(elapsed, attempt, repr(error))
            except Exception as e:  # noqa: BLE001 - a listener must not break the connect loop
                self._logger.error(f"Waiting listener failed: {e!r}")

    def _mark_connected(self) -> None:
        self._last_connected_at = datetime.now(timezone.utc)

    async def connect(self, host: str, port: int, client_id: int) -> IB:
        """
        Get or create the shared IB connection.

        If Gateway is not reachable yet, waits and retries (5 s, doubling to 60 s) until it is.
        The caller holds the connection lock meanwhile, so every other bot waits on the same
        single attempt loop. Cancelling the caller (bot or farm shutdown) ends the wait.
        
        Args:
            host: IB Gateway/TWS host address
            port: IB Gateway/TWS port
            client_id: Client ID for the connection
            
        Returns:
            Shared IB connection instance
            
        Raises:
            Exception: If the connection fails while the manager is closing
        """
        async with self._connection_lock:
            self._closing = False

            # If already connected, return existing connection
            if self._connected and self._ib and self._ib.isConnected():
                self._logger.info(
                    f"Reusing existing IB connection to {self._host}:{self._port} "
                    f"with client_id={self._client_id}"
                )
                return self._ib
            
            # Create a connection object; a dropped one is reused so bots keep a valid reference
            created = self._ib is None
            if created:
                self._logger.info(f"Creating new IB connection to {host}:{port} with client_id={client_id}")
                self._ib = IB()
            else:
                self._logger.info(f"Reconnecting IB connection to {host}:{port} with client_id={client_id}")
            
            # Remember the target before the first attempt: a drop right after it needs it
            self._host = host
            self._port = port
            self._client_id = client_id

            delay = self._reconnect_initial_delay
            attempt = 0
            started = time.monotonic()
            notified = False
            try:
                while True:
                    attempt += 1
                    try:
                        await self._ib.connectAsync(host, port, clientId=client_id)
                        break
                    except Exception as e:
                        if self._closing:
                            raise
                        elapsed = time.monotonic() - started
                        self._logger.warning(
                            f"IB_CONNECTION state=waiting host={host} port={port} attempt={attempt} "
                            f"elapsed={elapsed:.0f}s error={e!r}: Gateway not reachable or waiting "
                            f"for 2FA approval; retrying in {delay:g}s"
                        )
                        if not notified and elapsed >= self._waiting_notice_delay:
                            notified = True
                            self._notify_waiting(elapsed, attempt, e)
                        await asyncio.sleep(delay)
                        delay = min(delay * 2, self._reconnect_max_delay)
                
                self._connected = True
                self._mark_connected()
                
                # Register global error handler if not already registered
                if not self._error_handler_registered:
                    self._ib.errorEvent += self._on_ib_error
                    self._error_handler_registered = True
                    self._logger.info("Registered global error dispatcher")

                if not self._disconnect_handler_registered:
                    self._ib.disconnectedEvent += self._on_disconnected
                    self._disconnect_handler_registered = True
                
                self._logger.info(
                    f"IB_CONNECTION state=connected host={host} port={port} attempts={attempt}"
                )
                return self._ib
            except BaseException as e:
                # Failed (manager closing) or cancelled while waiting for Gateway
                if isinstance(e, asyncio.CancelledError):
                    self._logger.info("Waiting for Gateway cancelled")
                else:
                    self._logger.error(f"Failed to connect to IB: {e!r}")
                self._connected = False
                if created:
                    self._ib = None
                raise
    
    def get_connection(self) -> Optional[IB]:
        """
        Get the current IB connection if it exists and is connected.
        
        Returns:
            IB connection instance or None if not connected
        """
        if self._connected and self._ib and self._ib.isConnected():
            return self._ib
        return None
    
    def _on_ib_error(self, reqId: int, errorCode: int, errorString: str, contract) -> None:
        """
        Global error handler that dispatches errors to the appropriate bot.
        
        Args:
            reqId: Request ID or order ID
            errorCode: IB error code
            errorString: Error message
            contract: Contract the error applies to (or None)
        """
        if errorCode in DISCONNECT_ERROR_CODES:
            self._last_drop_error = f"IB error {errorCode}: {errorString}"
            self._last_drop_error_at = time.monotonic()
        self._error_dispatcher.dispatch_error(reqId, errorCode, errorString, contract)

    def _on_disconnected(self) -> None:
        """Start the reconnect loop when the connection drops (not on our own disconnect)."""
        self._connected = False
        if self._closing:
            return
        if self._last_drop_error and time.monotonic() - self._last_drop_error_at <= DISCONNECT_REASON_WINDOW:
            reason = self._last_drop_error
        else:
            reason = "connection closed (no reason reported)"
        self._last_disconnected_at = datetime.now(timezone.utc)
        self._last_disconnect_reason = reason
        self._logger.warning(
            f"IB_CONNECTION state=disconnected host={self._host} port={self._port} "
            f"reason={reason!r}: reconnecting in the background"
        )
        if self._reconnect_task is None or self._reconnect_task.done():
            self._reconnect_task = asyncio.create_task(self._reconnect_loop())

    async def _reconnect_loop(self) -> None:
        """
        Reconnect the shared IB object until it succeeds or the manager is closed.

        Never gives up: Gateway may be down for several minutes (daily restart) or
        waiting for 2FA. Never starts or stops Gateway.
        """
        delay = self._reconnect_initial_delay
        attempt = 0
        started = time.monotonic()
        notified = False
        while not self._closing:
            await asyncio.sleep(delay)
            attempt += 1
            try:
                async with self._connection_lock:
                    if self._closing:
                        return
                    if self._ib.isConnected():
                        self._connected = True
                        return
                    await self._ib.connectAsync(self._host, self._port, clientId=self._client_id)
                    self._connected = True
                    self._mark_connected()
                self._logger.info(
                    f"IB_CONNECTION state=connected host={self._host} port={self._port} "
                    f"attempts={attempt} (reconnect)"
                )
                return
            except asyncio.CancelledError:
                raise
            except Exception as e:
                elapsed = time.monotonic() - started
                self._logger.warning(
                    f"IB_CONNECTION state=waiting host={self._host} port={self._port} "
                    f"attempt={attempt} elapsed={elapsed:.0f}s error={e!r}: reconnect failed; "
                    f"retrying in {min(delay * 2, self._reconnect_max_delay):g}s"
                )
                if not notified and elapsed >= self._waiting_notice_delay:
                    notified = True
                    self._notify_waiting(elapsed, attempt, e)
                delay = min(delay * 2, self._reconnect_max_delay)
    
    async def disconnect(self) -> None:
        """
        Disconnect the shared IB connection and stop any reconnect attempts.
        
        Should only be called during framework shutdown.
        """
        self._closing = True
        task, self._reconnect_task = self._reconnect_task, None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

        async with self._connection_lock:
            if self._ib:
                # Unregister handlers
                if self._error_handler_registered:
                    self._ib.errorEvent -= self._on_ib_error
                    self._error_handler_registered = False
                if self._disconnect_handler_registered:
                    self._ib.disconnectedEvent -= self._on_disconnected
                    self._disconnect_handler_registered = False

                if self._ib.isConnected():
                    self._last_disconnected_at = datetime.now(timezone.utc)
                    self._last_disconnect_reason = "closed by the farm (shutdown)"
                    self._logger.info(
                        f"IB_CONNECTION state=disconnected host={self._host} port={self._port} "
                        f"reason={self._last_disconnect_reason!r}"
                    )
                    self._logger.info("Disconnecting shared IB connection")
                    self._ib.disconnect()
                    self._logger.info("Disconnected from IB")
            self._connected = False
    
    def is_connected(self) -> bool:
        """
        Check if the connection is active.
        
        Returns:
            True if connected, False otherwise
        """
        return self._connected and self._ib is not None and self._ib.isConnected()


# Global singleton instance
_ib_connection_manager: Optional[IBConnectionManager] = None


def get_ib_connection_manager() -> IBConnectionManager:
    """
    Get the global IB connection manager instance.
    
    Returns:
        IBConnectionManager singleton instance
    """
    global _ib_connection_manager
    if _ib_connection_manager is None:
        _ib_connection_manager = IBConnectionManager()
    return _ib_connection_manager
