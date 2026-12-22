import sys
from pathlib import Path
from typing import Any, Dict, Optional, List, Tuple
from datetime import datetime, time, timedelta
import asyncio

# Add parent directory to path to import framework modules
sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from ib_async import IB, Index, Stock, Option, Contract, Order, Trade, ComboLeg
from ib_async import LimitOrder, StopOrder, MarketOrder, OrderStatus
from framework.bot_base import BotBase
from framework.decorators import trace_all_methods
from framework.option_utils import find_option_by_delta
from framework.entry_conditions import EntryConditionEvaluator
from framework.exit_conditions import ExitConditionEvaluator, calculate_position_greeks
from framework.order_service import ROLE_CLOSE, ROLE_OPEN, ROLE_STOP_LOSS, ROLE_TAKE_PROFIT, resolve_fill
import pytz
import uuid

# Import bot config schema
try:
    from bots.strategy.config import StrategyBotConfig, StrategyLegConfig
except ImportError:
    # Fallback if running from different context
    from .config import StrategyBotConfig, StrategyLegConfig


# Poll interval while waiting for the shared connection to come back.
CONNECTION_POLL_SECONDS = 1.0
# At an entry time the bot waits this long for a down connection (Gateway restart, 2FA) before it
# skips the entry. Prices and conditions are evaluated after the wait, so a short delay is harmless.
ENTRY_CONNECTION_WAIT_SECONDS = 300.0
# Slack on top of the planned chase length (wait * (adjustments + 1)) before a still-working order
# is cancelled instead of chased further (covers a short reconnect during a normal chase).
CHASE_DEADLINE_GRACE_SECONDS = 15.0
# Seconds between two evaluations of the exit conditions of the open positions.
EXIT_CHECK_INTERVAL_SECONDS = 60.0


@trace_all_methods
class Bot(BotBase):
    """
    Strategy Bot Implementation.
    
    Places configurable option spreads on various underlyings at scheduled times.
    Supports flexible leg configuration, strike selection, and bracket orders.
    """
    
    def __init__(self, bot_id: str, config: Dict[str, Any], system_config: Any, ib_connection_manager):
        """
        Initialize the Strategy bot.
        
        Args:
            bot_id: Unique identifier for this bot instance
            config: Bot-specific configuration (raw dict)
            system_config: System-wide configuration
            ib_connection_manager: Shared IB connection manager
        """
        super().__init__(bot_id, config, system_config, ib_connection_manager)
        
        # Validate configuration using Pydantic model
        try:
            self.validated_config = StrategyBotConfig(**config)
            self.logger.info("Configuration validated successfully")
        except Exception as e:
            self.logger.error(f"Configuration validation failed: {e}", exc_info=True)
            raise ValueError(f"Invalid configuration for bot {bot_id}: {e}") from e
        
        self.ib: Optional[IB] = None
        self._stop_requested = False
        
        # Orders, fills and virtual positions are persisted by the framework (self.order_service)
        
        # Initialize entry condition evaluator if conditions are configured
        self._entry_condition_evaluator: Optional[EntryConditionEvaluator] = None
        if self.validated_config.entry_conditions:
            # Convert Pydantic models to dicts for the evaluator
            conditions_config = [cond.model_dump() for cond in self.validated_config.entry_conditions]
            self._entry_condition_evaluator = EntryConditionEvaluator(conditions_config, self.logger)
        
        # Initialize exit condition evaluator if conditions are configured
        self._exit_condition_evaluator: Optional[ExitConditionEvaluator] = None
        if self.validated_config.exit_conditions:
            # Convert Pydantic models to dicts for the evaluator
            exit_conditions_config = [cond.model_dump() for cond in self.validated_config.exit_conditions]
            self._exit_condition_evaluator = ExitConditionEvaluator(exit_conditions_config, self.logger)
        
        # Virtual position currently being opened (bracket orders attach to it)
        self._position_id: Optional[str] = None
        # Same position while its entry (chase and brackets) is running: not evaluated for exit
        self._opening_position_id: Optional[str] = None
        self._exit_task: Optional[asyncio.Task] = None
    
    def _on_ib_error(self, reqId: int, errorCode: int, errorString: str, contract: Contract) -> None:
        """
        Handle IB error events for this bot.
        
        This overrides the base class implementation to provide strategy-specific error handling.
        
        Args:
            reqId: Request ID or order ID
            errorCode: IB error code
            errorString: Error message
            contract: Contract the error applies to (or None)
        """
        # Log all errors for debugging (only for this bot's requests)
        if contract:
            self.logger.warning(f"IB Error [reqId={reqId}, code={errorCode}]: {errorString} | Contract: {contract}")
        else:
            self.logger.warning(f"IB Error [reqId={reqId}, code={errorCode}]: {errorString}")
        
    async def start(self) -> None:
        """
        Start the strategy bot.
        
        Runs continuously, executing the trading logic at scheduled times.
        """
        self.logger.info("Starting Strategy bot")
        
        # Get connection parameters from system config
        host = self.system_config.get("connection.host")
        port = self.system_config.get("connection.port")
        client_id = self.system_config.get("connection.client_id")
        
        # Get shared IB connection
        try:
            self.ib = await self.ib_connection_manager.connect(host, port, client_id)
            self.logger.info("Using shared IB connection")
            # Start persisting orders/fills right away so executions of GTC bracket orders
            # placed before a restart are recorded too
            self.order_service.attach(self.ib)
            # Note: Error handling is now automatic via the framework's error dispatcher
        except Exception as e:
            self.logger.error(f"Failed to get IB connection: {e}", exc_info=True)
            raise
        
        if self._exit_condition_evaluator:
            self._exit_task = asyncio.create_task(self._exit_monitor_loop())
        
        # Main loop - run until stop is requested
        while not self._stop_requested:
            try:
                await self._run_scheduled_cycle()
            except Exception as e:
                self.logger.error(f"Error in scheduled cycle: {e}", exc_info=True)
                # Wait before retrying
                await asyncio.sleep(60)
    
    async def _run_scheduled_cycle(self) -> None:
        """
        Run one scheduled cycle: wait for next execution time, then execute trading logic.
        """
        # Get configuration
        entry_days = self.validated_config.entry_days
        entry_times = self.validated_config.entry_times
        timezone_str = self.validated_config.timezone
        
        # Get timezone
        try:
            tz = pytz.timezone(timezone_str)
        except pytz.exceptions.UnknownTimeZoneError as e:
            self.logger.error(f"Invalid timezone '{timezone_str}': {e}")
            raise
        
        # Calculate next execution time
        next_execution = self._calculate_next_execution(entry_days, entry_times, tz)
        
        if not next_execution:
            self.logger.error("Could not calculate next execution time")
            await asyncio.sleep(3600)  # Wait an hour and try again
            return
        
        # Wait until execution time
        now = datetime.now(tz)
        wait_seconds = (next_execution - now).total_seconds()
        self.logger.info(f"Next execution scheduled for {next_execution} ({wait_seconds:.0f} seconds)")
        
        # Wait with periodic checks for stop request
        while wait_seconds > 0 and not self._stop_requested:
            sleep_time = min(10, wait_seconds)  # Check every 10s
            await asyncio.sleep(sleep_time)
            now = datetime.now(tz)
            wait_seconds = (next_execution - now).total_seconds()
        
        if self._stop_requested:
            return
        
        # Execute trading logic
        self.logger.info(f"Executing trading logic at {datetime.now(tz)}")
        await self._execute_trading_logic()
    
    def _calculate_next_execution(self, entry_days: List[str], entry_times: List[str], tz: pytz.timezone) -> Optional[datetime]:
        """
        Calculate the next execution time based on configured days and times.
        
        Args:
            entry_days: List of day names when trades can be entered
            entry_times: List of times in HH:MM format
            tz: Timezone for execution
            
        Returns:
            Next execution datetime, or None if error
        """
        now = datetime.now(tz)
        
        # Map day names to weekday numbers (0=Monday, 6=Sunday)
        day_map = {
            "Monday": 0, "Tuesday": 1, "Wednesday": 2, "Thursday": 3,
            "Friday": 4, "Saturday": 5, "Sunday": 6
        }
        
        entry_weekdays = [day_map[day] for day in entry_days]
        
        # Parse entry times
        parsed_times = []
        for time_str in entry_times:
            try:
                hour, minute = map(int, time_str.split(":"))
                parsed_times.append(time(hour, minute))
            except (ValueError, AttributeError) as e:
                self.logger.error(f"Invalid entry_time format '{time_str}': {e}")
                continue
        
        if not parsed_times:
            return None
        
        # Find next execution time
        candidates = []
        
        # Check today and next 7 days
        for day_offset in range(8):
            check_date = (now + timedelta(days=day_offset)).date()
            check_weekday = check_date.weekday()
            
            # Skip if not a valid entry day
            if check_weekday not in entry_weekdays:
                continue
            
            # Check all entry times for this day
            for entry_time in parsed_times:
                candidate = tz.localize(datetime.combine(check_date, entry_time))
                
                # Only consider future times
                if candidate > now:
                    candidates.append(candidate)
        
        if not candidates:
            return None
        
        # Return the earliest candidate
        return min(candidates)
    
    async def _execute_trading_logic(self) -> None:
        """
        Execute the main trading logic: get option chain, select strikes, monitor prices, place order.
        """
        assert self.ib is not None, "IB connection is not initialized"
        
        if not await self._wait_for_connection(ENTRY_CONNECTION_WAIT_SECONDS):
            self.logger.error(
                f"IB connection is down at entry time (waited {ENTRY_CONNECTION_WAIT_SECONDS:g}s): "
                "skipping this entry"
            )
            return
        
        try:
            # Step 1: Get and qualify underlying contract
            underlying = await self._get_underlying_contract()
            if not underlying:
                self.logger.error("Failed to get underlying contract")
                return
            
            # Step 2: Get current underlying price
            current_price = await self._get_underlying_price(underlying)
            if not current_price:
                self.logger.error("Failed to get underlying price")
                return
            
            self.logger.info(f"Current {self.validated_config.underlying_symbol} price: {current_price:.2f}")
            
            # Step 2.5: Check entry conditions if configured
            if self._entry_condition_evaluator:
                conditions_met = await self._entry_condition_evaluator.evaluate_all(
                    self.ib, underlying, current_price
                )
                if not conditions_met:
                    if getattr(self.validated_config, "test_mode", False):
                        self.logger.info("Entry conditions not met, but test_mode is true - continuing")
                    else:
                        self.logger.info("Entry conditions not met - skipping trade")
                        return
            
            # Step 3: Find expiration date
            expiration = await self._find_expiration(underlying)
            if not expiration:
                self.logger.error("Failed to find suitable expiration")
                return
            
            self.logger.info(f"Selected expiration: {expiration}")
            
            # Step 4: Determine strikes for all legs
            leg_strikes = await self._determine_leg_strikes(underlying, expiration, current_price)
            if not leg_strikes:
                self.logger.error("Failed to determine leg strikes")
                return
            
            # Step 5: Create option contracts for all legs
            option_contracts = await self._create_option_contracts(expiration, leg_strikes)
            if not option_contracts:
                self.logger.error("Failed to create option contracts")
                return
            
            # Step 6: Get minTick for combo contract
            min_tick = await self._get_combo_min_tick(option_contracts)
            if min_tick is None:
                self.logger.error("Failed to get combo minTick")
                return
            
            # Step 7: Monitor mid prices
            limit_price = await self._monitor_mid_prices(option_contracts)
            if limit_price is None:
                self.logger.error("Failed to determine limit price")
                return
            
            # Step 8: Apply min/max premium constraints
            limit_price = self._apply_premium_constraints(limit_price)
            
            # Step 9: Round to minTick
            limit_price = self._round_to_min_tick(limit_price, min_tick)
            
            self.logger.info(f"Final limit price: {limit_price:.2f}")
            
            # Step 10: Place strategy order
            if getattr(self.validated_config, "test_mode", False):
                self.logger.info("TEST MODE: Skipping order placement.")
                self.logger.info("Selected contracts:")
                for leg_config, contract in option_contracts:
                    self.logger.info(f"  {leg_config.name}: {contract.localSymbol} ({leg_config.ratio} {leg_config.right} @ {contract.strike})")
                self.logger.info(f"Target limit price: {limit_price:.2f}")
                return
            
            await self._place_strategy_order(option_contracts, limit_price, min_tick)
            
        except Exception as e:
            self.logger.error(f"Error executing trading logic: {e}", exc_info=True)
    
    async def _get_underlying_contract(self) -> Optional[Contract]:
        """
        Get and qualify the underlying contract.
        
        Returns:
            Qualified underlying contract, or None if error
        """
        assert self.ib is not None, "IB connection is not initialized"
        
        try:
            underlying_type = self.validated_config.underlying_type
            symbol = self.validated_config.underlying_symbol
            exchange = self.validated_config.underlying_exchange
            
            if underlying_type == "Index":
                contract = Index(symbol, exchange, "USD")
            else:  # Stock
                contract = Stock(symbol, exchange, "USD")
            
            qualified = await self.ib.qualifyContractsAsync(contract)
            
            if not qualified or not isinstance(qualified[0], Contract):
                self.logger.error(f"Failed to qualify {underlying_type} contract for {symbol}")
                return None
            
            self.logger.info(f"Qualified {underlying_type} contract: {symbol}")
            return qualified[0]
            
        except Exception as e:
            self.logger.error(f"Error getting underlying contract: {e}", exc_info=True)
            return None
    
    async def _get_underlying_price(self, underlying: Contract) -> Optional[float]:
        """
        Get current price of the underlying.
        
        Args:
            underlying: Qualified underlying contract
            
        Returns:
            Current price, or None if error
        """
        assert self.ib is not None, "IB connection is not initialized"
        import math
        
        try:
            ticker = self.ib.reqMktData(underlying, "", False, False)
            
            # Wait for market data with retries
            for _ in range(5):
                await asyncio.sleep(1)
                # Check for valid price (last or close, and not NaN)
                if ticker.last and ticker.last > 0 and not math.isnan(ticker.last):
                    break
                elif ticker.close and ticker.close > 0 and not math.isnan(ticker.close):
                    # Use close price if last is not available (e.g. pre-market or illiquid)
                    ticker.last = ticker.close
                    break
            
            if not ticker.last or ticker.last <= 0 or math.isnan(ticker.last):
                self.logger.warning(f"Could not get valid current price from ticker: last={ticker.last}, close={ticker.close}")
                self.ib.cancelMktData(underlying)
                return None
            
            price = ticker.last
            self.ib.cancelMktData(underlying)
            return price
            
        except Exception as e:
            self.logger.error(f"Error getting underlying price: {e}", exc_info=True)
            return None
    
    async def _find_expiration(self, underlying: Contract) -> Optional[str]:
        """
        Find the appropriate expiration date based on DTE configuration.
        
        Args:
            underlying: Qualified underlying contract
            
        Returns:
            Expiration date in YYYYMMDD format, or None if not found
        """
        assert self.ib is not None, "IB connection is not initialized"
        
        try:
            symbol = self.validated_config.underlying_symbol
            underlying_type = self.validated_config.underlying_type
            dte = self.validated_config.dte
            use_exact_dte = self.validated_config.use_exact_dte
            
            # Get option chains
            sec_type = "IND" if underlying_type == "Index" else "STK"
            chains = await self.ib.reqSecDefOptParamsAsync(symbol, "", sec_type, underlying.conId)
            
            if not chains:
                self.logger.error(f"No option chains found for {symbol}")
                return None
            
            # Get all available expirations
            all_expirations = set()
            for chain in chains:
                all_expirations.update(chain.expirations)
            
            if not all_expirations:
                self.logger.error("No expirations found in option chains")
                return None
            
            # Calculate target expiration date
            target_date = datetime.now().date() + timedelta(days=dte)
            target_str = target_date.strftime("%Y%m%d")
            
            self.logger.info(f"Target expiration (DTE={dte}): {target_str}")
            
            # If exact DTE required, check if it exists
            if use_exact_dte:
                if target_str in all_expirations:
                    return target_str
                else:
                    self.logger.error(f"Exact DTE {dte} not found (target: {target_str})")
                    return None
            
            # Otherwise, search for closest expiration
            # Try target first, then +1, -1, +2, -2, etc.
            max_offset = 3  # Search up to 3 days away
            
            for offset in range(max_offset + 1):
                # Try positive offset
                if offset > 0:
                    check_date = target_date + timedelta(days=offset)
                    check_str = check_date.strftime("%Y%m%d")
                    if check_str in all_expirations:
                        self.logger.info(f"Found expiration {check_str} (offset: +{offset} days from target)")
                        return check_str
                
                # Try negative offset
                if offset > 0:
                    check_date = target_date - timedelta(days=offset)
                    check_str = check_date.strftime("%Y%m%d")
                    if check_str in all_expirations:
                        self.logger.info(f"Found expiration {check_str} (offset: -{offset} days from target)")
                        return check_str
                
                # Try exact match (offset=0)
                if offset == 0 and target_str in all_expirations:
                    return target_str
            
            self.logger.error(f"No suitable expiration found within {max_offset} days of target")
            return None
            
        except Exception as e:
            self.logger.error(f"Error finding expiration: {e}", exc_info=True)
            return None
    
    async def _determine_leg_strikes(self, underlying: Contract, expiration: str, current_price: float) -> Optional[Dict[str, float]]:
        """
        Determine strikes for all legs based on configuration.
        
        Args:
            underlying: Qualified underlying contract
            expiration: Expiration date in YYYYMMDD format
            current_price: Current underlying price
            
        Returns:
            Dictionary mapping leg name to strike price, or None if error
        """
        assert self.ib is not None, "IB connection is not initialized"
        
        try:
            leg_strikes = {}
            symbol = self.validated_config.underlying_symbol
            underlying_type = self.validated_config.underlying_type
            
            # Get option chains to find available strikes
            sec_type = "IND" if underlying_type == "Index" else "STK"
            chains = await self.ib.reqSecDefOptParamsAsync(symbol, "", sec_type, underlying.conId)
            if not chains:
                self.logger.error(f"No option chains found for {symbol}")
                return None
                
            # Get available strikes from chains for the selected expiration
            available_strikes = set()
            for chain in chains:
                if expiration in chain.expirations:
                    available_strikes.update(chain.strikes)
            
            if not available_strikes:
                self.logger.error(f"No strikes available for expiration {expiration}")
                return None
            
            # First pass: determine strikes for legs with underlying_offset and delta
            for leg_config in self.validated_config.legs:
                if leg_config.strike_selection == "underlying_offset":
                    offset = leg_config.strike_offset if leg_config.strike_offset is not None else 0.0
                    target_strike = current_price + offset
                    # Find the closest available strike
                    strike = min(available_strikes, key=lambda x: abs(x - target_strike))
                    leg_strikes[leg_config.name] = strike
                    self.logger.info(f"Leg '{leg_config.name}': target_strike={target_strike:.2f}, selected_strike={strike:.2f} (underlying_offset={offset})")
                
                elif leg_config.strike_selection == "delta":
                    # Find strike by delta
                    target_delta = leg_config.strike_selection_delta
                    right = "C" if leg_config.right == "call" else "P"
                    
                    # Sort all available strikes
                    all_strikes_sorted = sorted(available_strikes)
                    
                    # Determine primary and alternate strike lists based on option type
                    if right == "P":
                        # For puts, primary search: strikes below current price (descending order)
                        primary_strikes = sorted([s for s in available_strikes if s < current_price], reverse=True)
                        # Alternate search: strikes above current price (ascending order)
                        alternate_strikes = sorted([s for s in available_strikes if s >= current_price])
                    else:
                        # For calls, primary search: strikes above current price (ascending order)
                        primary_strikes = sorted([s for s in available_strikes if s > current_price])
                        # Alternate search: strikes below current price (descending order)
                        alternate_strikes = sorted([s for s in available_strikes if s <= current_price], reverse=True)
                    
                    if not primary_strikes:
                        self.logger.error(f"No suitable strikes found for {right} options")
                        return None
                    
                    # Use shared utility function to find strike by delta
                    strike = await find_option_by_delta(
                        self.ib, self.logger, primary_strikes, alternate_strikes, symbol, expiration, right, target_delta, current_price
                    )
                    
                    if not strike:
                        self.logger.error(f"Could not find strike with delta ~{target_delta} for leg '{leg_config.name}'")
                        return None
                    
                    leg_strikes[leg_config.name] = strike
                    self.logger.info(f"Leg '{leg_config.name}': strike={strike:.2f} (delta={target_delta})")
            
            # Second pass: determine strikes for legs with leg_offset
            for leg_config in self.validated_config.legs:
                if leg_config.strike_selection == "leg_offset":
                    parent_name = leg_config.strike_selection_parent
                    if parent_name not in leg_strikes:
                        self.logger.error(f"Parent leg '{parent_name}' not found for leg '{leg_config.name}'")
                        return None
                    
                    parent_strike = leg_strikes[parent_name]
                    offset = leg_config.strike_offset if leg_config.strike_offset is not None else 0.0
                    target_strike = parent_strike + offset
                    # Find the closest available strike
                    strike = min(available_strikes, key=lambda x: abs(x - target_strike))
                    leg_strikes[leg_config.name] = strike
                    self.logger.info(f"Leg '{leg_config.name}': target_strike={target_strike:.2f}, selected_strike={strike:.2f} (leg_offset={offset} from '{parent_name}')")
            
            return leg_strikes
            
        except Exception as e:
            self.logger.error(f"Error determining leg strikes: {e}", exc_info=True)
            return None
    
    def _round_to_valid_strike(self, strike: float) -> float:
        """
        Round strike to nearest valid increment.
        
        For most options, strikes are in 5-point or 1-point increments.
        This uses 5-point increments for strikes >= 100, 1-point for < 100.
        
        Args:
            strike: Raw strike price
            
        Returns:
            Rounded strike price
        """
        if strike >= 100:
            # Round to nearest 5
            return round(strike / 5) * 5
        else:
            # Round to nearest 1
            return round(strike)
    
    async def _create_option_contracts(self, expiration: str, leg_strikes: Dict[str, float]) -> Optional[List[Tuple[StrategyLegConfig, Contract]]]:
        """
        Create and qualify option contracts for all legs.
        
        Args:
            expiration: Expiration date in YYYYMMDD format
            leg_strikes: Dictionary mapping leg name to strike price
            
        Returns:
            List of tuples (leg_config, qualified_contract), or None if error
        """
        assert self.ib is not None, "IB connection is not initialized"
        
        try:
            symbol = self.validated_config.underlying_symbol
            option_contracts = []
            
            for leg_config in self.validated_config.legs:
                strike = leg_strikes[leg_config.name]
                right = "C" if leg_config.right == "call" else "P"
                
                # Create option contract
                option = Option(symbol, expiration, strike, right, "SMART", currency="USD")
                
                # Log contract details before qualification
                self.logger.debug(f"Attempting to qualify option for leg '{leg_config.name}': {symbol} {expiration} {strike} {right} SMART USD")
                
                # Specify trading class for SPX options to avoid ambiguity
                if symbol == "SPX":
                    option.tradingClass = "SPXW"
                    self.logger.debug(f"Set tradingClass='SPXW' for SPX option to resolve ambiguity")

                # Qualify contract
                qualified = await self.ib.qualifyContractsAsync(option)
                
                # Log detailed qualification result
                self.logger.debug(f"Qualification result for leg '{leg_config.name}': qualified={qualified}, type={type(qualified)}, len={len(qualified) if qualified else 0}")
                
                if not qualified or qualified[0] is None:
                    # If it failed, try without trading class or with "SPX"
                    self.logger.warning(f"Qualification failed with SPXW for leg '{leg_config.name}', trying alternative...")
                    option.tradingClass = ""
                    qualified = await self.ib.qualifyContractsAsync(option)
                    
                    if not qualified or qualified[0] is None:
                        self.logger.error(f"Failed to qualify option contract for leg '{leg_config.name}': qualifyContractsAsync returned empty list or None")
                        self.logger.error(f"  Contract details: symbol={symbol}, expiration={expiration}, strike={strike}, right={right}, exchange=SMART, currency=USD")
                        return None
                
                # Handle ambiguous contracts (multiple matches)
                if len(qualified) > 1:
                    self.logger.warning(f"Ambiguous contract for leg '{leg_config.name}': {len(qualified)} matches found")
                    # For SPX options, always prefer SPXW (weekly options)
                    preferred_trading_class = "SPXW"
                    self.logger.info(f"Preferring trading class: {preferred_trading_class}")
                    
                    # Try to find contract with preferred trading class
                    selected_contract = None
                    for contract in qualified:
                        if hasattr(contract, 'tradingClass') and contract.tradingClass == preferred_trading_class:
                            selected_contract = contract
                            self.logger.info(f"Selected contract with trading class {preferred_trading_class}: {contract.localSymbol}")
                            break
                    
                    # If preferred not found, use first contract
                    if selected_contract is None:
                        selected_contract = qualified[0]
                        self.logger.warning(f"Preferred trading class {preferred_trading_class} not found, using first contract: {selected_contract.localSymbol if hasattr(selected_contract, 'localSymbol') else selected_contract}")
                    
                    qualified_contract = selected_contract
                else:
                    qualified_contract = qualified[0]
                
                if not isinstance(qualified_contract, Contract):
                    self.logger.error(f"Failed to qualify option contract for leg '{leg_config.name}': result is not a Contract instance")
                    self.logger.error(f"  Result type: {type(qualified_contract)}, Result value: {qualified_contract}")
                    self.logger.error(f"  Contract details: symbol={symbol}, expiration={expiration}, strike={strike}, right={right}, exchange=SMART, currency=USD")
                    return None
                
                option_contracts.append((leg_config, qualified_contract))
                self.logger.info(f"Qualified option for leg '{leg_config.name}': {symbol} {expiration} {strike} {right}")
            
            return option_contracts
            
        except Exception as e:
            self.logger.error(f"Error creating option contracts: {e}", exc_info=True)
            return None
    
    async def _monitor_mid_prices(self, option_contracts: List[Tuple[StrategyLegConfig, Contract]]) -> Optional[float]:
        """
        Monitor mid prices for all legs and calculate mean mid price for the combo.
        
        Args:
            option_contracts: List of tuples (leg_config, contract)
            
        Returns:
            Mean mid price for the combo, or None if error
        """
        assert self.ib is not None, "IB connection is not initialized"
        
        try:
            monitoring_period = self.validated_config.mid_price_monitoring_period
            self.logger.info(f"Monitoring mid prices for {monitoring_period} seconds")
            
            # Subscribe to market data for all legs
            tickers = []
            for leg_config, contract in option_contracts:
                ticker = self.ib.reqMktData(contract, "", False, False)
                tickers.append((leg_config, ticker))
            
            # Wait for initial data
            await asyncio.sleep(2)
            
            # Collect mid prices over the monitoring period
            combo_mid_prices = []
            start_time = asyncio.get_event_loop().time()
            
            while (asyncio.get_event_loop().time() - start_time) < monitoring_period:
                # A dropped connection freezes the tickers: do not trade on stale prices
                if not self.ib.isConnected():
                    self.logger.error("IB connection lost while monitoring mid prices: skipping this entry")
                    return None
                
                # Calculate combo mid price
                combo_mid = 0.0
                valid = True
                
                for leg_config, ticker in tickers:
                    if ticker.bid and ticker.ask and ticker.bid > 0 and ticker.ask > 0:
                        leg_mid = (ticker.bid + ticker.ask) / 2
                        # Apply ratio (negative for sell, positive for buy)
                        combo_mid += leg_mid * leg_config.ratio
                    else:
                        valid = False
                        break
                
                # Only include valid prices that are non-negative
                if valid:
                    combo_mid_prices.append(combo_mid)
                    self.logger.debug(f"Combo mid price: {combo_mid:.2f}")
                
                await asyncio.sleep(1)  # Sample every second
            
            # Cancel market data subscriptions
            for _, ticker in tickers:
                self.ib.cancelMktData(ticker.contract)
            
            if not combo_mid_prices:
                self.logger.error("No valid mid prices collected")
                return None
            
            # Calculate mean mid price
            mean_mid = sum(combo_mid_prices) / len(combo_mid_prices)
            self.logger.info(f"Mean mid price: {mean_mid:.2f} (from {len(combo_mid_prices)} samples)")
            
            return mean_mid
            
        except Exception as e:
            self.logger.error(f"Error monitoring mid prices: {e}", exc_info=True)
            return None
    
    async def _get_combo_min_tick(self, option_contracts: List[Tuple[StrategyLegConfig, Contract]]) -> Optional[float]:
        """
        Get the minTick requirement for the combo contract.
        
        For option combos, we use a standard minTick of 0.05 since reqContractDetailsAsync
        for BAG contracts can hang indefinitely with IB API.
        
        Args:
            option_contracts: List of tuples (leg_config, contract)
            
        Returns:
            minTick value (0.05 for option combos)
        """
        # For option combos, use standard minTick of 0.05
        # This is the typical minTick for multi-leg option strategies
        min_tick = 0.05
        self.logger.info(f"Using standard minTick for option combo: {min_tick}")
        return min_tick
    
    def _round_to_min_tick(self, price: float, min_tick: float) -> float:
        """
        Round price to nearest valid minTick increment.
        
        Args:
            price: Raw price
            min_tick: Minimum tick size
            
        Returns:
            Rounded price
        """
        if min_tick <= 0:
            return price
        
        # Round to nearest minTick
        rounded = round(price / min_tick) * min_tick
        
        # Round to avoid floating point precision issues
        # Determine decimal places based on minTick
        if min_tick >= 1:
            decimal_places = 0
        elif min_tick >= 0.1:
            decimal_places = 1
        elif min_tick >= 0.01:
            decimal_places = 2
        else:
            decimal_places = 3
        
        rounded = round(rounded, decimal_places)
        
        self.logger.debug(f"Rounded price {price:.4f} to {rounded:.4f} (minTick={min_tick})")
        
        return rounded
    
    def _apply_premium_constraints(self, limit_price: float) -> float:
        """
        Apply min/max premium constraints to the limit price.
        
        Args:
            limit_price: Calculated limit price
            
        Returns:
            Adjusted limit price
        """
        min_premium = self.validated_config.min_premium
        max_premium = self.validated_config.max_premium
        
        original_price = limit_price
        
        if min_premium is not None and limit_price < min_premium:
            limit_price = min_premium
            self.logger.info(f"Adjusted limit price from {original_price:.2f} to min_premium {limit_price:.2f}")
        
        if max_premium is not None and limit_price > max_premium:
            limit_price = max_premium
            self.logger.info(f"Adjusted limit price from {original_price:.2f} to max_premium {limit_price:.2f}")
        
        return limit_price
    
    async def _place_strategy_order(self, option_contracts: List[Tuple[StrategyLegConfig, Contract]], limit_price: float, min_tick: float) -> None:
        """
        Place the strategy order and monitor for fill, adjusting price if needed.
        
        Args:
            option_contracts: List of tuples (leg_config, contract)
            limit_price: Initial limit price
            min_tick: Minimum tick size for the combo
        """
        assert self.ib is not None, "IB connection is not initialized"
        
        try:
            num_contracts = self.validated_config.num_contracts
            max_adjustments = self.validated_config.max_price_adjustments
            wait_seconds = self.validated_config.price_adjustment_wait_seconds
            
            combo = self._build_combo(option_contracts)
            
            # Create the virtual position this order opens. The framework persists it
            # together with a snapshot of this bot's configuration and assigns the orderRef.
            legs = [
                {
                    "leg_id": leg_config.name,
                    "con_id": contract.conId,
                    "ratio": abs(leg_config.ratio),
                    "action": "SELL" if leg_config.ratio < 0 else "BUY",
                    "right": contract.right,
                    "strike": contract.strike,
                    "expiry": contract.lastTradeDateOrContractMonth,
                }
                for leg_config, contract in option_contracts
            ]
            position = self.order_service.create_position(
                bot_id=self.bot_id,
                bot_config=self.config,
                underlying_symbol=self.validated_config.underlying_symbol,
                legs=legs,
                quantity=num_contracts,
                exit_conditions=[
                    cond.model_dump() for cond in (self.validated_config.exit_conditions or [])
                ],
            )
            self._position_id = position.position_id
            self._opening_position_id = position.position_id
            
            # Create limit order
            order = LimitOrder("BUY", num_contracts, limit_price)
            order.tif = "DAY"
            
            self.logger.info(f"Placing strategy order: {num_contracts} @ {limit_price:.2f}")
            
            # Place order through the framework (assigns orderRef, persists order and fills)
            trade = self.order_service.place_order(
                self.ib, position.position_id, combo, order, ROLE_OPEN
            )
            
            # Monitor for fill with price adjustments. After a long outage the chase must not
            # resume with a stale price: past this deadline a working order is cancelled instead.
            chase_deadline = (
                self._chase_clock() + wait_seconds * (max_adjustments + 1) + CHASE_DEADLINE_GRACE_SECONDS
            )
            adjustments_made = 0
            current_limit = limit_price
            initial_limit = limit_price  # Store initial limit for calculating adjustments
            
            while adjustments_made <= max_adjustments:
                # Wait for fill
                await asyncio.sleep(wait_seconds)
                
                # A dropped connection ends this Trade (ib_async marks it Inactive); after the
                # reconnect IB replays a working order as a new Trade, so look it up again
                refreshed = await self._current_trade(trade)
                if refreshed is None:
                    break
                trade = refreshed
                
                # Check order status
                if trade.orderStatus.status in OrderStatus.DoneStates:
                    if trade.orderStatus.status != "Filled":
                        self.logger.warning(f"Order is in terminal state '{trade.orderStatus.status}', aborting adjustments.")
                    break
                
                if self._chase_clock() > chase_deadline:
                    self.logger.warning("Chase deadline passed (connection was down) - cancelling order")
                    self.order_service.cancel_order(self.ib, trade)
                    break
                
                # If not filled and we can still adjust, adjust price by minTick
                if adjustments_made < max_adjustments:
                    adjustments_made += 1
                    
                    # Calculate new price based on initial limit, not current limit
                    # Determine adjustment direction based on whether this is a credit or debit
                    if initial_limit < 0:
                        # Credit spread - reduce credit (move toward zero, i.e., increase the value)
                        current_limit = initial_limit + (min_tick * adjustments_made)
                    else:
                        # Debit spread - increase debit (willing to pay more to get filled)
                        current_limit = initial_limit + (min_tick * adjustments_made)
                    
                    # Apply premium constraints
                    current_limit = self._apply_premium_constraints(current_limit)
                    
                    # Round to minTick to ensure valid price
                    current_limit = self._round_to_min_tick(current_limit, min_tick)
                    
                    self.logger.info(f"Order not filled - adjusting price to {current_limit:.2f} (adjustment {adjustments_made}/{max_adjustments})")
                    
                    # Modify order
                    self.order_service.modify_order(self.ib, trade, limit_price=current_limit)
                else:
                    # Max adjustments reached, cancel order
                    self.logger.warning("Max price adjustments reached - cancelling order")
                    self.order_service.cancel_order(self.ib, trade)
                    break
            
            # Log final status
            final_status = trade.orderStatus.status
            if final_status == "Filled":
                # IB reports an order that filled while the connection was down without a price
                # in orderStatus; the executions in trade.fills carry it
                _, fill_price = resolve_fill(trade)
                if not fill_price:
                    self.logger.critical(
                        f"Order {trade.order.orderRef} is filled but its fill price is unknown: "
                        "bracket orders NOT placed, protect the position manually"
                    )
                    return
                self.logger.info(f"Order filled at {fill_price:.2f}")
                
                # Place bracket orders if configured (a connection loss now would lose them)
                await self._wait_for_connection()
                await self._place_bracket_orders(combo, num_contracts, fill_price, min_tick)
            else:
                self.logger.warning(f"Order not filled - final status: {final_status}")
            
        except Exception as e:
            self.logger.error(f"Error placing strategy order: {e}", exc_info=True)
        finally:
            self._opening_position_id = None
    
    def _build_combo(self, option_contracts: List[Tuple[StrategyLegConfig, Contract]]) -> Contract:
        """Build the BAG contract of the strategy; BUY orders open it and SELL orders close it."""
        combo = Contract()
        combo.symbol = self.validated_config.underlying_symbol
        combo.secType = "BAG"
        combo.currency = "USD"
        combo.exchange = "SMART"
        
        combo.comboLegs = []
        for leg_config, contract in option_contracts:
            leg = ComboLeg()
            leg.conId = contract.conId
            leg.ratio = abs(leg_config.ratio)
            leg.action = "SELL" if leg_config.ratio < 0 else "BUY"
            leg.exchange = "SMART"
            combo.comboLegs.append(leg)
        return combo
    
    async def _exit_monitor_loop(self) -> None:
        """Evaluate the exit conditions of this bot's open positions every EXIT_CHECK_INTERVAL_SECONDS."""
        while not self._stop_requested:
            await asyncio.sleep(EXIT_CHECK_INTERVAL_SECONDS)
            try:
                if await self._wait_for_connection():
                    await self._check_exit_conditions()
            except Exception as e:
                self.logger.error(f"Error evaluating exit conditions: {e}", exc_info=True)
    
    async def _check_exit_conditions(self) -> None:
        """
        Evaluate the exit conditions for every open position of this bot and close the ones
        whose conditions are all met.
        """
        assert self.ib is not None, "IB connection is not initialized"
        assert self._exit_condition_evaluator is not None, "No exit conditions configured"
        
        for position in self.order_service.position_manager.get_open_positions(self.bot_id):
            if position.status != "OPEN" or position.position_id == self._opening_position_id:
                continue
            
            # Signed ratios: BUY positive, SELL negative
            legs_data = {
                leg["leg_id"]: {
                    "con_id": leg["con_id"],
                    "ratio": -leg["ratio"] if leg["action"] == "SELL" else leg["ratio"],
                }
                for leg in position.legs
                if leg["status"] == "OPEN"
            }
            greeks = await calculate_position_greeks(self.ib, legs_data, self.logger)
            if greeks is None:
                self.logger.warning(
                    f"Position {position.position_id}: greeks not available, exit conditions not evaluated"
                )
                continue
            
            position_data = {
                "position_id": position.position_id,
                "quantity": position.quantity,
                "entry_price": position.signed_entry_price,
            }
            if await self._exit_condition_evaluator.evaluate_all(self.ib, position_data, greeks):
                self.logger.info(f"Exit conditions met for position {position.position_id}: closing it")
                await self._close_position(position)
    
    async def _position_contracts(self, position) -> Optional[List[Tuple[StrategyLegConfig, Contract]]]:
        """Qualified contracts of a stored position, paired with the leg configuration of the same name."""
        assert self.ib is not None, "IB connection is not initialized"
        leg_configs = {leg_config.name: leg_config for leg_config in self.validated_config.legs}
        option_contracts = []
        for leg in position.legs:
            leg_config = leg_configs.get(leg["leg_id"])
            if leg_config is None:
                self.logger.error(f"Position {position.position_id}: leg '{leg['leg_id']}' is not in the configuration")
                return None
            qualified = await self.ib.qualifyContractsAsync(Contract(conId=leg["con_id"]))
            if not qualified or not isinstance(qualified[0], Contract):
                self.logger.error(f"Position {position.position_id}: could not qualify leg '{leg['leg_id']}'")
                return None
            option_contracts.append((leg_config, qualified[0]))
        return option_contracts
    
    async def _close_position(self, position) -> None:
        """
        Close a position with a SELL limit order on its combo, starting at the current mid price
        and stepping toward the market like the entry chase. The position's stop loss and take
        profit stay in place; the framework cancels them when the close order fills. If the
        order does not fill, the position goes back to OPEN and the next check tries again.
        """
        assert self.ib is not None, "IB connection is not initialized"
        position_manager = self.order_service.position_manager
        
        option_contracts = await self._position_contracts(position)
        if option_contracts is None:
            return
        min_tick = await self._get_combo_min_tick(option_contracts)
        mid_price = await self._monitor_mid_prices(option_contracts)
        if mid_price is None:
            self.logger.error(f"Position {position.position_id}: no mid price, not closing now")
            return
        
        max_adjustments = self.validated_config.max_price_adjustments
        wait_seconds = self.validated_config.price_adjustment_wait_seconds
        limit_price = self._round_to_min_tick(mid_price, min_tick)
        combo = self._build_combo(option_contracts)
        
        position_manager.update_position_status(position.position_id, "EXIT_WORKING")
        trade: Optional[Trade] = None
        try:
            order = LimitOrder("SELL", position.quantity, limit_price)
            order.tif = "DAY"
            self.logger.info(f"Placing close order: SELL {position.quantity} @ {limit_price:.2f}")
            trade = self.order_service.place_order(self.ib, position.position_id, combo, order, ROLE_CLOSE)
            
            for adjustment in range(max_adjustments + 1):
                await asyncio.sleep(wait_seconds)
                refreshed = await self._current_trade(trade)
                if refreshed is None:
                    break
                trade = refreshed
                if trade.orderStatus.status in OrderStatus.DoneStates:
                    break
                if adjustment < max_adjustments:
                    # SELL: a lower price is easier to fill
                    limit_price = self._round_to_min_tick(limit_price - min_tick, min_tick)
                    self.logger.info(
                        f"Close order not filled - adjusting price to {limit_price:.2f} "
                        f"(adjustment {adjustment + 1}/{max_adjustments})"
                    )
                    self.order_service.modify_order(self.ib, trade, limit_price=limit_price)
                else:
                    self.logger.warning("Max price adjustments reached - cancelling close order")
                    self.order_service.cancel_order(self.ib, trade)
        except Exception as e:
            self.logger.error(f"Error closing position {position.position_id}: {e}", exc_info=True)
        
        if trade is not None and trade.orderStatus.status == "Filled":
            _, fill_price = resolve_fill(trade)
            self.logger.info(f"Position {position.position_id} closed at {fill_price}")
            return
        
        # Not closed: the position is exposed (with its brackets) and is checked again
        current = position_manager.get_position(position.position_id)
        if current is not None and current.status == "EXIT_WORKING":
            position_manager.update_position_status(position.position_id, "OPEN")
        self.logger.warning(f"Position {position.position_id} was not closed; exit conditions are evaluated again")
    
    def _chase_clock(self) -> float:
        """Monotonic seconds, used for the chase deadline."""
        return asyncio.get_running_loop().time()
    
    async def _wait_for_connection(self, timeout: Optional[float] = None) -> bool:
        """
        Wait until the shared IB connection is up again and fully synced.
        
        The reconnect loop of the framework owns reconnecting; this only waits for it.
        
        Args:
            timeout: Seconds to wait, or None to wait until the connection is back
            
        Returns:
            True when connected, False on timeout or when the bot is stopping
        """
        waited = 0.0
        while not self._stop_requested:
            if self.ib_connection_manager.is_connected():
                return True
            if timeout is not None and waited >= timeout:
                return False
            if waited == 0.0:
                self.logger.warning("IB connection is down, waiting for the reconnect")
            await asyncio.sleep(CONNECTION_POLL_SECONDS)
            waited += CONNECTION_POLL_SECONDS
        return False
    
    async def _current_trade(self, trade: Trade) -> Optional[Trade]:
        """
        Return the live Trade of an order, waiting for the connection if it is down.
        
        Returns:
            The Trade currently known to IB under the same orderRef (the same object when the
            connection never dropped), or None if the bot is stopping or IB does not know the order
        """
        if not await self._wait_for_connection():
            return None
        assert self.ib is not None, "IB connection is not initialized"
        order_ref = trade.order.orderRef
        for candidate in self.ib.trades():
            if candidate.order.orderRef == order_ref:
                if candidate is not trade:
                    self.logger.info(
                        f"Order {order_ref} re-attached after reconnect: {candidate.orderStatus.status}"
                    )
                return candidate
        self.logger.error(
            f"Order {order_ref} is unknown to IB after the reconnect (last status "
            f"'{trade.orderStatus.status}'); check the account manually"
        )
        return None
    
    async def _place_bracket_orders(self, combo: Contract, quantity: int, fill_price: float, min_tick: float) -> None:
        """
        Place bracket orders (stop loss and take profit) if configured.
        
        Args:
            combo: Combo contract
            quantity: Number of contracts
            fill_price: Fill price of the opening order
            min_tick: Minimum tick size for the combo
        """
        assert self.ib is not None, "IB connection is not initialized"
        
        try:
            stoploss_factor = self.validated_config.stoploss_factor
            takeprofit_factor = self.validated_config.takeprofit_factor
            
            if stoploss_factor is None and takeprofit_factor is None:
                self.logger.info("No bracket orders configured")
                return
            
            # Determine if this was a credit or debit
            is_credit = fill_price < 0
            
            # Place stop loss order
            if stoploss_factor is not None:
                if is_credit:
                    # Credit: stop loss is at a larger credit (further from zero)
                    # Example: fill at -2.0, factor 2.5 -> stop at -5.0
                    stop_price = fill_price * stoploss_factor
                else:
                    # Debit: stop loss is at a larger value
                    # Example: fill at 2.0, factor 1.5 -> stop at 3.0
                    stop_price = fill_price * (1 + stoploss_factor)
                
                # Round stop price to minTick
                stop_price = self._round_to_min_tick(stop_price, min_tick)
                
                stop_order = StopOrder("SELL", quantity, stop_price)
                stop_order.tif = "GTC"
                stop_order.outsideRth = True  # Allow trigger outside regular trading hours
                
                self.logger.info(f"Placing stop loss order: SELL {quantity} @ STP {stop_price:.2f}")
                self.order_service.place_order(
                    self.ib, self._position_id, combo, stop_order, ROLE_STOP_LOSS
                )
            
            # Place take profit order
            if takeprofit_factor is not None:
                if is_credit:
                    # Credit: take profit is at a smaller credit (closer to zero)
                    # Example: fill at -2.0, factor 0.2 -> profit at -0.4
                    profit_price = fill_price * takeprofit_factor
                else:
                    # Debit: take profit is at a larger value
                    # Example: fill at 2.0, factor 1.6 -> profit at 3.2
                    profit_price = fill_price * takeprofit_factor
                
                # Round profit price to minTick
                profit_price = self._round_to_min_tick(profit_price, min_tick)
                
                profit_order = LimitOrder("SELL", quantity, profit_price)
                profit_order.tif = "GTC"
                profit_order.outsideRth = True  # Allow trigger outside regular trading hours
                self.logger.info(f"Placing take profit order: SELL {quantity} @ LMT {profit_price:.2f}")
                self.order_service.place_order(
                    self.ib, self._position_id, combo, profit_order, ROLE_TAKE_PROFIT
                )
            
        except Exception as e:
            self.logger.error(f"Error placing bracket orders: {e}", exc_info=True)
    
    async def stop(self) -> None:
        """
        Stop the strategy bot.
        """
        self.logger.info("Stopping Strategy bot")
        self._stop_requested = True
        
        if self._exit_task:
            self._exit_task.cancel()
            self._exit_task = None
        
        # Unsubscribe from error events
        if self.ib:
            try:
                self.ib.errorEvent -= self._on_ib_error
                self.logger.debug("Unsubscribed from IB errorEvent")
            except Exception as e:
                self.logger.error(f"Error unsubscribing from errorEvent: {e}", exc_info=True)
        
        # Cancel only non-bracket orders (the framework preserves stop loss / take profit)
        if self.ib:
            try:
                self.order_service.cancel_unprotected_orders(self.ib, self.bot_id)
            except Exception as e:
                self.logger.error(f"Error processing orders during shutdown: {e}", exc_info=True)
        
        # Don't disconnect - the shared connection is managed by the framework
        self.ib = None
        
        self.logger.info("Strategy bot stopped")
