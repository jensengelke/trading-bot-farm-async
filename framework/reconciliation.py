"""
Position Reconciliation

Compares virtual database positions and legs against Interactive Brokers account
positions (``ib.positions()``), detects option expiration, handles manual
broker-side closes, and updates virtual position lifecycles to CLOSED,
PARTIALLY_EXPIRED, or NEEDS_RECONCILIATION.
"""

import asyncio
from dataclasses import dataclass, field
from datetime import datetime
import logging
from typing import Any, Dict, List, Optional, Tuple
import pytz

from ib_async import IB

from framework.db_schema import utc_now
from framework.position_manager import PositionManager, VirtualPosition

NY_TZ = pytz.timezone("America/New_York")


@dataclass
class ReconciliationSummary:
    """Summary of actions taken during a reconciliation pass."""
    expired_legs: List[Tuple[str, str, int]] = field(default_factory=list)  # (position_id, leg_id, con_id)
    closed_positions: List[str] = field(default_factory=list)  # position_ids
    partially_expired_positions: List[str] = field(default_factory=list)  # position_ids
    reconciliation_needed_positions: List[str] = field(default_factory=list)  # position_ids
    unmanaged_broker_positions: Dict[int, float] = field(default_factory=dict)  # con_id -> broker_qty
    discrepancies: Dict[int, Tuple[float, float]] = field(default_factory=dict)  # con_id -> (expected_qty, actual_qty)

    @property
    def has_changes(self) -> bool:
        """True if any position or leg was updated or discrepancies were found."""
        return bool(
            self.expired_legs
            or self.closed_positions
            or self.partially_expired_positions
            or self.reconciliation_needed_positions
            or self.discrepancies
        )


class PositionReconciler:
    """
    Reconciles virtual database positions with broker positions.
    """

    def __init__(
        self,
        position_manager: PositionManager,
        order_service: Any,
        logger: logging.Logger,
    ):
        self.position_manager = position_manager
        self.order_service = order_service
        self.logger = logger
        self._loop_task: Optional[asyncio.Task] = None
        self._stop_event = asyncio.Event()

    def reconcile(
        self, ib: IB, now_dt: Optional[datetime] = None
    ) -> ReconciliationSummary:
        """
        Run a full reconciliation pass against ``ib.positions()``.

        Args:
            ib: Connected IB instance
            now_dt: Reference time for expiration checks (defaults to now in NY timezone)

        Returns:
            ReconciliationSummary with actions taken
        """
        summary = ReconciliationSummary()
        now = now_dt or datetime.now(NY_TZ)
        if now.tzinfo is None:
            now = NY_TZ.localize(now)

        # 1. Fetch broker positions and map net quantity by conId
        broker_positions = ib.positions() if hasattr(ib, "positions") else []
        broker_totals: Dict[int, float] = {}
        for p in broker_positions:
            contract = getattr(p, "contract", None)
            con_id = getattr(contract, "conId", 0) if contract else 0
            if con_id:
                broker_totals[con_id] = broker_totals.get(con_id, 0.0) + float(getattr(p, "position", 0.0))

        # 2. Get all open/exposed positions from DB
        exposed_positions = self.position_manager.get_open_positions()

        # 3. Check expiration for each position's legs
        for pos in exposed_positions:
            legs = self.position_manager.get_position_legs(pos.position_id)
            if not legs:
                continue

            for leg in legs:
                if leg["status"] != "OPEN":
                    continue

                con_id = leg["con_id"]
                is_expired = False

                # Check last_trade_cutoff
                cutoff_str = leg.get("last_trade_cutoff")
                if cutoff_str:
                    try:
                        cutoff_dt = datetime.fromisoformat(cutoff_str)
                        if cutoff_dt.tzinfo is None:
                            cutoff_dt = NY_TZ.localize(cutoff_dt)
                        if now >= cutoff_dt:
                            is_expired = True
                    except ValueError:
                        pass

                # Check expiry string YYYYMMDD
                if not is_expired:
                    expiry_str = leg.get("expiry") or leg.get("expiration")
                    if expiry_str:
                        try:
                            d = datetime.strptime(expiry_str, "%Y%m%d")
                            expiry_dt = NY_TZ.localize(datetime(d.year, d.month, d.day, 16, 0, 0))
                            if now >= expiry_dt:
                                is_expired = True
                        except ValueError:
                            pass

                # If expiry cutoff has passed and broker holds 0, leg expired
                if is_expired and broker_totals.get(con_id, 0.0) == 0.0:
                    self.position_manager.update_leg(
                        pos.position_id, leg["leg_id"], status="EXPIRED", remaining_quantity=0
                    )
                    leg["status"] = "EXPIRED"
                    leg["remaining_quantity"] = 0
                    summary.expired_legs.append((pos.position_id, leg["leg_id"], con_id))
                    self.logger.info(
                        f"Leg {leg['leg_id']} of position {pos.position_id} (conId {con_id}) expired"
                    )

            # Evaluate position status after leg expiry
            open_legs = [l for l in legs if l["status"] == "OPEN"]
            expired_legs = [l for l in legs if l["status"] == "EXPIRED"]
            closed_legs = [l for l in legs if l["status"] == "CLOSED"]

            if len(open_legs) == 0 and len(expired_legs) > 0:
                if pos.status != "CLOSED":
                    pos.status = "CLOSED"
                    pos.closing_fill_time = pos.closing_fill_time or utc_now()
                    self.position_manager.update_position(pos)
                    self._cancel_remaining_orders(pos.position_id)
                    summary.closed_positions.append(pos.position_id)
                    self.logger.info(
                        f"Virtual position {pos.position_id} marked CLOSED (all legs expired/closed)"
                    )
            elif len(expired_legs) > 0 and len(open_legs) > 0:
                if pos.status != "PARTIALLY_EXPIRED":
                    pos.status = "PARTIALLY_EXPIRED"
                    self.position_manager.update_position(pos)
                    summary.partially_expired_positions.append(pos.position_id)
                    self.logger.warning(
                        f"Virtual position {pos.position_id} marked PARTIALLY_EXPIRED "
                        f"({len(expired_legs)} expired legs, {len(open_legs)} open legs)"
                    )

        # 4. Check for manual broker-side close
        # If all open legs of an active position have 0 broker quantity and were not expired
        for pos in self.position_manager.get_open_positions():
            if pos.status not in ("OPEN", "EXIT_CANCEL_PENDING", "EXIT_WORKING", "PARTIALLY_EXPIRED"):
                continue

            legs = self.position_manager.get_position_legs(pos.position_id)
            open_legs = [l for l in legs if l["status"] == "OPEN"]
            if not open_legs:
                continue

            all_zero_at_broker = all(broker_totals.get(l["con_id"], 0.0) == 0.0 for l in open_legs)
            if all_zero_at_broker:
                for l in open_legs:
                    self.position_manager.update_leg(
                        pos.position_id, l["leg_id"], status="CLOSED", remaining_quantity=0
                    )
                pos.status = "CLOSED"
                pos.closing_fill_time = pos.closing_fill_time or utc_now()
                self.position_manager.update_position(pos)
                self._cancel_remaining_orders(pos.position_id)
                summary.closed_positions.append(pos.position_id)
                self.logger.info(
                    f"Virtual position {pos.position_id} was closed on broker; "
                    f"marked CLOSED and cancelled remaining protective orders"
                )

        # 5. Check aggregate net position discrepancies across remaining open positions
        current_open_positions = [
            p for p in self.position_manager.get_open_positions()
            if p.status in ("OPEN", "EXIT_CANCEL_PENDING", "EXIT_WORKING", "PARTIALLY_EXPIRED", "NEEDS_RECONCILIATION")
        ]

        virtual_totals: Dict[int, float] = {}
        con_id_to_positions: Dict[int, List[VirtualPosition]] = {}

        for pos in current_open_positions:
            legs = self.position_manager.get_position_legs(pos.position_id)
            for leg in legs:
                if leg["status"] == "OPEN":
                    con_id = leg["con_id"]
                    rem_qty = leg.get("remaining_quantity")
                    if rem_qty is None or rem_qty == 0:
                        rem_qty = pos.quantity * abs(leg.get("ratio", 1))
                    signed_qty = float(rem_qty) if leg.get("action", "BUY").upper() == "BUY" else -float(rem_qty)
                    virtual_totals[con_id] = virtual_totals.get(con_id, 0.0) + signed_qty
                    if con_id not in con_id_to_positions:
                        con_id_to_positions[con_id] = []
                    if pos.position_id not in [p.position_id for p in con_id_to_positions[con_id]]:
                        con_id_to_positions[con_id].append(pos)

        all_con_ids = set(virtual_totals.keys()) | set(broker_totals.keys())
        for con_id in all_con_ids:
            expected_qty = virtual_totals.get(con_id, 0.0)
            actual_qty = broker_totals.get(con_id, 0.0)
            if expected_qty != actual_qty:
                summary.discrepancies[con_id] = (expected_qty, actual_qty)
                affected_positions = con_id_to_positions.get(con_id, [])
                if affected_positions:
                    for p in affected_positions:
                        if p.status != "NEEDS_RECONCILIATION":
                            p.status = "NEEDS_RECONCILIATION"
                            self.position_manager.update_position(p)
                            if p.position_id not in summary.reconciliation_needed_positions:
                                summary.reconciliation_needed_positions.append(p.position_id)
                            self.logger.critical(
                                f"Position reconciliation discrepancy for conId {con_id}: expected {expected_qty}, "
                                f"broker has {actual_qty}. Set position {p.position_id} to NEEDS_RECONCILIATION"
                            )
                else:
                    summary.unmanaged_broker_positions[con_id] = actual_qty
                    self.logger.warning(
                        f"Broker holds unmanaged position for conId {con_id}: broker quantity {actual_qty}, virtual quantity 0"
                    )

        return summary

    def _cancel_remaining_orders(self, position_id: str) -> None:
        """Cancel open protective orders for a closed position."""
        if hasattr(self.order_service, "_cancel_remaining_orders"):
            self.order_service._cancel_remaining_orders(position_id, "")

    async def run_loop(self, ib: IB, interval_seconds: float = 60.0) -> None:
        """Run periodic reconciliation loop until stopped."""
        self.logger.info(f"Starting position reconciliation loop (interval={interval_seconds}s)")
        while not self._stop_event.is_set():
            try:
                self.reconcile(ib)
            except Exception as e:
                self.logger.error(f"Error in position reconciliation loop: {e}", exc_info=True)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=interval_seconds)
            except asyncio.TimeoutError:
                pass
        self.logger.info("Position reconciliation loop stopped")

    def start_loop(self, ib: IB, interval_seconds: float = 60.0) -> asyncio.Task:
        """Start the periodic reconciliation background task."""
        self.stop_loop()
        self._stop_event.clear()
        self._loop_task = asyncio.create_task(self.run_loop(ib, interval_seconds))
        return self._loop_task

    def stop_loop(self) -> None:
        """Stop the periodic reconciliation background task."""
        self._stop_event.set()
        if self._loop_task and not self._loop_task.done():
            self._loop_task.cancel()
        self._loop_task = None
