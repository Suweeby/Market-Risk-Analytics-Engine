"""Save the results of Module 5 for Power BI: crashes, shocks, Greeks, and the causes of every day's profit.

It runs the same code as crashes.py, greeks.py, shocks.py and attribution.py, and puts one row per position in
the tables of sql/18_stress.sql. Like the replay, everything is about TODAY's portfolio, so every run replaces all three
tables. Run it after  python -m src.risk.portfolio --load .

Run from the project root (about a minute):
    python -m src.stress.save            (show the totals, changes nothing)
    python -m src.stress.save --load     (replace the tables stress_result, greek_exposure and pnl_attribution)
"""
import argparse
from datetime import date
from pathlib import Path
from typing import Callable

import pandas as pd
import requests
from psycopg2.extras import execute_values

from src.db import get_engine
from src.ingest import download as dl
from src.risk.history import LAKH, read_history
from src.stress import attribution, crashes, greeks, shocks
from src.stress.crashes import CrashDay


def stress_rows(crash: tuple[pd.DataFrame, pd.DataFrame], shock: tuple[pd.DataFrame, pd.DataFrame], as_of: date) -> pd.DataFrame:
    """Put the results of crashes.replay and shocks.run in one table, the crashes first."""
    pnl, used = crash
    names = {day: f"{day} {event}" for day, event in used.event.items()}
    real = pnl.assign(test=pnl.trade_date.map(names), crash_day=pnl.trade_date, nifty_move=pnl.trade_date.map(used.nifty_move),
                      put_estimated=~pnl.trade_date.map(used.is_similar).astype(bool))
    pnl, used = shock
    made_up = pnl.assign(test=pnl.shock, crash_day=None, nifty_move=pnl.shock.map(used.nifty_move), put_estimated=~pnl.shock.map(used.on_list).astype(bool))
    both = pd.concat([real.astype({"crash_day": object}), made_up], ignore_index=True)
    return both.assign(test_no=pd.factorize(both.test)[0] + 1, as_of=as_of)[
        ["test", "test_no", "crash_day", "as_of", "nifty_move", "put_estimated", "holding", "pnl"]]


def greek_rows(positions: pd.DataFrame, beta: pd.Series, put: greeks.Put, as_of: date) -> pd.DataFrame:
    table = greeks.greeks(greeks.reactions(positions, beta, put)).rename_axis("holding").reset_index()
    futures = positions.holding[positions.kind == "future"]
    table["beta"] = table.holding.map(beta.to_dict() | dict.fromkeys(futures, 1.0))
    return table.assign(as_of=as_of)[["holding", "as_of", "beta", "delta", "gamma", "vega", "theta"]]


def work_out(cursor, days: list[CrashDay], get_file: Callable[[date, str], Path]) -> dict[str, pd.DataFrame]:
    """Return the rows for each of the three tables."""
    positions, held, _ = crashes.read_portfolio(cursor)
    cursor.execute("SELECT max(as_of) FROM portfolio_position")
    as_of = cursor.fetchone()[0]
    put, (moves, nifty) = greeks.read_put(cursor), greeks.read_moves(cursor)
    causes = attribution.attribute(read_history(cursor), attribution.read_nifty(cursor), attribution.read_used_puts(cursor),
                                   attribution.read_markets(cursor), positions.set_index("kind").exposure["put"])
    return {"stress_result": stress_rows(crashes.replay(days, positions, held, get_file), shocks.run(shocks.SHOCKS, positions, moves, nifty, put), as_of),
            "greek_exposure": greek_rows(positions, greeks.betas(moves, nifty), put, as_of),
            "pnl_attribution": causes[["trade_date", "holding", "cause", "pnl"]]}


def replace_tables(cursor, tables: dict[str, pd.DataFrame]) -> dict[str, int]:
    """Empty the tables and fill them again. The caller commits, so it is all or nothing. Returns the number of rows in each."""
    saved = {}
    for name, table in tables.items():
        rows = table.astype(object).where(table.notna(), None).to_numpy().tolist()          # an empty cell is NULL, not NaN
        cursor.execute(f"DELETE FROM {name}")
        execute_values(cursor, f"INSERT INTO {name} ({', '.join(table.columns)}) VALUES %s", rows, page_size=5000)
        cursor.execute(f"SELECT count(*) FROM {name}")
        saved[name] = cursor.fetchone()[0]
    return saved


def show(tables: dict[str, pd.DataFrame]) -> None:
    stress, greek, causes = tables["stress_result"], tables["greek_exposure"], tables["pnl_attribution"]
    print(f"Today's portfolio, at the prices of {greek.as_of.iloc[0]}. In lakh rupees\n")
    for test, rows in stress.groupby("test", sort=False):
        print(f"{test:35} {rows.pnl.sum() / LAKH:8.2f}{'   the put is an estimate' if rows.put_estimated.iloc[0] else ''}")
    print("\n" + ", ".join(f"{name} {greek[name].sum() / LAKH:.2f}" for name in ("delta", "gamma", "vega", "theta")))
    days = causes.groupby("trade_date").pnl.sum() / LAKH
    print(f"{len(days):,} days split by cause, {days.index.min()} to {days.index.max()}. The newest: {days.iloc[-1]:.2f}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Work out the results of Module 5 and save them.")
    parser.add_argument("--load", action="store_true", help="replace the tables stress_result, greek_exposure and pnl_attribution")
    args = parser.parse_args()

    session = requests.Session()
    session.headers.update(dl.HEADERS)
    connection = get_engine().raw_connection()
    try:
        with connection.cursor() as cursor:
            tables = work_out(cursor, crashes.read_days(), lambda day, segment: crashes.find_file(day, segment, session))
            show(tables)
            if not args.load:
                print("\nNothing was saved. Add --load to put the results in the database.")
                return
            saved = replace_tables(cursor, tables)
        connection.commit()
        print("\nSaved " + ", ".join(f"{count:,} rows in {name}" for name, count in saved.items()) + ".")
    except dl.DownloadFailed as error:
        raise SystemExit(f"NSE could not be reached ({error}). Wait a while, then run the same command again.")
    finally:
        connection.close()


if __name__ == "__main__":
    main()
