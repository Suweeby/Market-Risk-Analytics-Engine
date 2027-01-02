"""Ask the open Power BI report for its numbers and compare them with SQL. Changes nothing.

First open dashboard/RiskDesk.pbip in Power BI Desktop and click Home > Refresh. Windows only.
Run from the project root (about half a minute):
    python -m scripts.check_dashboard
"""
import json
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from pathlib import Path

import pandas as pd

from src.db import get_engine

LAKH = 1e5
HEDGE = "kind IN ('future', 'put')"
CAUSE = """CASE cause WHEN 'nifty' THEN 'NIFTY moved' WHEN 'own' THEN 'Their own moves' WHEN 'time' THEN 'Time passed'
           WHEN 'volatility' THEN 'Volatility changed' ELSE 'Not explained' END"""
DAY, YEAR, HOLDING, SECTOR = "dim_date[trade_date]", "dim_date[year]", "portfolio_position[holding]", "portfolio_position[sector]"
METHOD, TEST, WHY = "backtest_result[method]", "stress_result[test_name]", "pnl_attribution[why]"


def ask(group: str, *measures: str, where: str = "") -> str:
    """A Power BI query: the measures for each value of a column, or one row for everything when group is empty."""
    asked = ", ".join(f'"m{i}", [{name}]' for i, name in enumerate(measures))
    query = f"SUMMARIZECOLUMNS({group}, {asked})" if group else f"ROW({asked})"
    return f"EVALUATE CALCULATETABLE({query}, {where})" if where else f"EVALUATE {query}"


def same(a, b) -> bool:
    if a is None or b is None or isinstance(a, str) or isinstance(b, str):
        return (a or None) == (b or None)           # Power BI gives an empty text where SQL gives NULL
    return abs(a - b) < 1e-6 * max(1, abs(b))


def differences(got: list, expected: list, key: int) -> list:
    """(key, Power BI, SQL) for every row that differs. The first `key` values name a row; rows without any result are skipped."""
    by_key = [{tuple(r[:key]): list(r[key:]) for r in rows if any(v is not None for v in r[key:])} for rows in (got, expected)]
    return [(k, by_key[0].get(k), by_key[1].get(k)) for k in by_key[0].keys() | by_key[1].keys()
            if k not in by_key[0] or k not in by_key[1] or len(by_key[0][k]) != len(by_key[1][k])
            or not all(map(same, by_key[0][k], by_key[1][k]))]


def read(engine, query: str) -> list[tuple]:
    connection = engine.raw_connection()
    try:
        connection.set_session(readonly=True)
        with connection.cursor() as cursor:
            cursor.execute(query)
            return [tuple(float(v) if isinstance(v, Decimal) else str(v) if isinstance(v, date) else v for v in row) for row in cursor]
    finally:
        connection.rollback()
        connection.close()


def comparisons(engine) -> list[tuple[str, str, list, int]]:
    """(name, Power BI query, the same numbers from SQL, how many values name a row)."""
    sql = lambda query: read(engine, query)
    with ThreadPoolExecutor(2) as pool:             # the two slow views, side by side
        replay, tested = pool.map(sql, ["SELECT trade_date, pnl, shares_pnl + gold_pnl FROM v_portfolio_pnl",
                                        "SELECT method, is_main, trade_date, pnl, var_95, var_99, past_var_95, past_var_99 FROM v_backtest"])
    replay = pd.DataFrame(replay, columns=["day", "pnl", "unhedged"]).set_index("day") / LAKH
    tested = pd.DataFrame(tested, columns=["method", "is_main", "day", "pnl", "var_95", "var_99", "past_95", "past_99"])
    tested["year"] = tested["day"].str[:4].astype(int)
    usual, worst_days = replay.std().tolist(), replay["pnl"].nsmallest(8).index.tolist()
    worst_day, newest = worst_days[0], replay.index.max()
    last_year = int(newest[:4]) - 1
    on_worst_day = f"{DAY} = DATE({int(worst_day[:4])}, {int(worst_day[5:7])}, {int(worst_day[8:])})"

    def days(rows):
        """One row per day: profit, both VaRs as losses, and the loss again if it went past the 95% VaR."""
        return [(r.day, r.pnl / LAKH, -r.var_95 / LAKH, -r.var_99 / LAKH, r.pnl / LAKH if r.past_95 else None) for r in rows.itertuples()]

    main = tested[tested["is_main"]]
    main_name = main["method"].iloc[0]
    var, var_99, es, prices_as_of = sql("SELECT var_95/1e5, var_99/1e5, es_975/1e5, as_of FROM daily_var WHERE is_main ORDER BY as_of DESC LIMIT 1")[0]
    value = sql("SELECT sum(value)/1e7 FROM portfolio_position")[0][0]
    out = [
        # Risk summary
        ("risk", ask("", "VaR 95%", "VaR 99%", "ES 97.5%", "VaR 95% of the portfolio", "Part of VaR", "Part of ES", "VaR alone", "Portfolio value", "Prices as of"),
         [(var, var_99, es, var / (value * 100), var, es, None, value, prices_as_of)], 0),
        ("risk by year", ask(YEAR, "VaR 95%", "VaR 99%", "ES 97.5%", "Prices as of"), sql("""SELECT DISTINCT ON (extract(year FROM as_of)) extract(year FROM as_of)::int,
             var_95/1e5, var_99/1e5, es_975/1e5, as_of FROM daily_var WHERE is_main ORDER BY extract(year FROM as_of), as_of DESC"""), 1),
        ("risk by day", ask(DAY, "VaR 95%"), sql("SELECT as_of, var_95/1e5 FROM daily_var WHERE is_main"), 1),
        ("risk, other method", ask("", "VaR 95%", where=f'{METHOD} = "GARCH, filtered"'), [(var,)], 0),
        ("parts of the VaR", ask(HOLDING, "Part of VaR", "Part of ES", "VaR alone", "Portfolio value"),
         sql("SELECT holding, part_var_95/1e5, part_es_975/1e5, own_var_95/1e5, value/1e7 FROM portfolio_position LEFT JOIN var_driver USING (holding)"), 1),
        ("parts by sector", ask(SECTOR, "Part of VaR"), sql("SELECT sector, sum(part_var_95)/1e5 FROM portfolio_position JOIN var_driver USING (holding) GROUP BY 1"), 1),
    ]

    # Backtest
    clicked = tested[(tested["method"] == "All days, normal") & (tested["year"] == last_year)]
    light, light_count = sql("SELECT light, light_exceptions FROM backtest_result WHERE method = 'All days, normal'")[0]
    out += [
        ("methods", ask(METHOD, "Days tested", "Bad days 95%", "Bad days 99%", "Bad days expected 95%", "Bad days expected 99%", "Traffic light", "Traffic light count", "Method shown"),
         sql("SELECT method, days, exceptions_95, exceptions_99, days*0.05, days*0.01, light, light_exceptions, method FROM backtest_result"), 1),
        ("verdicts", ask(f"{METHOD}, backtest_result[verdict]", "Traffic light colour"), sql("""SELECT method,
             CASE WHEN number_95 = 'pass' AND number_99 = 'pass' AND grouping_95 = 'pass' AND grouping_99 = 'pass'
                   AND both_p_95 >= 0.05 AND both_p_99 >= 0.05 AND odd_years = 0 THEN 'Passed' ELSE 'Failed' END,
             CASE light WHEN 'green' THEN '#DDF3E0' WHEN 'yellow' THEN '#FDEFC8' ELSE '#F8D9D9' END FROM backtest_result"""), 2),
        ("click on a method", ask("", "Method shown", "Days tested", "Bad days 95%", "Bad days 99%", "Traffic light", "Traffic light count",
                                  where=f'{METHOD} = "All days, normal", {YEAR} = {last_year}'),
         [("All days, normal", len(clicked), int(clicked["past_95"].sum()), int(clicked["past_99"].sum()), light, light_count)], 0),
        ("bad days by year", ask(YEAR, "Bad days 95%", "Days tested"), [(y, int(g["past_95"].sum()), len(g)) for y, g in main.groupby("year")], 1),
        ("every day", ask(DAY, "Profit of the day", "Loss limit 95%", "Loss limit 99%", "Loss past the limit"), days(main), 1),
        ("every day, other method", ask(DAY, "Profit of the day", "Loss limit 95%", "Loss limit 99%", "Loss past the limit", where=f'{METHOD} = "GARCH, filtered"'),
         days(tested[tested["method"] == "GARCH, filtered"]), 1),
        ("the worst day", ask("", "Profit of the day", "Loss limit 95%", "Loss limit 99%", "Loss past the limit", "Profit by cause", "Method shown", where=on_worst_day),
         [(*days(main[main["day"] == worst_day])[0][1:], replay["pnl"][worst_day], main_name)], 0),
        ("many days stay empty", ask("", "Profit of the day", "Loss limit 95%", "Profit by cause", where=f"{YEAR} = {last_year}"), [], 0),
    ]

    # Stress tests. A * marks a test in which the put's value is an estimate.
    tests = sql(f"""SELECT test || CASE WHEN bool_or(put_estimated) THEN ' *' ELSE '' END, sum(s.pnl)/1e5, sum(s.pnl) FILTER (WHERE NOT {HEDGE})/1e5,
        sum(s.pnl) FILTER (WHERE {HEDGE})/1e5, -sum(s.pnl)/1e5/{var!r}, test, test_no, bool_or(crash_day IS NOT NULL), bool_or(put_estimated)
        FROM stress_result s JOIN portfolio_position USING (holding) GROUP BY test, test_no""")
    worst_crash = min((t for t in tests if t[7]), key=lambda t: t[1])
    shown = [(t[0], t[0], *t[1:4], max(0, t[4])) for t in tests]
    five = ("Test shown", "Result of the test", "Test without hedges", "Test, hedges only", "Test in VaRs")
    biggest_shock = next(t for t in tests if t[5] == "NIFTY falls 20%")
    in_test = lambda test: sql(f"SELECT holding, pnl/1e5 FROM stress_result WHERE test = '{test[5]}'")
    hedges = {name for name, in sql(f"SELECT holding FROM portfolio_position WHERE {HEDGE}")}
    out += [
        ("stress tests", ask("stress_result[test], stress_result[test_no], stress_result[type]", "Stress result", "Stress without hedges", "Stress, hedges only", "Stress in VaRs", "Stress note"),
         [(t[5], t[6], "Real crash" if t[7] else "What-if shock", *t[1:5], "put is an estimate" if t[8] else None) for t in tests], 3),
        ("test shown first", ask("", *five), [next(s[1:] for s in shown if s[0] == worst_crash[0])], 0),
        ("each test clicked", ask(TEST, *five), shown, 1),
        ("holdings in the test", ask(HOLDING, "Result of the test", "Holding colour"),
         [(h, pnl, "#F47230" if h in hedges else "#257DE0") for h, pnl in in_test(worst_crash)], 1),
        ("holdings, test clicked", ask(HOLDING, "Result of the test", where=f'{TEST} = "{biggest_shock[0]}"'), in_test(biggest_shock), 1),
        ("sectors in the test", ask(SECTOR, "Stress result", where=f'stress_result[test] = "{worst_crash[5]}"'),
         sql(f"SELECT sector, sum(s.pnl)/1e5 FROM stress_result s JOIN portfolio_position USING (holding) WHERE test = '{worst_crash[5]}' GROUP BY 1"), 1),
        ("no test, no result", ask("", "Stress result"), [], 0),
    ]

    # Derivatives
    greeks = sql(f"""SELECT sum(delta), sum(delta) FILTER (WHERE NOT {HEDGE}), sum(gamma), sum(vega), sum(theta)
        FROM greek_exposure JOIN portfolio_position USING (holding)""")[0]
    title = sql("SELECT 'Why the portfolio gained or lost on ' || to_char(max(trade_date), 'FMDD Mon YYYY') FROM pnl_attribution")[0][0]
    causes = lambda day: sql(f"SELECT {CAUSE}, sum(pnl)/1e5 FROM pnl_attribution WHERE trade_date = '{day}' GROUP BY 1")
    share = lambda column: sql(f"""WITH part AS (SELECT trade_date, {column} AS k, sum(pnl)::float8 AS pnl FROM pnl_attribution GROUP BY 1, 2),
        total AS (SELECT trade_date, sum(pnl)::float8 AS total FROM pnl_attribution GROUP BY 1)
        SELECT k, regr_slope(pnl, total) FROM part JOIN total USING (trade_date) GROUP BY 1""")
    worst_only = lambda group, columns: (f'EVALUATE SELECTCOLUMNS(FILTER(SUMMARIZECOLUMNS({group}, "w", [One of the worst days], "p", [Profit by cause]), [w] > 0), {columns}, [p])')
    return out + [
        ("derivatives cards", ask("", "Delta", "Delta without hedges", "Gamma", "Vega", "Theta", "Usual daily move", "Usual daily move without hedges", "Day shown", "Profit in the day shown", "Day title"),
         [(*greeks, *usual, newest, replay["pnl"][newest], title)], 0),
        ("Greeks by holding", ask(HOLDING, "Delta", "Gamma", "Vega", "Theta"), sql("SELECT holding, delta, gamma, vega, theta FROM greek_exposure"), 1),
        ("causes, newest day", ask(WHY, "Profit in the day shown"), causes(newest), 1),
        ("causes, day clicked", ask(WHY, "Profit in the day shown", where=on_worst_day), causes(worst_day), 1),
        ("causes, one day", ask(WHY, "Profit by cause", where=on_worst_day), causes(worst_day), 1),
        ("the 8 worst days", worst_only(f"{DAY}, {WHY}", f"{DAY}, {WHY}"),
         sql(f"SELECT trade_date, {CAUSE}, sum(pnl)/1e5 FROM pnl_attribution WHERE trade_date IN ({str(worst_days)[1:-1]}) GROUP BY 1, 2"), 2),
        ("their totals", worst_only(DAY, DAY), [(day, replay["pnl"][day]) for day in worst_days], 1),
        ("ups and downs, by cause", ask(WHY, "Share of the ups and downs"), share(CAUSE), 1),
        ("ups and downs, by holding", ask(HOLDING, "Share of the ups and downs"), share("holding"), 1),
        ("usual daily move", ask("", "Usual daily move", "Usual daily move without hedges", "Share of the ups and downs"), [(*usual, 1.0)], 0),
    ]


def ask_power_bi(queries: dict[str, str]) -> dict:
    """Run the queries in the open report. Each answer is a list of rows, or a text that starts with ERROR."""
    with tempfile.TemporaryDirectory() as folder:
        asked, answered = Path(folder, "queries.json"), Path(folder, "answers.json")
        asked.write_text(json.dumps([{"name": name, "dax": dax} for name, dax in queries.items()]), encoding="utf-8")
        run = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(Path(__file__).with_name("ask_power_bi.ps1")),
                              "-Queries", str(asked), "-Out", str(answered)], capture_output=True, text=True)
        if run.returncode or not answered.exists():
            raise SystemExit((run.stdout + run.stderr).strip() + "\nOpen dashboard/RiskDesk.pbip, click Home > Refresh, and try again.")
        return json.loads(answered.read_text(encoding="utf-8-sig"))


def main() -> None:
    checks = comparisons(get_engine())
    answers = ask_power_bi({name: dax for name, dax, _, _ in checks})
    wrong = 0
    for name, _, expected, key in checks:
        got = answers[name]
        problems = [got] if isinstance(got, str) else differences(got, expected, key)
        wrong += bool(problems)
        print("FAIL" if problems else "PASS", f"{name:26}", f"{len(expected):>5} rows", *problems[:3])
    print(f"\n{len(checks) - wrong} of {len(checks)} comparisons match SQL.")
    sys.exit(bool(wrong))


if __name__ == "__main__":
    main()
