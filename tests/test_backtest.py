"""Does the backtest (Module 4) count the right days? Checked on tiny made-up histories.

Run from the project root:  python -m pytest tests/test_backtest.py
"""
from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest
from scipy.stats import binom

from src.backtest import report, stats
from src.risk import history
from src.risk.history import LAKH
from src.risk.var import normal_es
from test_analytics import create_views
from test_risk import full_year     # noqa: F401  (a fixture: a year of prices with a saved portfolio and VaR)

THURSDAY, FRIDAY, MONDAY, TUESDAY = "2025-01-02", "2025-01-03", "2025-01-06", "2025-01-07"


# ---------- 16_backtest.sql ----------

@pytest.fixture
def backtest(cursor):
    """Save a VaR of 100 (95%) and 150 (99%) at each close, add the profits, and read v_backtest back by day."""
    create_views(cursor, "14_daily_var.sql")
    cursor.execute("CREATE TABLE v_portfolio_pnl (trade_date DATE, pnl NUMERIC(16,2))")     # stands in for the replay
    create_views(cursor, "16_backtest.sql")

    def add(profits: dict[str, float | None]) -> dict[str, dict]:
        for day, pnl in profits.items():
            cursor.execute("UPDATE dim_date SET is_trading_day = TRUE WHERE trade_date = %s", (day,))
            cursor.execute("INSERT INTO daily_var VALUES (%s, 'EWMA, filtered', TRUE, 100, 150, 180)", (day,))
            if pnl is not None:
                cursor.execute("INSERT INTO v_portfolio_pnl VALUES (%s, %s)", (day, pnl))
        cursor.execute("SELECT * FROM v_backtest ORDER BY trade_date")
        names = [column[0] for column in cursor.description]
        return {str(row[0]): dict(zip(names, row)) for row in cursor.fetchall()}

    return add


def test_fridays_var_is_judged_by_monday(backtest):
    days = backtest({THURSDAY: 0, FRIDAY: -120, MONDAY: 50})
    assert {day: str(row["as_of"]) for day, row in days.items()} == {FRIDAY: THURSDAY, MONDAY: FRIDAY}
    assert (days[FRIDAY]["pnl"], days[FRIDAY]["past_var_95"]) == (-120, True)
    assert (days[MONDAY]["pnl"], days[MONDAY]["past_var_95"]) == (50, False)    # Friday's loss is not Friday's VaR's fault


@pytest.mark.parametrize("pnl, past_95, past_99", [
    (-100, False, False),           # exactly the VaR is not past it
    (-100.01, True, False),
    (-150, True, False),
    (-150.01, True, True),
    (400, False, False),            # a big profit is never an exception
])
def test_only_a_loss_past_the_line_is_an_exception(backtest, pnl, past_95, past_99):
    day = backtest({THURSDAY: 0, FRIDAY: pnl})[FRIDAY]
    assert (day["past_var_95"], day["past_var_99"]) == (past_95, past_99)


def test_the_newest_var_waits_for_its_day(backtest):
    assert MONDAY in backtest({THURSDAY: 0, FRIDAY: 0, MONDAY: 0})
    assert list(backtest({TUESDAY: -500})) == [FRIDAY, MONDAY, TUESDAY]         # Tuesday's own VaR is still waiting


def test_a_day_without_a_profit_stays_visible_and_stops_the_report(backtest, cursor):
    days = backtest({THURSDAY: 0, FRIDAY: None, MONDAY: -120})
    assert (days[FRIDAY]["pnl"], days[FRIDAY]["past_var_95"]) == (None, None)
    assert days[MONDAY]["past_var_95"]                                          # and Friday is not skipped
    with pytest.raises(SystemExit, match=f"{FRIDAY} has no profit"):
        report.read_backtest(cursor)


def test_nothing_saved_stops_the_report(backtest, cursor):
    backtest({})
    with pytest.raises(SystemExit, match="no saved VaR"):
        report.read_backtest(cursor)


def test_the_real_replay_and_var_line_up(full_year):                            # noqa: F811
    create_views(full_year, "16_backtest.sql")
    days = report.read_backtest(full_year)
    assert len(days) == 8 * 8                                                   # 9 closes with a VaR, so 8 next days, and 8 methods
    assert days.groupby("trade_date").is_main.sum().eq(1).all()

    # The same once more, without the view: move the profits up one day.
    pnl = history.daily_table(history.read_history(full_year), "holding").sum(axis=1)
    assert days.pnl.tolist() == pytest.approx(days.as_of.map(pnl.shift(-1)).tolist())
    assert days.past_var_95.tolist() == (-days.pnl > days.var_95).tolist()


# ---------- src/backtest/stats.py ----------

@pytest.mark.parametrize("exceptions, share, p_value", [
    (57, 0.05, 0.49694), (59, 0.05, 0.34005), (17, 0.01, 0.060933), (12, 0.01, 0.63325), (22, 0.01, 0.0017171)])
def test_kupiec_gives_the_published_answers(exceptions, share, p_value):
    """1,043 days, from https://www.mathworks.com/help/risk/varbacktest.pof.html"""
    assert stats.kupiec(exceptions, 1043, share) == pytest.approx(p_value, rel=1e-4)


def test_the_further_from_the_promise_the_smaller_the_p_value():
    assert stats.kupiec(50, 1000, 0.05) == pytest.approx(1)                     # exactly as promised
    p_values = stats.kupiec(np.arange(1001), 1000, 0.05)                        # 0 and 1,000 exceptions work too
    assert (np.diff(p_values[:51]) >= 0).all() and (np.diff(p_values[50:]) <= 0).all()
    assert p_values[0] < 0.001 and p_values[1000] < 0.001


@pytest.mark.parametrize("share", [0.05, 0.01])
def test_a_good_var_is_rejected_about_1_time_in_20(share):
    lowest, highest = stats.luck_range(1006, share)
    assert stats.kupiec(lowest, 1006, share) >= 0.05 > stats.kupiec(lowest - 1, 1006, share)
    assert stats.kupiec(highest, 1006, share) >= 0.05 > stats.kupiec(highest + 1, 1006, share)
    false_alarms = 1 - (binom.cdf(highest, 1006, share) - binom.cdf(lowest - 1, 1006, share))       # exact, no chi-square
    assert false_alarms == pytest.approx(0.05, abs=0.01)


@pytest.mark.parametrize("exceptions, result", [(0, "too high"), (37, "too high"), (38, "pass"), (64, "pass"), (65, "too low")])
def test_the_verdict_says_what_is_wrong(exceptions, result):
    assert stats.verdict(exceptions, 1006, 0.05) == result


def bad_days(days: int, exceptions: int, pairs: int) -> np.ndarray:
    """Return one True or False per day: this many exceptions, of which `pairs` come right after another one."""
    runs = [[False, True, True]] * pairs + [[False, True]] * (exceptions - 2 * pairs)
    past = [day for run in runs for day in run]
    return np.array(past + [False] * (days - len(past)))


@pytest.mark.parametrize("exceptions, pairs, share, grouping, both", [
    (57, 4, 0.05, 0.61104, 0.69763), (59, 4, 0.05, 0.70981, 0.59194), (59, 3, 0.05, 0.84094, 0.62173),
    (17, 0, 0.01, 0.45268, 0.13031), (12, 0, 0.01, 0.59695, 0.77597), (22, 0, 0.01, 0.32995, 0.0045645)])
def test_christoffersen_gives_the_published_answers(exceptions, pairs, share, grouping, both):
    """1,043 days, from https://www.mathworks.com/help/risk/varbacktest.cc.html"""
    past = bad_days(1043, exceptions, pairs)
    assert stats.christoffersen(past) == pytest.approx(grouping, rel=1e-4)
    assert stats.both_tests(past, share) == pytest.approx(both, rel=1e-4)


def test_the_day_after_is_counted():
    assert stats.next_days([False, True, True, False, False, True]) == (2, 1, 3, 2)     # the last day has no day after
    assert stats.next_days(bad_days(1043, 57, 4)) == (57, 4, 985, 53)


def test_the_order_matters_even_when_the_number_is_right():
    twos, far_apart = bad_days(1000, 50, 25), np.arange(1000) % 20 == 10
    assert twos.sum() == far_apart.sum() == 50
    assert (stats.grouping_verdict(twos), stats.grouping_verdict(far_apart)) == ("grouped", "spread out")
    assert stats.both_tests(twos, 0.05) < 0.001 < stats.kupiec(50, 1000, 0.05)


def test_it_only_sees_the_very_next_day():
    all_in_one_year = np.array([False] * 750 + [False, True, False, False, False] * 50)
    assert stats.grouping_verdict(all_in_one_year) != "grouped"                 # a limit of the test, so the report counts by year too


@pytest.mark.parametrize("past", [[False] * 300, [True] * 300, [False] * 299 + [True]])
def test_nothing_to_group_is_not_suspicious(past):
    assert stats.christoffersen(past) == pytest.approx(1, abs=0.1)
    assert stats.grouping_verdict(past) == "pass"


def test_a_good_var_is_rarely_called_grouped():
    chance = np.random.default_rng(20)
    p_values = np.array([stats.christoffersen(chance.random(1006) < 0.05) for _ in range(2000)])
    assert 0.03 < (p_values < 0.05).mean() < 0.08


def test_the_colours_are_basels():
    """Basel's zones: a good VaR has this many or fewer in up to 95% (green), up to 99.99% (yellow) or more (red) of the cases."""
    for exceptions in range(20):
        chance = binom.cdf(exceptions, 250, 0.01)
        assert stats.traffic_light(exceptions) == ("green" if chance <= 0.95 else "yellow" if chance <= 0.9999 else "red")
    assert binom.sf(4, 250, 0.01) == pytest.approx(0.11, abs=0.005)             # the two chances in the function's description
    assert binom.sf(9, 250, 0.01) == pytest.approx(0.0003, abs=0.0001)


def test_every_250_days_are_counted():
    past = np.zeros(300, dtype=bool)
    past[[0, 249, 250, 299]] = True
    counts = stats.exceptions_in_window(past)
    assert len(counts) == 51                                                    # days 1 to 250, then 2 to 251, ... then 51 to 300
    assert counts[[0, 1, 2, -1]].tolist() == [2, 2, 2, 3]
    assert counts.tolist() == pd.Series(past).rolling(250).sum().dropna().tolist()
    assert (len(stats.exceptions_in_window(past[:249])), len(stats.exceptions_in_window(past[:250]))) == (0, 1)


def test_the_es_is_compared_on_the_worst_days():
    losses, es = np.zeros(80), np.full(80, 20.0)
    losses[[5, 60, 70]], es[60] = [20, 5, 18], 2                                # 5 against an ES of 2 is the worst day
    assert stats.es_ratio(losses, es) == pytest.approx((5 / 2 + 20 / 20) / 2)   # 2.5% of 80 days = 2 days
    assert stats.es_ratio(losses[:30], es[:30]) == pytest.approx(1)             # never fewer than 1 day


def test_a_right_es_gives_a_ratio_of_1():
    size = np.random.default_rng(23).uniform(1, 5, 100_000)                     # calm and wild days
    losses = np.random.default_rng(24).normal(0, size)
    es = normal_es(size, 0.975)
    assert stats.es_ratio(losses, es) == pytest.approx(1, abs=0.02)
    assert stats.es_ratio(losses, es / 1.5) == pytest.approx(1.5, abs=0.03)


# ---------- src/backtest/report.py ----------

def made_up(losses: dict[date, float], methods: dict[str, float]) -> pd.DataFrame:
    """Return the rows of v_backtest for daily losses in lakh and methods with a fixed 95% VaR. The first method is the main one."""
    rows = [dict(trade_date=day, method=method, is_main=method == next(iter(methods)), pnl=-loss * LAKH,
                 var_95=line * LAKH, var_99=2 * line * LAKH, es_975=2.5 * line * LAKH,
                 past_var_95=loss > line, past_var_99=loss > 2 * line)
            for day, loss in losses.items() for method, line in methods.items()]
    return pd.DataFrame(rows)


LOSSES = {date(2024, 12, 30): 5, date(2024, 12, 31): 1, date(2025, 1, 1): 30, date(2025, 1, 2): 12, date(2025, 1, 3): -40}


def test_exceptions_are_counted_per_method_and_year():
    days = made_up(LOSSES, {"steady": 10, "brave": 4})
    assert report.exceptions(days).to_dict("index") == {"steady": {"past_var_95": 2, "past_var_99": 1},
                                                        "brave": {"past_var_95": 3, "past_var_99": 2}}
    assert report.exceptions(days).index[0] == "steady"                         # the main one first, not the alphabet's
    assert report.exceptions_by_year(days, "past_var_95").to_dict("index") == {"steady": {2024: 0, 2025: 2},
                                                                               "brave": {2024: 1, 2025: 2}}


def test_the_report(capsys):
    report.show(made_up(LOSSES, {"steady": 10, "brave": 4}))
    lines = [line.split() for line in capsys.readouterr().out.splitlines()]
    assert ["expected,", "if", "it", "is", "right", "0.2", "0.1"] in lines      # 5% and 1% of the 5 days
    assert ["steady", "2", "1", "<-", "main"] in lines
    assert ["days", "2", "3"] in lines
    assert ["steady", "0", "2*", "<-", "main"] in lines                         # luck can't explain 2 exceptions in 3 days
    worst = lines.index(["2025-01-01", "30.00", "10.00", "3.0", "times", "the", "VaR"])
    assert lines[worst + 1:worst + 3] == [["2025-01-02", "12.00", "10.00", "1.2", "times", "the", "VaR"], []]
    assert ["steady", "1.20", "1.20", "<-", "main"] in lines                    # the ES is 25, and the worst day lost 30


def test_the_report_says_which_method_is_not_just_unlucky(capsys):
    losses = [30] * 12 + [15] * 40 + [8] * 48 + [0] * 900
    days = {date(2023, 1, 1) + timedelta(days=n): loss for n, loss in enumerate(losses)}
    report.show(made_up(days, {"right": 10, "careful": 15, "careless": 5}))     # their 99% VaR is twice as high
    lines = [line.split() for line in capsys.readouterr().out.splitlines()]
    assert ["exceptions", "luck", "can", "explain", "38", "to", "64", "5", "to", "16"] in lines
    assert ["right", "0.773", "pass", "0.538", "pass", "<-", "main"] in lines               # 52 and 12 exceptions
    assert ["careful", "0.000", "too", "high", "0.000", "too", "high"] in lines             # 12 and 0
    assert ["careless", "0.000", "too", "low", "0.000", "too", "low"] in lines              # 100 and 52


def test_the_report_looks_at_the_next_day(capsys):
    past = bad_days(1043, 57, 4)
    days = made_up({date(2023, 1, 1) + timedelta(days=n): 15 * bad for n, bad in enumerate(past)}, {"other": 5, "right": 10})
    days["is_main"] = days.method == "right"
    report.show(days.sample(frac=1, random_state=21))                           # the order of the rows must not matter
    lines = [line.split() for line in capsys.readouterr().out.splitlines()]
    assert ["right", "4", "of", "57", "7.0%", "5.4%", "0.611", "pass", "0.698", "pass", "<-", "main"] in lines
    assert ["right", "0", "of", "0", "0.0%", "0.0%", "1.000", "pass", "0.000", "fail", "<-", "main"] in lines      # 99%: never passed
    assert ["other", "4", "of", "57", "7.0%", "5.4%", "0.611", "pass", "0.000", "fail"] in lines                   # 99%: far too often


def test_the_report_shows_the_traffic_light(capsys):
    losses = np.zeros(500)
    losses[10:20], losses[[300, 310, 320, 330, 340, 499]] = 30, 25              # 10 in the first 250 days, 6 in the last 250
    first = date(2023, 1, 1)
    days = made_up({first + timedelta(days=n): loss for n, loss in enumerate(losses)}, {"right": 10, "careful": 14})
    report.show(days.sample(frac=1, random_state=22))
    printed = capsys.readouterr().out
    rows = [line.split() for line in printed.splitlines()]
    # Of the 251 windows, 11 hold all ten early losses (red) and 5 hold nine to five of them (yellow). It is yellow
    # again from the fifth new loss (day 340), for 160 windows. The other 75 are green.
    assert ["right", "6", "yellow", "10", "red", "30%", "66%", "4%", "<-", "main"] in rows
    assert ["careful", "0", "green", "10", "red", "94%", "2%", "4%"] in rows    # its 99% VaR is 28, so only the 30s are past it
    assert f"yellow since {first + timedelta(days=340)}." in printed
    assert printed.count("lost  25.00, VaR  20.00") == 6 and "lost  30.00" not in printed
    table = report.side_by_side(days)
    assert table["light"].to_dict() == {"right": "yellow", "careful": "green"}  # the newest window; the oldest one is red
    assert table.loc["right", "each year"] == "1 odd"                           # 15 of 365 days in 2023 is fine, 1 of 135 in 2024 is not


def test_the_methods_side_by_side(capsys):
    # 50 losses of 15, spread evenly over 1,000 days: right for a VaR of 10, never past one of 20. Ten of them (30) are past 99%.
    losses = np.zeros(1000)
    losses[np.random.default_rng(25).permutation(1000)[:50]] = 15
    losses[np.flatnonzero(losses)[::5]] = 30
    first = date(2021, 1, 1)
    days = made_up({first + timedelta(days=n): loss for n, loss in enumerate(losses)}, {"good": 10, "high": 20, "low": 5})
    table = report.side_by_side(days)
    assert table.loc["good", ["number", "in a row", "both", "each year", "99% VaR"]].tolist() == ["pass"] * 5
    assert table.loc["high", ["number", "both", "99% VaR"]].tolist() == ["too high", "fail", "fail"]
    assert table.loc["low", ["number", "99% VaR", "light"]].tolist() == ["pass", "fail", "red"]
    assert table.loc["high", "each year"] == f"{report.odd_years(days).loc['high'].sum()} odd"
    assert table.loc["good", "ES"] == pytest.approx((10 * 30 + 15 * 15) / 25 / 25)      # 25 worst days, and an ES of 25
    report.show(days)
    assert capsys.readouterr().out.endswith("\nPassed every test: good.\n")


def test_nobody_passes(capsys):
    report.show(made_up(LOSSES, {"steady": 10}))
    assert "Passed every test: none." in capsys.readouterr().out


def test_a_short_history_has_no_traffic_light(capsys):
    report.show(made_up(LOSSES, {"steady": 10}))
    assert "It needs 250 days, and there are 5." in capsys.readouterr().out


def test_a_var_that_was_never_passed_has_no_worst_days(capsys):
    report.show(made_up(LOSSES, {"huge": 100}))
    assert "furthest off" not in capsys.readouterr().out
