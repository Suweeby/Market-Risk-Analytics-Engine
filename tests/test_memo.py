"""Does the memo (Module 7) compare the hedges correctly? Checked on a tiny made-up portfolio.

Run from the project root:  python -m pytest tests/test_memo.py
"""
from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest

from src.memo import hedges
from src.memo.hedges import Plan, Results
from src.risk import var, volatility
from test_analytics import create_views

NAMES = ["ABC", "GOLDBEES", "NIFTY FUT", "NIFTY PUT"]
KINDS = pd.Series(["share", "gold", "future", "put"], NAMES)
TESTS = pd.DataFrame([[-500, 40, 100, 30], [-900, 50, 200, 400], [-400, -10, 80, 20], [-800, -20, 160, 150], [-1600, -40, 320, 600]],
                     ["2008-10-24 Crisis", "2020-03-23 Covid", "NIFTY falls 5%", "NIFTY falls 10%", "NIFTY falls 20%"], NAMES, dtype=float)


@pytest.fixture
def results():
    """300 days: the future always does a fifth of the share's move, the other way round. The put loses 1 rupee a day."""
    share = np.random.default_rng(1).normal(0, 100, 300)
    days = pd.DataFrame({"ABC": share, "GOLDBEES": 0.0, "NIFTY FUT": -share / 5, "NIFTY PUT": -1.0})
    return Results(date(2026, 1, 1), KINDS, days, TESTS, list(TESTS.index[:2]), pd.Series([80, 2, -16, -3], NAMES, dtype=float),
                   {"future": 10, "put": 20}, 25.0)


def test_only_the_hedges_change_size():
    assert hedges.sizes(Plan("", 2, 3), KINDS).tolist() == [1, 1, 2, 3]


def test_the_var_is_the_main_one(results):
    pnl = results.days.sum(axis=1)
    main = var.rescale_to_today(pnl, volatility.ewma_sizes(pnl))
    row = hedges.compare(results, [Plan("Now", 1, 1)]).loc["Now"]
    assert row["95% VaR"] == pytest.approx(var.historical_var(main, 0.95))
    assert row["97.5% ES"] == pytest.approx(var.historical_es(main, 0.975))


def test_more_future_makes_the_days_smaller(results):
    """Without a put, the portfolio is 100%, 80% and 60% of the share."""
    table = hedges.compare(results, [Plan("none", 0, 0), Plan("one", 1, 0), Plan("two", 2, 0)])
    assert (table["95% VaR"] / table.loc["none", "95% VaR"]).tolist() == pytest.approx([1, 0.8, 0.6])


@pytest.mark.parametrize("plan, crash, fall_10, fall_20", [
    (Plan("No hedges", 0, 0), 850, 820, 1640),
    (Plan("Now", 1, 1), 330, 510, 720),         # the worst is 2008, because the put saves 2020
    (Plan("Twice the put", 1, 2), 300, 360, 120),
    (Plan("Ten times the put", 1, 10), 60, -840, -4680),         # a gain shows as a minus
])
def test_losses_in_the_stress_tests(results, plan, crash, fall_10, fall_20):
    row = hedges.compare(results, [plan]).loc[plan.name]
    assert (row["worst crash"], row["NIFTY -10%"], row["NIFTY -20%"]) == (crash, fall_10, fall_20)


def test_what_a_rise_leaves(results):
    """A 5% rise gives 400 + 10. The future takes 80 per size, and the put never more than its price of 25."""
    table = hedges.compare(results, [Plan("none", 0, 0), Plan("now", 1, 1), Plan("future", 2, 1), Plan("put", 1, 2)])
    assert table["NIFTY +5%"].tolist() == [410, 410 - 80 - 25, 410 - 160 - 25, 410 - 80 - 50]


def test_the_yearly_result_counts_the_hedges_only(results):
    future = results.days["NIFTY FUT"].mean() * 250
    table = hedges.compare(results, [Plan("none", 0, 0), Plan("both", 2, 3)])
    assert table["hedges a year"].tolist() == pytest.approx([0, 2 * future - 3 * 250])


def test_how_many_futures_cancel_nifty(results):
    """Shares and gold gain 82 when NIFTY rises 1%, and one lot loses 1.6: 51 lots."""
    plan = hedges.cancel_nifty(results)
    assert (plan.future * 10, plan.put) == (pytest.approx(51), 0)


# ---------- the saved tables ----------

@pytest.fixture
def saved(cursor):
    """Save 300 days of the same portfolio in all the tables, as the --load commands do."""
    for name in ("12_portfolio.sql", "14_daily_var.sql", "18_stress.sql"):
        create_views(cursor, name)
    first = date(2025, 1, 1)
    days = [first + timedelta(n) for n in range(300)]
    as_of = days[-1]
    share = np.random.default_rng(1).normal(0, 1000, 300).round(2)
    profit = pd.DataFrame({"ABC": share, "GOLDBEES": 5.0, "NIFTY FUT": (-share / 5).round(2), "NIFTY PUT": -1.0})
    ids = {}
    for name, details in {"ABC": ("ABC", "EQ", None, None, None), "GOLDBEES": ("GOLDBEES", "EQ", None, None, None),
                          "NIFTY FUT": ("NIFTY", "FUTIDX", as_of, None, None), "NIFTY PUT": ("NIFTY", "OPTIDX", as_of, 24000, "PE")}.items():
        cursor.execute("INSERT INTO dim_instrument (symbol, instrument_type, expiry_date, strike_price, option_type) "
                       "VALUES (%s, %s, %s, %s, %s) RETURNING instrument_id", details)
        ids[name] = cursor.fetchone()[0]
    for name, quantity, value in [("ABC", 7, 700), ("GOLDBEES", 3, 300), ("NIFTY FUT", -650, 0), ("NIFTY PUT", 1300, 49920)]:
        cursor.execute("INSERT INTO portfolio_position VALUES (%s, %s, 'x', %s, %s, %s, 1, %s, 1)", (name, KINDS[name], as_of, ids[name], quantity, value))
        cursor.execute("INSERT INTO greek_exposure VALUES (%s, %s, NULL, %s, 0, 0, 0)", (name, as_of, len(name)))
        cursor.executemany("INSERT INTO stress_result VALUES (%s, %s, %s, %s, 0, FALSE, %s, %s)",
                           [(test, number, test[:10] if test[0] == "2" else None, as_of, name, pnl) for number, (test, pnl) in enumerate(TESTS[name].items())])
        cursor.executemany("INSERT INTO pnl_attribution VALUES (%s, %s, 'nifty', %s)", list(zip(days, [name] * 300, profit[name].tolist())))
    cursor.execute("INSERT INTO portfolio_position VALUES ('CASH', 'cash', 'x', %s, NULL, NULL, NULL, 80, 0)", (as_of,))
    cursor.execute("INSERT INTO fact_fno_daily (trade_date, instrument_id, lot_size) VALUES (%s, %s, 65), (%s, %s, 65)",
                   (as_of, ids["NIFTY FUT"], as_of, ids["NIFTY PUT"]))
    # A second cause for the same day and holding: the two must be added up.
    cursor.execute("INSERT INTO pnl_attribution VALUES (%s, 'ABC', 'own', 100)", (as_of,))
    profit.loc[299, "ABC"] += 100
    total = profit.sum(axis=1)
    row = var.historical_row(var.rescale_to_today(total, volatility.ewma_sizes(total)))
    cursor.execute("INSERT INTO daily_var VALUES (%s, 'main', TRUE, %s, %s, %s)", (as_of, *map(float, row.values())))
    return cursor


def test_the_saved_results_are_read(saved):
    results = hedges.read_results(saved)
    assert (results.lots, results.put_price, results.as_of) == ({"future": 10, "put": 20}, 49920, date(2025, 10, 27))
    assert results.crashes == list(TESTS.index[:2])
    assert results.tests.loc[TESTS.index, NAMES].equals(TESTS.rename_axis("test").rename_axis("holding", axis=1))
    assert results.days.shape == (300, 4)
    hedges.check_main_var(hedges.compare(results, [Plan("Now", 1, 1)]), saved)         # no complaint


@pytest.mark.parametrize("damage, complaint", [
    ("UPDATE stress_result SET as_of = as_of - 1", "stress_result"),
    ("UPDATE greek_exposure SET as_of = as_of - 1", "greek_exposure"),
    ("UPDATE daily_var SET as_of = as_of - 1", "daily_var"),
    ("DELETE FROM pnl_attribution WHERE trade_date = (SELECT max(trade_date) FROM pnl_attribution)", "pnl_attribution"),
    ("DELETE FROM daily_var", "daily_var .empty"),
    ("DELETE FROM portfolio_position WHERE kind = 'put'", "a future|future and a put"),
])
def test_results_of_different_days_are_refused(saved, damage, complaint):
    saved.execute(damage)
    with pytest.raises(SystemExit, match=complaint):
        hedges.read_results(saved)


def test_results_of_another_portfolio_are_refused(saved):
    """Same day, but the replay was saved with twice the puts."""
    saved.execute("UPDATE pnl_attribution SET pnl = pnl - 20 WHERE holding = 'NIFTY PUT'")
    results = hedges.read_results(saved)
    with pytest.raises(SystemExit, match="different portfolios"):
        hedges.check_main_var(hedges.compare(results, [Plan("Now", 1, 1)]), saved)
