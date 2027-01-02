"""Does the memo (Module 7) compare the hedges correctly? Checked on a tiny made-up portfolio.

Run from the project root:  python -m pytest tests/test_memo.py
"""
import re
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
import pandas as pd
import pytest

from src.backtest import report
from src.memo import hedges, write
from src.memo.hedges import Plan, Results
from src.risk import portfolio, var, volatility
from src.stress import save
from test_analytics import create_views
from test_risk import full_year, save_var                                     # noqa: F401  (a fixture: a saved portfolio and VaR)
from test_stress import BOOK_PLAN, CRASH, IN_DATABASE, dl, saved as saved_by_the_real_code     # noqa: F401  (a fixture: the stress results too)

NAMES = ["ABC", "GOLDBEES", "NIFTY FUT", "NIFTY PUT"]
KINDS = pd.Series(["share", "gold", "future", "put"], NAMES)
TESTS = pd.DataFrame([[-500, 40, 100, 30], [-900, 50, 200, 400], [-400, -10, 80, 20], [-800, -20, 160, 150], [-1200, -30, 240, 300], [-1600, -40, 320, 600],
                      [0, -100, 0, 0]],
                     ["2008-10-24 Crisis", "2020-03-23 Covid", "NIFTY falls 5%", "NIFTY falls 10%", "NIFTY falls 15%", "NIFTY falls 20%", "Gold falls 10%"],
                     NAMES, dtype=float)


@pytest.fixture
def results():
    """300 days: the future always does a fifth of the share's move, the other way round. The put loses 1 rupee a day."""
    share = np.random.default_rng(1).normal(0, 100, 300)
    days = pd.DataFrame({"ABC": share, "GOLDBEES": 0.0, "NIFTY FUT": -share / 5, "NIFTY PUT": -1.0})
    return Results(date(2026, 1, 1), KINDS, days, TESTS, list(TESTS.index[:2]), pd.Series([80, 2, -16, -3], NAMES, dtype=float),
                   pd.Series([7000, 1000, -1600, 3000], NAMES, dtype=float),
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


def test_how_much_of_a_further_fall_is_won_back(results):
    """Below the strike, shares and gold lose 8,200 per 100% of NIFTY. The future wins back 1,600, the put 3,000."""
    assert hedges.covered(results, Plan("Now", 1, 1)) == pytest.approx(4600 / 8200)
    assert hedges.covered(results, Plan("Twice the put", 1, 2)) == pytest.approx(7600 / 8200)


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
    # Stands in for the replay, because these made-up days have no prices.
    cursor.execute("CREATE TABLE v_position_pnl AS SELECT trade_date, holding, 'x' AS kind, 'x' AS sector, sum(pnl) AS pnl, NULL::boolean AS is_similar "
                   "FROM pnl_attribution GROUP BY trade_date, holding")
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


@pytest.mark.parametrize("damage, holding", [
    ("UPDATE pnl_attribution SET pnl = pnl - 20 WHERE holding = 'NIFTY PUT'", "NIFTY PUT"),                 # saved with more puts
    ("DELETE FROM pnl_attribution WHERE holding = 'GOLDBEES'", "GOLDBEES"),                                 # bought since
    ("INSERT INTO pnl_attribution SELECT DISTINCT trade_date, 'OLD', 'own', 0 FROM pnl_attribution", "OLD"),     # sold since
])
def test_stress_results_of_another_portfolio_are_refused(saved, damage, holding):
    saved.execute(damage)
    with pytest.raises(SystemExit, match=f"another portfolio: {holding} differ"):
        hedges.read_results(saved)


def test_a_var_of_another_portfolio_is_refused(saved):
    saved.execute("UPDATE daily_var SET var_95 = var_95 + 2")
    results = hedges.read_results(saved)
    with pytest.raises(SystemExit, match="another portfolio"):
        hedges.check_main_var(hedges.compare(results, [Plan("Now", 1, 1)]), saved)


# ---------- the memo ----------

GOOD = {"number_95": "pass", "grouping_95": "pass", "light": "yellow", "covered_now": 0.62, "covered_new": 1.03, "new_10": 34.2, "new_15": 34.8, "new_20": 33.8,
        "now_20": 80.7, "new_var": 8.8, "future_var": 7.3, "future_20": 47.8, "new_rise": 30.9, "future_rise": 23.2, "deposit_high": 39.5, "cash": 49.7, "crash_put_is_ours": False,
        "nifty_share": 0.88, "extra_lots": 20, "volume": 26_799, "strike_share": 0.948}


@pytest.fixture
def ready(saved):
    """The saved tables, with the three the memo needs on top: the drivers, the backtest and the put's volume."""
    text = re.search(r"CREATE TABLE IF NOT EXISTS backtest_result.*?\n\);", Path("sql/16_backtest.sql").read_text(encoding="utf-8"), re.DOTALL)[0]
    saved.execute(text)
    saved.execute("""INSERT INTO backtest_result SELECT 'main', TRUE, max(as_of), max(as_of), 1006, 52, 12, 0.8, 0.5, 'pass', 'pass', 0.8, 0.1, 'pass', 'pass',
                     0.9, 0.2, 0, TRUE, 6, 'yellow', 1.07 FROM daily_var""")
    saved.execute("INSERT INTO var_driver SELECT holding, as_of, 1, CASE kind WHEN 'share' THEN 300000 WHEN 'gold' THEN 50000 ELSE -20000 END, 1 "
                  "FROM portfolio_position WHERE kind <> 'cash'")
    saved.execute("UPDATE fact_fno_daily SET volume = 26799")
    saved.execute("UPDATE portfolio_position SET sector = 'Banks' WHERE kind = 'share'")
    return saved


def test_the_memo_is_filled_from_the_saved_tables(ready, monkeypatch):
    monkeypatch.setattr(write, "check_words", lambda facts: None)       # the made-up portfolio doesn't fit the words
    monkeypatch.setattr(write, "check_backtest", lambda results, cursor: None)      # its backtest is made up too
    facts = write.read_facts(ready)
    table = hedges.compare(hedges.read_results(ready), hedges.PLANS) / 100_000
    assert facts["new_10"] == table.loc["Twice the put", "NIFTY -10%"]
    assert facts["var_95"] == pytest.approx(table.loc["Now", "95% VaR"], abs=1e-4)
    assert (facts["sector"], facts["sector_part"], facts["top"], facts["volume"]) == ("Banks", 3, "ABC", 26799)
    assert (facts["put_lots"], facts["new_lots"], facts["strike"]) == (20, 40, 24000)
    assert (facts["gold"], facts["crash_put_is_ours"]) == (pytest.approx(100 / 100_000), True)
    text = write.fill(facts)
    assert "{" not in text and "nan" not in text
    assert "27 October 2025" in text and "26,799" in text
    assert "crore: 1 NIFTY shares, gold" in text                        # counted, not typed


def test_the_memo_is_saved_even_when_its_folder_is_missing(tmp_path, monkeypatch):
    memo = tmp_path / "reports" / "risk_memo.md"
    for name, stand_in in {"get_engine": MagicMock(), "read_facts": lambda cursor: {"as_of": "1 January 2026"}, "check_words": lambda facts: None,
                           "fill": lambda facts: "the memo", "MEMO_FILE": memo}.items():
        monkeypatch.setattr(write, name, stand_in)
    write.main()
    assert memo.read_text(encoding="utf-8") == "the memo"


@pytest.mark.skipif(not Path("docker-compose.yml").exists(), reason="docker-compose.yml is not in the Docker image")
def test_what_the_programs_save_in_docker_ends_up_on_this_computer():
    """A folder that isn't shared disappears with the container. And the container's user may not make new folders in /app."""
    app = Path("docker-compose.yml").read_text(encoding="utf-8").split("\n  app:")[1]
    shared = set(re.findall(r"- \./(\S+):/app/\1\s", app))
    assert {dl.RAW_DIR.parts[0], write.MEMO_FILE.parts[0]} <= shared


@pytest.mark.parametrize("name", ["{sector}", "{top}"])
def test_what_is_picked_by_risk_is_not_called_the_largest(name):
    """RELIANCE adds the most to the VaR, but more money is in HDFCBANK and in gold."""
    words = next(line for line in write.TEMPLATE.read_text(encoding="utf-8").splitlines() if name in line)
    assert "risk" in words and "largest" not in words


def test_a_gain_in_a_column_of_losses_is_called_a_gain(results):
    """With both hedges doubled, a 20% fall of NIFTY earns 200 here: 640 + 1,200 from the hedges, 1,640 lost on the rest."""
    rows = write.choices(results, hedges.compare(results, hedges.PLANS)).splitlines()
    assert rows[1].endswith("| 330.0 | 510.0 | 720.0 | 305.0 |")
    assert rows[4].split(" | ")[4] == "gain 200.0"


def test_numbers_that_fit_the_words_are_accepted():
    write.check_words(GOOD)


@pytest.mark.parametrize("change", [
    {"number_95": "too low"}, {"grouping_95": "grouped"}, {"light": "green"}, {"covered_now": 0.97}, {"covered_new": 0.8}, {"new_20": 45}, {"now_20": 40},
    {"future_var": 9}, {"future_20": 30}, {"future_rise": 31}, {"deposit_high": 60}, {"crash_put_is_ours": True},
    {"nifty_share": 0.3}, {"volume": 150}, {"strike_share": 0.9},
])
def test_numbers_that_contradict_the_words_are_refused(change):
    with pytest.raises(SystemExit, match="template.md"):
        write.check_words(GOOD | change)


def test_results_of_the_portfolio_before_a_change_are_refused(saved_by_the_real_code, tmp_path, monkeypatch):     # noqa: F811
    """The day stays the same and the puts are doubled. Then every --load that is forgotten must stop the memo."""
    cursor, _ = saved_by_the_real_code
    create_views(cursor, "16_backtest.sql")

    def load_portfolio(plan):
        as_of, quotes = portfolio.read_quotes(cursor, plan)
        portfolio.replace_table(cursor, portfolio.build_positions(plan, quotes, as_of))

    def load_stress():
        save.replace_tables(cursor, save.work_out(cursor, [CRASH, IN_DATABASE], lambda day, segment: dl.local_path(day, segment, tmp_path)))

    def load_backtest():
        report.replace_table(cursor, report.read_backtest(cursor))

    save_var(cursor)
    load_backtest()
    before = write.read_facts(cursor)                                                       # everything belongs together

    load_portfolio([target._replace(target=Decimal(40)) if target.kind == "put" else target for target in BOOK_PLAN])
    with pytest.raises(SystemExit, match="portfolio.*backtest.report --load.*stress.save --load"):      # old VaR and old stress results agree
        write.read_facts(cursor)
    load_stress()
    with pytest.raises(SystemExit, match="daily_var --load"):
        write.read_facts(cursor)
    save_var(cursor)
    with pytest.raises(SystemExit, match="another portfolio.*backtest.report --load"):      # the old backtest ends on the same day
        write.read_facts(cursor)
    load_backtest()
    after = write.read_facts(cursor)
    assert (before["put_lots"], after["put_lots"]) == (20, 40)


def test_an_old_backtest_is_refused(ready):
    ready.execute("UPDATE backtest_result SET last_day = last_day - 1")
    with pytest.raises(SystemExit, match="backtest"):
        write.read_facts(ready)
