"""
IB Connection Manager

Manages a shared IB connection that can be used by multiple bots.
"""

import asyncio
import os
from typing import Optional
from ib_async import IB, Forex
import logging
from framework.request_tracker import get_error_dispatcher


from ib_async import IBC, Watchdog, util
from datetime import datetime, timedelta
import pytz
import socket


_IBC_PATH_ARGS = ("twsPath", "twsSettingsPath", "ibcPath", "ibcIni", "javaPath")


def _native_path(value):
    """Convert a configured path (forward slashes allowed on every OS) to the OS-native form."""
    return os.path.normpath(value) if value else value


def _patch_ibc_for_windows():
    """Ensure IBC in ib_async correctly maps /TwsSettingsPath: on Windows."""
    from ib_async import ibcontroller
    
    async def patched_startAsync(self):
        if self._proc:
            return
        self._logger.info("Starting")

        args = dict(
            twsVersion=("", ""),
            gateway=("--gateway", "/Gateway"),
            tradingMode=("--mode=", "/Mode:"),
            twsPath=("--tws-path=", "/TwsPath:"),
            twsSettingsPath=("--tws-settings-path=", "/TwsSettingsPath:"),
            ibcPath=("--ibc-path=", "/IbcPath:"),
            ibcIni=("--ibc-ini=", "/Config:"),
            javaPath=("--java-path=", "/JavaPath:"),
            userid=("--user=", "/User:"),
            password=("--pw=", "/PW:"),
            fixuserid=("--fix-user=", "/FIXUser:"),
            fixpassword=("--fix-pw=", "/FIXPW:"),
            on2fatimeout=("--on2fatimeout=", "/On2FATimeout:"),
        )

        script = "StartIBC.bat" if self._isWindows else "ibcstart.sh"
        cmd = [os.path.join(_native_path(self.ibcPath), "scripts", script)]
        for k, v in util.dataclassAsDict(self).items():
            arg = args[k][self._isWindows]
            if k in _IBC_PATH_ARGS:
                v = _native_path(v)
            if v:
                if arg.endswith("=") or arg.endswith(":"):
                    cmd.append(f"{arg}{v}")
                elif arg:
                    cmd.append(arg)
                else:
                    cmd.append(str(v))

        self._proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE
        )
        self._monitor = asyncio.ensure_future(self.monitorAsync())

    ibcontroller.IBC.startAsync = patched_startAsync


async def _probe_port(host: str, port: int, timeout: float = 1.0) -> bool:
    """
    Check if a port is listening on the given host.
    
    Args:
        host: Host address to probe
        port: Port number to check
        timeout: Connection timeout in seconds
        
    Returns:
        True if port is listening, False otherwise
    """
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port),
            timeout=timeout
        )
        writer.close()
        await writer.wait_closed()
        return True
    except (ConnectionRefusedError, TimeoutError, OSError):
        return False


def _is_gateway_restart_window(
    restart_time: str,
    restart_duration_minutes: int,
    timezone_str: str = "America/New_York"
) -> bool:
    """
    Check if current time is within Gateway's scheduled restart window.
    
    Args:
        restart_time: Time of restart in HH:MM format
        restart_duration_minutes: Duration of restart window in minutes
        timezone_str: Timezone string
        
    Returns:
        True if currently in restart window
    """
    try:
        tz = pytz.timezone(timezone_str)
        now = datetime.now(tz)
        
        # Parse restart time
        restart_h, restart_m = map(int, restart_time.split(':'))
        restart_start = now.replace(hour=restart_h, minute=restart_m, second=0, microsecond=0)
        restart_end = restart_start + timedelta(minutes=restart_duration_minutes)
        
        return restart_start <= now <= restart_end
    except Exception as e:
        return False


_patch_ibc_for_windows()

class IBConnectionManager:
    """
    Manages a shared IB connection for all bots.
    
    Ensures only one connection is created and shared across all bot instances.
    Supports intelligent Gateway restart handling to avoid 2FA challenges.
    """
    
    def __init__(self):
        """Initialize the connection manager."""
        self._ib: Optional[IB] = None
        self._watchdog: Optional[Watchdog] = None
        self._connection_lock = asyncio.Lock()
        self._connected = False
        self._host: Optional[str] = None
        self._port: Optional[int] = None
        self._client_id: Optional[int] = None
        self._logger = logging.getLogger("system")
        self._error_dispatcher = get_error_dispatcher()
        self._error_handler_registered = False
        self._maintenance_task: Optional[asyncio.Task] = None
        self._ibc_config = None
        self._start_gateway_task: Optional[asyncio.Task] = None
        self._watchdog_stop_requested: bool = False
        self._was_in_maintenance_window: bool = True
    
    async def connect(self, host: str, port: int, client_id: int, ibc_config=None) -> IB:
        """
        Get or create the shared IB connection, optionally using IBC and Watchdog.
        
        Args:
            host: IB Gateway/TWS host address
            port: IB Gateway/TWS port
            client_id: Client ID for the connection
            ibc_config: Optional dictionary or Pydantic object with IBC settings
            
        Returns:
            Shared IB connection instance
            
        Raises:
            Exception: If connection fails
        """
        async with self._connection_lock:
            # If already connected, return existing connection
            if self._connected and self._ib and self._ib.isConnected():
                self._logger.info(
                    f"Reusing existing IB connection to {self._host}:{self._port} "
                    f"with client_id={self._client_id}"
                )
                return self._ib
            
            # Create new connection
            self._logger.info(f"Creating new IB connection to {host}:{port} with client_id={client_id}")
            self._ib = IB()
            
            try:
                if ibc_config and getattr(ibc_config, 'enabled', False) or (isinstance(ibc_config, dict) and ibc_config.get('enabled')):
                    self._logger.info("IBC and Watchdog are enabled. Configuring Watchdog...")
                    
                    # Convert to dict if it's a pydantic model
                    config_dict = ibc_config if isinstance(ibc_config, dict) else ibc_config.dict()
                    
                    start_only_if_not_running = config_dict.get('start_only_if_not_running', True)
                    
                    ibc = IBC(
                        twsVersion=config_dict.get('twsVersion', 1050),
                        gateway=config_dict.get('gateway', True),
                        tradingMode=config_dict.get('tradingMode', 'paper'),
                        userid=config_dict.get('userid', ''),
                        password=config_dict.get('password', ''),
                        twsPath=config_dict.get('twsPath', ''),
                        twsSettingsPath=config_dict.get('twsSettingsPath', ''),
                        ibcPath=config_dict.get('ibcPath', ''),
                        ibcIni=config_dict.get('ibcIni', ''),
                        javaPath=config_dict.get('javaPath', '') or config_dict.get('JAVA_PATH', '') or ''
                    )
                    self._logger.info(
                        f"IBC configured: user={config_dict.get('userid')}, "
                        f"tradingMode={config_dict.get('tradingMode')}, target_port={port}, "
                        f"ibcIni={config_dict.get('ibcIni') or 'default'}, "
                        f"start_only_if_not_running={start_only_if_not_running}"
                    )
                    
                    # Check if Gateway is already running before starting IBC
                    gateway_already_running = False
                    if start_only_if_not_running:
                        self._logger.info(f"Probing port {port} to check if Gateway is already running...")
                        if await _probe_port(host, port, timeout=2.0):
                            self._logger.info(f"Gateway already listening on {host}:{port}. Connecting directly without Watchdog.")
                            gateway_already_running = True
                        else:
                            self._logger.info(f"Gateway not found on {host}:{port}. Starting via IBC...")
                            # Gateway not running - proceed with IBC start
                            await ibc.startAsync()
                            self._logger.info("IBC started, waiting for Gateway to initialize...")
                            
                            # Wait for Gateway to start
                            timeout = 120
                            elapsed = 0
                            gateway_started = False
                            while elapsed < timeout:
                                if await _probe_port(host, port, timeout=1.0):
                                    gateway_started = True
                                    break
                                await asyncio.sleep(2)
                                elapsed += 2
                            
                            if not gateway_started:
                                raise Exception(f"Gateway failed to start within {timeout} seconds")
                    
                    # Only configure Watchdog if Gateway is NOT already running
                    if not gateway_already_running:
                        # Configure Watchdog with appropriate settings
                        # Use longer timeouts to survive Gateway's scheduled maintenance
                        app_timeout = config_dict.get('app_timeout', 120)  # Default 120 seconds
                        app_startup_time = config_dict.get('app_startup_time', 180)  # Default 180 seconds
                        
                        self._watchdog = Watchdog(
                            ibc, self._ib,
                            port=port,
                            clientId=client_id,
                            connectTimeout=10,
                            appStartupTime=app_startup_time,
                            appTimeout=app_timeout,
                            probeContract=Forex("EURUSD"),
                            probeTimeout=30
                        )
                        
                        # Configure Watchdog event handlers
                        self._watchdog.startedEvent += self._on_watchdog_started
                        self._watchdog.stoppedEvent += self._on_watchdog_stopped
                        self._watchdog.startingEvent += self._on_watchdog_starting
                        self._watchdog.stoppingEvent += self._on_watchdog_stopping
                        
                        self._ibc_config = config_dict
                        
                        # Instead of just starting, we check if we're in the window
                        in_window = self._is_in_maintenance_window()
                        if in_window:
                            self._logger.info("In maintenance window. Starting Watchdog...")
                            self._watchdog.start()
                            
                            # Wait for connection to establish
                            timeout = 180
                            elapsed = 0
                            while not self._ib.isConnected() and elapsed < timeout:
                                await asyncio.sleep(1)
                                elapsed += 1
                                
                            if not self._ib.isConnected():
                                raise Exception(f"Failed to connect within {timeout} seconds")
                        else:
                            self._logger.info("Outside of connection maintenance window. Connection will be established when window opens.")
                    else:
                        # Gateway is already running - connect directly
                        await self._ib.connectAsync(host, port, clientId=client_id)
                        self._ibc_config = config_dict
                        
                        if not self._maintenance_task:
                            self._maintenance_task = asyncio.create_task(self._connection_maintenance_loop())
                else:
                    await self._ib.connectAsync(host, port, clientId=client_id)
                
                self._connected = True
                self._host = host
                self._port = port
                self._client_id = client_id
                
                # Register global error handler if not already registered
                if not self._error_handler_registered:
                    self._ib.errorEvent += self._on_ib_error
                    self._error_handler_registered = True
                    self._logger.info("Registered global error dispatcher")
                
                self._logger.info(f"Successfully connected to IB at {host}:{port}")
                return self._ib
            except Exception as e:
                self._logger.error(f"Failed to connect to IB: {e}", exc_info=True)
                self._connected = False
                if self._watchdog:
                    self._watchdog.stop()
                    self._watchdog = None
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
        # Dispatch to the appropriate bot via the error dispatcher
        self._error_dispatcher.dispatch_error(reqId, errorCode, errorString, contract)
    
    def _on_watchdog_started(self, watchdog: Watchdog) -> None:
        """Called when Watchdog starts (Gateway is starting)."""
        self._logger.info(f"Watchdog started - Gateway is starting")
        self._handle_watchdog_event('started')
    
    def _on_watchdog_stopped(self, watchdog: Watchdog) -> None:
        """Called when Watchdog stops (Gateway is stopping)."""
        self._logger.info(f"Watchdog stopped - Gateway is stopping")
        self._handle_watchdog_event('stopped')
    
    def _on_watchdog_starting(self, watchdog: Watchdog) -> None:
        """Called when Watchdog is about to start Gateway."""
        self._logger.info(f"Watchdog is starting Gateway...")
        self._handle_watchdog_event('starting')
    
    def _on_watchdog_stopping(self, watchdog: Watchdog) -> None:
        """Called when Watchdog is about to stop Gateway."""
        self._logger.info(f"Watchdog is stopping Gateway...")
        self._handle_watchdog_event('stopping')
    
    def _handle_watchdog_event(self, event: str) -> None:
        """
        Handle Watchdog events to manage Gateway restart behavior.
        
        During Gateway's scheduled maintenance window, we want to avoid
        triggering restarts that would cause 2FA challenges.
        
        Args:
            event: The Watchdog event type
        """
        if not self._ibc_config:
            return
        
        # Check if we're in Gateway's restart window
        restart_time = self._ibc_config.get('gateway_restart_time', '01:01')
        restart_duration = self._ibc_config.get('gateway_restart_duration_minutes', 5)
        tz_str = self._ibc_config.get('maintain_connection_timezone', 'America/New_York')
        
        if _is_gateway_restart_window(restart_time, restart_duration, tz_str):
            self._logger.info(
                f"Gateway restart window detected ({restart_time}+{restart_duration}min). "
                f"Event: {event} - suppressing automatic restarts"
            )
            # During restart window, we suppress automatic restarts
            # The Gateway will come back online after its maintenance
            if event in ['stopped', 'stopping']:
                self._logger.info(f"Watchdog {event} during restart window - will wait for automatic recovery")
        else:
            self._logger.debug(f"Watchdog event: {event}")
    
    async def disconnect(self) -> None:
        """
        Disconnect the shared IB connection.
        
        Should only be called during framework shutdown.
        """
        async with self._connection_lock:
            if self._watchdog:
                self._logger.info("Stopping Watchdog")
                self._watchdog.stop()
                self._watchdog = None
                
            if self._ib and self._ib.isConnected():
                self._logger.info("Disconnecting shared IB connection")
                
                # Unregister error handler
                if self._error_handler_registered:
                    self._ib.errorEvent -= self._on_ib_error
                    self._error_handler_registered = False
                
                self._ib.disconnect()
                self._connected = False
                self._logger.info("Disconnected from IB")
    
    def _is_in_maintenance_window(self) -> bool:
        if not self._ibc_config:
            return True
            
        trading_days = self._ibc_config.get('trading_days', ["Mon", "Tue", "Wed", "Thu", "Fri"])
        from_time = self._ibc_config.get('maintain_connection_from', "08:00")
        until_time = self._ibc_config.get('maintain_connection_until', "17:00")
        tz_str = self._ibc_config.get('maintain_connection_timezone', "America/New_York")
        
        try:
            tz = pytz.timezone(tz_str)
            now = datetime.now(tz)
            
            # Check day
            day_map = {0: "Mon", 1: "Tue", 2: "Wed", 3: "Thu", 4: "Fri", 5: "Sat", 6: "Sun"}
            current_day = day_map[now.weekday()]
            if current_day not in trading_days:
                return False
                
            # Check time
            current_time = now.time()
            from_h, from_m = map(int, from_time.split(':'))
            until_h, until_m = map(int, until_time.split(':'))
            
            from_t = datetime.strptime(from_time, "%H:%M").time()
            until_t = datetime.strptime(until_time, "%H:%M").time()
            
            return from_t <= current_time <= until_t
        except Exception as e:
            self._logger.error(f"Error checking maintenance window: {e}")
            return True

    async def _connection_maintenance_loop(self) -> None:
        while True:
            try:
                await asyncio.sleep(60) # Check every minute
                if not self._watchdog:
                    break
                    
                in_window = self._is_in_maintenance_window()
                
                # Check if we're in Gateway's restart window
                restart_time = self._ibc_config.get('gateway_restart_time', '04:00')
                restart_duration = self._ibc_config.get('gateway_restart_duration_minutes', 15)
                tz_str = self._ibc_config.get('maintain_connection_timezone', 'America/New_York')
                in_restart_window = _is_gateway_restart_window(restart_time, restart_duration, tz_str)
                
                # Track window state to only start/stop on transitions
                if not hasattr(self, '_was_in_window'):
                    self._was_in_window = True
                    self._was_in_restart_window = in_restart_window

                if in_window and not self._was_in_window:
                    self._logger.info("Entering maintenance window. Starting watchdog...")
                    try:
                        self._watchdog.start()
                    except Exception as e:
                        self._logger.error(f"Error starting watchdog: {e}")
                elif not in_window and self._was_in_window:
                    self._logger.info("Exiting maintenance window. Stopping watchdog...")
                    try:
                        self._watchdog.stop()
                    except Exception as e:
                        self._logger.error(f"Error stopping watchdog: {e}")
                    
                    if self._ib.isConnected():
                        self._ib.disconnect()

                # Handle Gateway restart window
                if in_restart_window and not self._was_in_restart_window:
                    self._logger.info("Entering Gateway restart window. Suppressing watchdog restarts...")
                    # During restart window, the Gateway will restart automatically
                    # We wait for it to come back rather than triggering 2FA challenges
                elif not in_restart_window and self._was_in_restart_window:
                    self._logger.info("Exiting Gateway restart window. Restoring normal watchdog behavior...")
                
                self._was_in_window = in_window
                self._was_in_restart_window = in_restart_window
            except asyncio.CancelledError:
                break
            except Exception as e:
                self._logger.error(f"Error in connection maintenance loop: {e}")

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
