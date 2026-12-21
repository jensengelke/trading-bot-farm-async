import contextlib
import io
import logging
import os
import tempfile
import unittest

from framework.position_manager import PositionManager
import show_db

LOGGER = logging.getLogger("test_show_db")


def add_position(pm, position_id, status, legs, quantity=2):
    version_id = pm.register_bot_version("bot1", {"dte": 0})
    conn = pm._connect()
    try:
        conn.execute(
            "INSERT INTO virtual_positions (position_id, bot_id, bot_version_id, status,"
            " underlying_symbol, quantity, multiplier, opening_order_ref, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (position_id, "bot1", version_id, status, "SPX", quantity, 100.0,
             f"bot1:{position_id}:open", "2026-07-01T09:00:00", "2026-07-01T09:00:00"))
        for leg_id, con_id, ratio, action, right, strike, leg_status in legs:
            conn.execute(
                "INSERT INTO position_legs (position_id, leg_id, con_id, ratio, action, right, strike,"
                " expiry, filled_quantity, remaining_quantity, status, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (position_id, leg_id, con_id, ratio, action, right, strike, "20260702", 0, 0,
                 leg_status, "2026-07-01T09:00:00", "2026-07-01T09:00:00"))
        conn.commit()
    finally:
        conn.close()


class ShowDbSummaryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "test.db")
        self.pm = PositionManager(self.db_path, LOGGER)

    def tearDown(self):
        self.tmp.cleanup()

    def summary(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            show_db.show_open_positions_summary(self.db_path)
        return out.getvalue()

    def test_empty_database(self):
        self.assertIn("No open positions", self.summary())

    def test_open_positions_legs_and_net_quantities(self):
        add_position(self.pm, "p1", "OPEN", [
            ("short_put", 11, 1, "SELL", "PUT", 5000.0, "OPEN"),
            ("long_put", 12, 1, "BUY", "PUT", 4990.0, "OPEN"),
        ])
        add_position(self.pm, "p2", "OPEN", [
            ("short_put", 11, 1, "SELL", "PUT", 5000.0, "OPEN"),
        ], quantity=1)
        add_position(self.pm, "p3", "CLOSED", [
            ("short_put", 11, 1, "SELL", "PUT", 5000.0, "CLOSED"),
        ])
        text = self.summary()
        self.assertIn("OPEN POSITIONS (2)", text)
        self.assertNotIn("p3", text)
        self.assertIn("net_qty=-2", text)
        self.assertIn("net_qty=+2", text)
        # conId 11: -2 (p1) + -1 (p2) = -3 ; conId 12: +2
        self.assertIn("5000P conId=11 net_qty=-3", text)
        self.assertIn("4990P conId=12 net_qty=+2", text)

    def test_non_open_legs_not_counted_in_totals(self):
        add_position(self.pm, "p1", "PARTIALLY_EXPIRED", [
            ("short_put", 11, 1, "SELL", "PUT", 5000.0, "EXPIRED"),
            ("long_put", 12, 1, "BUY", "PUT", 4990.0, "OPEN"),
        ], quantity=1)
        text = self.summary()
        self.assertIn("[EXPIRED]", text)
        self.assertNotIn("5000P conId=11 net_qty=-1\n", text.split("NET QUANTITY PER CONTRACT")[1])
        self.assertIn("4990P conId=12 net_qty=+1", text)


if __name__ == "__main__":
    unittest.main()
