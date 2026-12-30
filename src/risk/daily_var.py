"""Save every day's VaR and ES: the main number, and the other methods beside it.

For each past close, this works out what every method would have said about the next trading day,
from the days up to that close only. Module 4 compares those numbers with what happened next.
It starts on day 251, because the methods need a year to learn from.

Like the replay, it is about TODAY's portfolio. New prices change the portfolio, so every run
replaces the whole table daily_var. Run it after  python -m src.risk.portfolio --load .

Run from the project root (about a minute):
    python -m src.risk.daily_var            (show the newest day, changes nothing)
    python -m src.risk.daily_var --load     (replace the table daily_var)
"""
import argparse
import re

import pandas as pd
from psycopg2.extras import execute_values

from src.db import get_engine
from src.risk.history import LAKH, daily_table, read_history
from src.risk.var import RECENT_DAYS, risk_table
from src.risk.volatility import fit_garch

MAIN_METHOD = "EWMA, filtered"      # the VaR to report. Module 4 may show that another one is better.
REFIT_EVERY = 5                     # days between two GARCH fits; its numbers change slowly


def var_by_day(pnl: pd.Series) -> pd.DataFrame:
    """Return VaR and ES per day and method, for daily profits listed oldest first.

    Each day sees only itself and the days before it. Learning from later days would be cheating.
    """
    if len(pnl) <= RECENT_DAYS:
        raise SystemExit(f"This needs more than {RECENT_DAYS} days of prices, and there are {len(pnl)}.")
    tables, garch = {}, None
    for used in range(RECENT_DAYS + 1, len(pnl) + 1):
        past = pnl.iloc[:used]
        if garch is None or (len(pnl) - used) % REFIT_EVERY == 0:       # counted from the end, so the newest day has a new fit
            garch = fit_garch(past)
        # "All 1,257 days" would be a different name every day.
        tables[past.index[-1]] = risk_table(past, garch).rename(index=lambda method: re.sub(r"^All [\d,]+ days", "All days", method))
    return pd.concat(tables, names=["as_of", "method"])


def replace_table(cursor, days: pd.DataFrame) -> int:
    """Empty the table and fill it again. The caller commits, so it is all or nothing."""
    rows = [(as_of, method, method == MAIN_METHOD, *(round(amount, 2) for amount in amounts))
            for (as_of, method), amounts in zip(days.index, days[["95% VaR", "99% VaR", "97.5% ES"]].to_numpy().tolist())]
    cursor.execute("DELETE FROM daily_var")
    execute_values(cursor, "INSERT INTO daily_var (as_of, method, is_main, var_95, var_99, es_975) VALUES %s", rows, page_size=1000)
    cursor.execute("SELECT count(*) FROM daily_var")
    return cursor.fetchone()[0]


def show(days: pd.DataFrame) -> None:
    lakhs = days / LAKH
    newest = lakhs.index[-1][0]
    print(f"At the close of {newest}, for the next trading day, in lakh rupees\n")
    print(f"{'':28} " + " ".join(f"{column:>9}" for column in lakhs.columns))
    for method, row in lakhs.loc[newest].sort_index(key=lambda names: names != MAIN_METHOD, kind="stable").iterrows():
        print(f"{method:28} " + " ".join(f"{amount:9.2f}" for amount in row) + ("   <- main" if method == MAIN_METHOD else ""))

    main = lakhs.xs(MAIN_METHOD, level="method")["95% VaR"]
    print(f"\nThe main 95% VaR on {len(main):,} days: lowest {main.min():.2f} ({main.idxmin()}), "
          f"highest {main.max():.2f} ({main.idxmax()}), now {main.iloc[-1]:.2f}.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Work out VaR and ES for every day, by every method.")
    parser.add_argument("--load", action="store_true", help="replace the table daily_var")
    args = parser.parse_args()

    connection = get_engine().raw_connection()
    try:
        with connection.cursor() as cursor:
            days = var_by_day(daily_table(read_history(cursor), "holding").sum(axis=1))
            show(days)
            if not args.load:
                print("\nNothing was saved. Add --load to put them in the database.")
                return
            saved = replace_table(cursor, days)
        connection.commit()
        print(f"\nSaved {saved:,} rows in daily_var.")
    finally:
        connection.close()


if __name__ == "__main__":
    main()
