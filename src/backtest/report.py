"""Backtest: did the losses go past the VaR as often as they should?

Every saved VaR is put beside what happened on the next trading day (sql/16_backtest.sql).
A day that lost more than the VaR is an exception. Exceptions are not mistakes: a 95% VaR
should have one on about 5 days in 100. Too many means it is too low, too few that it is too high.
Two tests (src/backtest/stats.py) then say whether luck can explain the difference: Kupiec looks at
how many there are, Christoffersen at whether they come one right after another. Then come the traffic
light that bank regulators use, a check of the ES, and all methods side by side.

Run from the project root (about 15 seconds). Do it after every  python -m src.risk.daily_var --load :
    python -m src.backtest.report            (show the results, changes nothing)
    python -m src.backtest.report --load     (also replace the table backtest_result)
"""
import argparse

import pandas as pd
from psycopg2.extras import execute_values

from src.backtest.stats import (LIGHT_DAYS, LUCK_LIMIT, both_tests, christoffersen, es_ratio, exceptions_in_window,
                                grouping_verdict, kupiec, luck_range, next_days, traffic_light, verdict)
from src.db import get_engine
from src.risk.history import LAKH

LEVELS = {"past_var_95": 0.05, "past_var_99": 0.01}     # how often each line should be passed
NAMES = {"past_var_95": "95% VaR", "past_var_99": "99% VaR"}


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


def days_per_year(days: pd.DataFrame) -> pd.Series:
    return pd.to_datetime(days[days.is_main].trade_date).dt.year.value_counts().sort_index()


def odd_years(days: pd.DataFrame) -> pd.DataFrame:
    """Return True for every method and year whose number of exceptions past the 95% VaR luck can't explain."""
    length = days_per_year(days)
    return exceptions_by_year(days, "past_var_95").apply(
        lambda counts: kupiec(counts.to_numpy(), length[counts.name], LEVELS["past_var_95"]) < LUCK_LIMIT)


def results(days: pd.DataFrame) -> pd.DataFrame:
    """Return every result, one row per method, the main one first: the columns of the table backtest_result."""
    days = days.sort_values("trade_date", kind="stable")
    odd, rows = odd_years(days).sum(axis=1), []
    for method in exceptions(days).index:
        own = days[days.method == method]
        row = {"method": method, "is_main": bool(own.is_main.iloc[0]),
               "first_day": own.trade_date.iloc[0], "last_day": own.trade_date.iloc[-1], "days": len(own)}
        passed = [odd[method] == 0]
        for level, share in LEVELS.items():
            past, end = own[level].to_numpy(), level[-3:]                       # _95 or _99
            row |= {"exceptions" + end: int(past.sum()),
                    "kupiec_p" + end: float(kupiec(past.sum(), len(past), share)), "number" + end: verdict(past.sum(), len(past), share),
                    "christoffersen_p" + end: christoffersen(past), "grouping" + end: grouping_verdict(past),
                    "both_p" + end: both_tests(past, share)}
            passed += [row["number" + end] == "pass", row["grouping" + end] == "pass", row["both_p" + end] >= LUCK_LIMIT]
        light = exceptions_in_window(own.past_var_99.to_numpy())
        rows.append(row | {"odd_years": int(odd[method]), "passed_all": all(passed),
                           "light_exceptions": int(light[-1]) if len(light) else None,
                           "light": traffic_light(light[-1]) if len(light) else None,
                           "es_ratio": es_ratio(-own.pnl, own.es_975)})
    return pd.DataFrame(rows, dtype=object)         # object keeps Python's own numbers, which the database understands


def replace_table(cursor, days: pd.DataFrame) -> int:
    """Empty the table and fill it again. The caller commits, so it is all or nothing."""
    table = results(days)
    cursor.execute("DELETE FROM backtest_result")
    execute_values(cursor, f"INSERT INTO backtest_result ({', '.join(table.columns)}) VALUES %s", table.to_numpy().tolist())
    cursor.execute("SELECT count(*) FROM backtest_result")
    return cursor.fetchone()[0]


def side_by_side(days: pd.DataFrame) -> pd.DataFrame:
    """Return the results in words, one row per method."""
    table = results(days).set_index("method")
    return pd.DataFrame({
        "number": table.number_95, "in a row": table.grouping_95,
        "both": ["pass" if p_value >= LUCK_LIMIT else "fail" for p_value in table.both_p_95],
        "each year": [f"{odd} odd" if odd else "pass" for odd in table.odd_years],
        "99% VaR": ["pass" if number == grouping == "pass" and p_value >= LUCK_LIMIT else "fail"
                    for number, grouping, p_value in zip(table.number_99, table.grouping_99, table.both_p_99)],
        "light": [light or "-" for light in table.light], "ES": table.es_ratio, "passed": table.passed_all})


def show(days: pd.DataFrame) -> None:
    days = days.sort_values("trade_date", kind="stable")
    main = days[days.is_main].set_index("trade_date")
    marks = {method: "   <- main" for method in main.method.unique()}
    show_counts(days, main, marks)
    show_kupiec(days, len(main), marks)
    show_years(days, marks)
    show_next_days(days, marks)
    show_light(days, main, marks)
    show_worst(main)
    show_es(days, marks)
    show_side_by_side(days, marks)


def show_counts(days: pd.DataFrame, main: pd.DataFrame, marks: dict[str, str]) -> None:
    print(f"Days that lost more than the VaR said, out of {len(main):,} ({main.index[0]} to {main.index[-1]})\n")
    print(f"{'':28} {'past 95% VaR':>13} {'past 99% VaR':>13}")
    print(f"{'expected, if it is right':28} " + " ".join(f"{len(main) * share:13.1f}" for share in LEVELS.values()))
    for method, counts in exceptions(days).iterrows():
        print(f"{method:28} " + " ".join(f"{count:13}" for count in counts) + marks.get(method, ""))


def show_kupiec(days: pd.DataFrame, length: int, marks: dict[str, str]) -> None:
    print(f"\nIs the difference just luck? (Kupiec test)\n"
          f"The p-value is how often luck alone would be this far off. Below {LUCK_LIMIT} it is hard to believe in luck.\n")
    print(f"{'':28} " + " ".join(f"{name:>16}" for name in NAMES.values()))
    print(f"{'exceptions luck can explain':28} " + " ".join(
        f"{'{} to {}'.format(*luck_range(length, share)):>16}" for share in LEVELS.values()))
    for method, counts in exceptions(days).iterrows():
        results = [(kupiec(counts[level], length, share), verdict(counts[level], length, share)) for level, share in LEVELS.items()]
        print(f"{method:28} " + " ".join(f"{p_value:7.3f} {result:>8}" for p_value, result in results) + marks.get(method, ""))


def show_years(days: pd.DataFrame, marks: dict[str, str]) -> None:
    by_year, odd, length = exceptions_by_year(days, "past_var_95"), odd_years(days), days_per_year(days)
    print(f"\n{'Past the 95% VaR, by year':28} " + " ".join(f"{year:6} " for year in by_year.columns))
    print(f"{'days':28} " + " ".join(f"{count:6} " for count in length))
    print(f"{'expected, if it is right':28} " + " ".join(f"{count * LEVELS['past_var_95']:6.1f} " for count in length))
    for method, counts in by_year.iterrows():
        print(f"{method:28} " + " ".join(f"{count:6}{'*' if star else ' '}" for count, star in zip(counts, odd.loc[method]))
              + marks.get(method, ""))
    print("* luck can't explain that year (Kupiec test). About 1 number in 20 gets a star by luck.")


def show_next_days(days: pd.DataFrame, marks: dict[str, str]) -> None:
    print("\nIs the day after a bad day more dangerous? (Christoffersen test)\n"
          "A bad day is one that lost more than the VaR. A good VaR rises after it, so the next day is like any other.\n"
          "The last column asks both questions at once: the right number of bad days, and not one right after another.\n\n"
          "How often the next day was bad too:")
    for level, share in LEVELS.items():
        print(f"\n{NAMES[level]:28} {'after a bad day':>17} {'after a calm day':>17} {'p-value':>10} {'both questions':>23}")
        for method in exceptions(days).index:
            past = days.loc[days.method == method, level].to_numpy()
            n, both = next_days(past), both_tests(past, share)
            print(f"{method:28} {f'{n.bad_again} of {n.after_bad}':>9} {n.bad_again / max(n.after_bad, 1):7.1%} "
                  f"{n.bad_after_calm / max(n.after_calm, 1):17.1%} {christoffersen(past):10.3f} {grouping_verdict(past):<10} "
                  f"{both:7.3f} {'pass' if both >= LUCK_LIMIT else 'fail'}" + marks.get(method, ""))


def show_light(days: pd.DataFrame, main: pd.DataFrame, marks: dict[str, str]) -> None:
    print(f"\nThe traffic light of bank regulators (Basel)\n"
          f"Days in the last {LIGHT_DAYS} that lost more than the 99% VaR: 0 to 4 is green, 5 to 9 yellow, 10 or more red.")
    if len(main) < LIGHT_DAYS:
        print(f"It needs {LIGHT_DAYS} days, and there are {len(main)}.")
        return
    print(f"\n{'':28} {'now':>10} {'highest':>16} {'green':>9} {'yellow':>7} {'red':>7}  of the time")
    for method in exceptions(days).index:
        counts = exceptions_in_window(days.loc[days.method == method, "past_var_99"].to_numpy())
        colours = [traffic_light(count) for count in counts]
        print(f"{method:28} {counts[-1]:3} {colours[-1]:6} {counts.max():9} {traffic_light(counts.max()):6} "
              + " ".join(f"{colours.count(colour) / len(colours):{width}.0%}" for colour, width in [("green", 9), ("yellow", 7), ("red", 7)])
              + marks.get(method, ""))

    colours = [traffic_light(count) for count in exceptions_in_window(main.past_var_99.to_numpy())]
    same = next((back for back, colour in enumerate(reversed(colours)) if colour != colours[-1]), len(colours))
    print(f"\nThe main VaR has been {colours[-1]} since {main.index[-same]}. The days that count today, in lakh rupees:")
    recent = main.iloc[-LIGHT_DAYS:]
    for day, row in recent[recent.past_var_99].iterrows():
        print(f"{day!s:12} lost {-row.pnl / LAKH:6.2f}, VaR {row.var_99 / LAKH:6.2f}")


def show_worst(main: pd.DataFrame) -> None:
    worst = (-main.pnl / main.var_95)[main.past_var_95].nlargest(5)
    if len(worst):
        print(f"\nThe main 95% VaR was furthest off on these days, in lakh rupees\n{'day':12} {'loss':>8} {'VaR':>8}")
        for day, times in worst.items():
            print(f"{day!s:12} {-main.pnl[day] / LAKH:8.2f} {main.var_95[day] / LAKH:8.2f}   {times:.1f} times the VaR")


def show_es(days: pd.DataFrame, marks: dict[str, str]) -> None:
    print("\nWhen it goes wrong, is it as bad as the ES said?\n"
          "The ES is the average loss on the worst 2.5% of the days. So on those days, loss / ES should be 1.0 on average.\n"
          "There are few such days, so luck can move it by up to about 0.2 either way.\n")
    print(f"{'':28} {'worst 2.5% of days':>19} {'worst day of all':>17}")
    for method in exceptions(days).index:
        own = days[days.method == method]
        print(f"{method:28} {es_ratio(-own.pnl, own.es_975):19.2f} {(-own.pnl / own.es_975).max():17.2f}" + marks.get(method, ""))


def show_side_by_side(days: pd.DataFrame, marks: dict[str, str]) -> None:
    table = side_by_side(days)
    print("\nAll methods side by side. The first four columns are about the 95% VaR, the fifth is all three tests at 99%.\n")
    print(f"{'':28} {'number':>9} {'in a row':>10} {'both':>5} {'each year':>10} {'99% VaR':>8} {'light':>7} {'ES':>5}")
    for method, row in table.iterrows():
        print(f"{method:28} {row['number']:>9} {row['in a row']:>10} {row['both']:>5} {row['each year']:>10} {row['99% VaR']:>8} "
              f"{row['light']:>7} {row['ES']:5.2f}" + marks.get(method, ""))
    print(f"\nPassed every test: {'; '.join(table.index[table.passed.astype(bool)]) or 'none'}.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Compare every saved VaR with what happened the next day.")
    parser.add_argument("--load", action="store_true", help="replace the table backtest_result")
    args = parser.parse_args()

    connection = get_engine().raw_connection()
    try:
        with connection.cursor() as cursor:
            days = read_backtest(cursor)
            show(days)
            if not args.load:
                print("\nNothing was saved. Add --load to put the results in the database.")
                return
            saved = replace_table(cursor, days)
        connection.commit()
        print(f"\nSaved {saved} rows in backtest_result.")
    finally:
        connection.close()


if __name__ == "__main__":
    main()
