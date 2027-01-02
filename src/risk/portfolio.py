"""Turn the portfolio plan into real positions: what does Rs 10 crore buy at the latest prices?

The plan is portfolio.csv, next to this file. Edit it to change the portfolio:
  share, gold    target = percent of the money
  future, put    target = number of lots; negative means sold
Shares come in whole numbers, so a little is left over. That stays in cash.

The portfolio is bought afresh at the newest prices in the database every time, so
it is always worth Rs 10 crore on the day of the report.
sql/12_portfolio.sql explains the difference between value and exposure.

Every later step replays this portfolio over the past, so --load first checks that the
newest splits and bonuses are in the database (about 25 seconds).

Run from the project root:
    python -m src.risk.portfolio            (show the positions, changes nothing)
    python -m src.risk.portfolio --load     (replace the table portfolio_position)
"""
import argparse
import csv
from collections import defaultdict
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import NamedTuple

from psycopg2.extras import execute_values

from src.db import get_engine
from src.ingest.actions import check_up_to_date

PLAN_FILE = Path(__file__).with_name("portfolio.csv")
CAPITAL = Decimal(100_000_000)      # Rs 10 crore
LAKH = 100_000
BY_PERCENT = {"share", "gold"}
BY_LOTS = {"future", "put"}


class Target(NamedTuple):
    holding: str
    kind: str
    sector: str
    target: Decimal                 # percent of the money, or lots


class Quote(NamedTuple):
    instrument_id: int
    price: Decimal
    moves_with: Decimal             # the price its daily move is measured against: a put uses the NIFTY future's
    lot_size: int | None            # None for shares


class Position(NamedTuple):         # the columns of portfolio_position, in order
    holding: str
    kind: str
    sector: str
    as_of: date
    instrument_id: int | None
    quantity: int | None
    price: Decimal | None
    value: Decimal
    exposure: Decimal


# ---------- the plan ----------

def read_plan(path: Path = PLAN_FILE) -> list[Target]:
    """Read portfolio.csv and refuse a plan that can't be right."""
    with path.open(newline="", encoding="utf-8") as f:
        plan = [Target(row["holding"], row["kind"], row["sector"], Decimal(row["target"])) for row in csv.DictReader(f)]
    names = [t.holding for t in plan]
    if repeated := {name for name in names if names.count(name) > 1}:
        raise ValueError(f"Listed twice: {sorted(repeated)}")
    for t in plan:
        if t.kind not in BY_PERCENT | BY_LOTS:
            raise ValueError(f"{t.holding}: unknown kind {t.kind!r}")
        if t.kind in BY_PERCENT and t.target <= 0:
            raise ValueError(f"{t.holding}: the percentage must be above 0")
        if t.kind in BY_LOTS and t.target % 1:
            raise ValueError(f"{t.holding}: lots must be a whole number")
    if (total := sum(t.target for t in plan if t.kind in BY_PERCENT)) > 100:
        raise ValueError(f"The percentages add up to {total}, more than 100")
    return plan


# ---------- prices ----------

def read_quotes(cursor, plan: list[Target]) -> tuple[date, dict[str, Quote]]:
    """Return the newest day in the database and that day's price of everything in the plan."""
    cursor.execute("SELECT max(trade_date) FROM fact_eq_daily")
    as_of = cursor.fetchone()[0]
    if as_of is None:
        raise SystemExit("There are no prices in the database. Run  python -m src.ingest.load  first.")

    cursor.execute("""
        SELECT s.current_symbol, f.instrument_id, f.close_price, f.close_price, NULL
        FROM fact_eq_daily f
        JOIN v_security s USING (instrument_id)
        WHERE f.trade_date = %(day)s AND s.current_symbol = ANY(%(shares)s)
        UNION ALL
        SELECT 'NIFTY FUT', f.instrument_id, f.settle_price, f.settle_price, f.lot_size
        FROM v_nifty_future v
        JOIN dim_instrument d ON d.symbol = 'NIFTY' AND d.instrument_type = 'FUTIDX' AND d.expiry_date = v.expiry_date
        JOIN fact_fno_daily f ON f.instrument_id = d.instrument_id AND f.trade_date = v.trade_date
        WHERE v.trade_date = %(day)s
        UNION ALL
        SELECT 'NIFTY PUT', f.instrument_id, p.settle_price, p.future_price, f.lot_size
        FROM v_nifty_put p
        JOIN fact_fno_daily f USING (trade_date, instrument_id)
        WHERE p.trade_date = %(day)s""",
        {"day": as_of, "shares": [t.holding for t in plan if t.kind in BY_PERCENT]})
    return as_of, {name: Quote(*details) for name, *details in cursor.fetchall()}


# ---------- positions ----------

def build_positions(plan: list[Target], quotes: dict[str, Quote], as_of: date,
                    capital: Decimal = CAPITAL) -> list[Position]:
    """Buy the plan at these prices. The last position is the cash that is left."""
    positions = []
    for t in plan:
        quote = quotes.get(t.holding)
        if quote is None:
            raise ValueError(f"{t.holding} has no price on {as_of}")
        if t.kind in BY_PERCENT:
            quantity = int(capital * t.target / 100 / quote.price)      # int() rounds down: we can't overspend
        elif quote.lot_size is None:
            raise ValueError(f"{t.holding} has no lot size on {as_of}: NSE publishes it only from 8 Jul 2024")
        else:
            quantity = int(t.target) * quote.lot_size
        value = Decimal(0) if t.kind == "future" else quantity * quote.price
        positions.append(Position(t.holding, t.kind, t.sector, as_of, quote.instrument_id, quantity,
                                  quote.price, value, quantity * quote.moves_with))

    cash = capital - sum(p.value for p in positions)
    if cash < 0:
        raise ValueError(f"The plan costs Rs {-cash:,.2f} more than the Rs {capital:,} available")
    return positions + [Position("CASH", "cash", "Cash", as_of, None, None, None, cash, Decimal(0))]


def replace_table(cursor, positions: list[Position]) -> int:
    """Empty the table and fill it again. The caller commits, so it is all or nothing."""
    cursor.execute("DELETE FROM portfolio_position")
    execute_values(cursor, f"INSERT INTO portfolio_position ({', '.join(Position._fields)}) VALUES %s", positions)
    cursor.execute("SELECT count(*) FROM portfolio_position")
    return cursor.fetchone()[0]


def show(positions: list[Position]) -> None:
    print(f"The portfolio at the prices of {positions[0].as_of}   (1 lakh = 100,000 rupees)\n")
    print(f"{'holding':11} {'sector':15} {'quantity':>9} {'price':>10} {'value, lakh':>12} {'exposure, lakh':>15}")
    for p in positions:
        quantity, price = ("", "") if p.kind == "cash" else (f"{p.quantity:,}", f"{p.price:,.2f}")
        print(f"{p.holding:11} {p.sector:15} {quantity:>9} {price:>10} {p.value / LAKH:12,.2f} {p.exposure / LAKH:15,.2f}")
    print(f"{'TOTAL':47} {sum(p.value for p in positions) / LAKH:12,.2f}\n")

    by_sector = defaultdict(Decimal)
    for p in positions:
        if p.kind in BY_PERCENT:
            by_sector[p.sector] += p.value
    total = sum(p.value for p in positions)
    largest = sorted(by_sector.items(), key=lambda item: -item[1])
    print("By sector: " + ", ".join(f"{sector} {value / total:.0%}" for sector, value in largest))


def main() -> None:
    parser = argparse.ArgumentParser(description="Turn portfolio.csv into positions at the latest prices.")
    parser.add_argument("--load", action="store_true", help="replace the table portfolio_position")
    parser.add_argument("--force", action="store_true", help="go on although the report with splits and bonuses of a trading day is missing")
    args = parser.parse_args()

    plan = read_plan()
    connection = get_engine().raw_connection()
    try:
        with connection.cursor() as cursor:
            as_of, quotes = read_quotes(cursor, plan)
            positions = build_positions(plan, quotes, as_of)
            show(positions)
            if not args.load:
                print("\nNothing was saved. Add --load to put them in the database.")
                return
            print("\nChecking that the newest splits and bonuses are in the database ...", flush=True)
            check_up_to_date(cursor, as_of, force=args.force)
            saved = replace_table(cursor, positions)
        connection.commit()
        print(f"Saved {saved} rows in portfolio_position.")
    finally:
        connection.close()


if __name__ == "__main__":
    main()
