"""Backtest: did the losses go past the VaR as often as they should?

Every saved VaR is put beside what happened on the next trading day (sql/16_backtest.sql).
A day that lost more than the VaR is an exception. Exceptions are not mistakes: a 95% VaR
should have one on about 5 days in 100. Too many means it is too low, too few that it is too high.
The Kupiec test (src/backtest/stats.py) then says whether luck can explain the difference.

Run from the project root (about 15 seconds, changes nothing):
    python -m src.backtest.report
"""
import pandas as pd

from src.backtest.stats import LUCK_LIMIT, kupiec, luck_range, verdict
from src.db import get_engine
from src.risk.history import LAKH

LEVELS = {"past_var_95": 0.05, "past_var_99": 0.01}     # how often each line should be passed


def read_backtest(cursor) -> pd.DataFrame:
    """Return one row per day and method: the VaR, the profit of the next trading day, and whether it was an exception."""
    cursor.execute("SELECT * FROM v_backtest ORDER BY trade_date, method")
    days = pd.DataFrame(cursor.fetchall(), columns=[column[0] for column in cursor.description])
    if days.empty:
        raise SystemExit("There is no saved VaR to test. Run  python -m src.risk.daily_var --load  first.")
    holes = days[days.pnl.isna()]
    if len(holes):
        raise SystemExit(f"{holes.trade_date.iloc[0]} has no profit to compare with. After loading new prices, run  "
                         "python -m src.risk.portfolio --load,  then  python -m src.risk.daily_var --load .")
    return days.astype({"pnl": float, "var_95": float, "var_99": float, "es_975": float, "past_var_95": bool, "past_var_99": bool})


def exceptions(days: pd.DataFrame) -> pd.DataFrame:
    """Return the number of exceptions per method, the main method first."""
    main_first = days.groupby("method").is_main.any().sort_values(ascending=False, kind="stable").index
    return days.groupby("method")[list(LEVELS)].sum().loc[main_first]


def exceptions_by_year(days: pd.DataFrame, level: str) -> pd.DataFrame:
    """Return the same per calendar year, one column per year. A total can hide a bad year behind a quiet one."""
    years = pd.to_datetime(days.trade_date).dt.year.rename("year")
    return days.groupby(["method", years])[level].sum().unstack().loc[exceptions(days).index]


def show(days: pd.DataFrame) -> None:
    main = days[days.is_main].set_index("trade_date")
    marks = {method: "   <- main" for method in main.method.unique()}
    print(f"Days that lost more than the VaR said, out of {len(main):,} ({main.index[0]} to {main.index[-1]})\n")
    print(f"{'':28} {'past 95% VaR':>13} {'past 99% VaR':>13}")
    print(f"{'expected, if it is right':28} " + " ".join(f"{len(main) * share:13.1f}" for share in LEVELS.values()))
    totals = exceptions(days)
    for method, counts in totals.iterrows():
        print(f"{method:28} " + " ".join(f"{count:13}" for count in counts) + marks.get(method, ""))

    print(f"\nIs the difference just luck? (Kupiec test)\n"
          f"The p-value is how often luck alone would be this far off. Below {LUCK_LIMIT} it is hard to believe in luck.\n")
    print(f"{'':28} {'95% VaR':>16} {'99% VaR':>16}")
    print(f"{'exceptions luck can explain':28} " + " ".join(
        f"{'{} to {}'.format(*luck_range(len(main), share)):>16}" for share in LEVELS.values()))
    for method, counts in totals.iterrows():
        results = [(kupiec(counts[level], len(main), share), verdict(counts[level], len(main), share)) for level, share in LEVELS.items()]
        print(f"{method:28} " + " ".join(f"{p_value:7.3f} {result:>8}" for p_value, result in results) + marks.get(method, ""))

    by_year = exceptions_by_year(days, "past_var_95")
    length = pd.to_datetime(main.index.to_series()).dt.year.value_counts()[by_year.columns]
    print(f"\n{'Past the 95% VaR, by year':28} " + " ".join(f"{year:6}" for year in by_year.columns))
    print(f"{'days':28} " + " ".join(f"{count:6}" for count in length))
    print(f"{'expected, if it is right':28} " + " ".join(f"{count * LEVELS['past_var_95']:6.1f}" for count in length))
    for method, counts in by_year.iterrows():
        print(f"{method:28} " + " ".join(f"{count:6}" for count in counts) + marks.get(method, ""))

    worst = (-main.pnl / main.var_95)[main.past_var_95].nlargest(5)
    if len(worst):
        print(f"\nThe main 95% VaR was furthest off on these days, in lakh rupees\n{'day':12} {'loss':>8} {'VaR':>8}")
        for day, times in worst.items():
            print(f"{day!s:12} {-main.pnl[day] / LAKH:8.2f} {main.var_95[day] / LAKH:8.2f}   {times:.1f} times the VaR")


def main() -> None:
    connection = get_engine().raw_connection()
    try:
        with connection.cursor() as cursor:
            show(read_backtest(cursor))
    finally:
        connection.close()


if __name__ == "__main__":
    main()
