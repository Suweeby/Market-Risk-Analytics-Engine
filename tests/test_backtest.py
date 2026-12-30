"""Does the backtest (Module 4) count the right days? Checked on tiny made-up histories.

Run from the project root:  python -m pytest tests/test_backtest.py
"""
from datetime import date

import pandas as pd
import pytest

from src.backtest import report
from src.risk import history
from src.risk.history import LAKH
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


# ---------- src/backtest/report.py ----------

def made_up(losses: dict[date, float], methods: dict[str, float]) -> pd.DataFrame:
    """Return the rows of v_backtest for daily losses in lakh and methods with a fixed 95% VaR. The first method is the main one."""
    rows = [dict(trade_date=day, method=method, is_main=method == next(iter(methods)), pnl=-loss * LAKH,
                 var_95=line * LAKH, var_99=2 * line * LAKH, past_var_95=loss > line, past_var_99=loss > 2 * line)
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
    assert ["steady", "0", "2", "<-", "main"] in lines
    assert lines[-2:] == [["2025-01-01", "30.00", "10.00", "3.0", "times", "the", "VaR"],
                          ["2025-01-02", "12.00", "10.00", "1.2", "times", "the", "VaR"]]


def test_a_var_that_was_never_passed_has_no_worst_days(capsys):
    report.show(made_up(LOSSES, {"huge": 100}))
    assert "furthest off" not in capsys.readouterr().out
