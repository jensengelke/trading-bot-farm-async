import sqlite3
import argparse
import sys

from framework.db_schema import EXPOSED_POSITION_STATUSES


def _signed_leg_quantity(action, ratio, position_quantity):
    """Signed leg quantity: positive for BUY legs, negative for SELL legs."""
    sign = -1 if str(action).upper() == "SELL" else 1
    return sign * int(ratio) * int(position_quantity)


def show_open_positions_summary(db_path):
    """Print open (exposed) positions with their legs and net leg quantities.

    The net quantity of a leg is ``+/- ratio * position quantity`` (BUY positive, SELL negative).
    Legs that are no longer OPEN (expired, exercised, assigned, closed) are shown but not counted
    in the net totals per contract.
    """
    conn = None
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row

        placeholders = ", ".join("?" for _ in EXPOSED_POSITION_STATUSES)
        positions = conn.execute(
            f"SELECT * FROM virtual_positions WHERE status IN ({placeholders}) "
            "ORDER BY bot_id, created_at, position_id",
            EXPOSED_POSITION_STATUSES,
        ).fetchall()

        print("=" * 80)
        print(f"OPEN POSITIONS ({len(positions)})")
        print("=" * 80)
        if not positions:
            print("No open positions")
            return

        net_by_contract = {}
        for pos in positions:
            print(
                f"{pos['position_id']} | bot={pos['bot_id']} | {pos['status']} | "
                f"{pos['underlying_symbol']} x{pos['quantity']} | "
                f"entry={pos['signed_entry_price']} | opened={pos['opening_fill_time'] or '-'}"
            )
            legs = conn.execute(
                "SELECT * FROM position_legs WHERE position_id = ? ORDER BY expiry, strike, right, leg_id",
                (pos["position_id"],),
            ).fetchall()
            if not legs:
                print("    (no legs)")
            for leg in legs:
                net = _signed_leg_quantity(leg["action"], leg["ratio"], pos["quantity"])
                print(
                    f"    {leg['leg_id']:<10} {leg['action']:<4} {leg['expiry']} "
                    f"{leg['strike']:g}{leg['right'][:1]} conId={leg['con_id']} "
                    f"ratio={leg['ratio']} net_qty={net:+d} [{leg['status']}]"
                )
                if leg["status"] == "OPEN":
                    key = (leg["con_id"], leg["expiry"], leg["strike"], leg["right"], pos["underlying_symbol"])
                    net_by_contract[key] = net_by_contract.get(key, 0) + net
            print()

        print("-" * 80)
        print("NET QUANTITY PER CONTRACT (open legs of open positions)")
        for (con_id, expiry, strike, right, symbol), net in sorted(
            net_by_contract.items(), key=lambda item: (item[0][4], item[0][1], item[0][2], item[0][3])
        ):
            print(f"    {symbol} {expiry} {strike:g}{right[:1]} conId={con_id} net_qty={net:+d}")
        print("=" * 80)
    except sqlite3.Error as e:
        print(f"SQLite error: {e}", file=sys.stderr)
        sys.exit(1)
    finally:
        if conn is not None:
            conn.close()


def show_database_info(db_path):
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        
        # Get all tables
        cursor.execute("SELECT name, sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%';")
        tables = cursor.fetchall()
        
        if not tables:
            print(f"No tables found in database: {db_path}")
            return
            
        for table in tables:
            table_name = table['name']
            schema = table['sql']
            
            print("=" * 80)
            print(f"TABLE: {table_name}")
            print("-" * 80)
            print("SCHEMA:")
            print(schema)
            print("-" * 80)
            
            # Get contents
            cursor.execute(f"SELECT * FROM {table_name};")
            rows = cursor.fetchall()
            
            print(f"CONTENTS ({len(rows)} rows):")
            if rows:
                # Print headers
                headers = rows[0].keys()
                header_format = " | ".join(headers)
                print(header_format)
                print("-" * len(header_format))
                # Print rows
                for row in rows:
                    print(" | ".join(str(row[h]) for h in headers))
            else:
                print("Empty table")
            print("=" * 80)
            print()
            
    except sqlite3.Error as e:
        print(f"SQLite error: {e}", file=sys.stderr)
        sys.exit(1)
    finally:
        if 'conn' in locals() and conn is not None:
            conn.close()

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Show schema and contents of a SQLite database")
    parser.add_argument("db_path", help="Path to the SQLite database file")
    parser.add_argument(
        "--summary",
        action="store_true",
        help="Show only open positions with legs and net leg quantities instead of the full dump",
    )
    args = parser.parse_args()

    if args.summary:
        show_open_positions_summary(args.db_path)
    else:
        show_database_info(args.db_path)
