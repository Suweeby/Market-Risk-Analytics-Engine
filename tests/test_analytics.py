"""Do the Module 2 views give the right answers? Checked on tiny made-up markets.

Run from the project root:  python -m pytest tests/test_analytics.py
"""
import re
from datetime import date, timedelta
from math import log, sqrt
from pathlib import Path
from statistics import stdev

import pytest

from src.ingest.actions import Action, replace_table


def create_views(cursor, name: str) -> None:
    """Run a SQL file without its backslash lines, which only psql understands."""
    text = Path("sql", name).read_text(encoding="utf-8")
    cursor.execute(re.sub(r"^\\.*$", "", text, flags=re.MULTILINE))


@pytest.fixture
def securities(cursor):
    """Add stocks as (symbol, isin, first day, last day) and read v_security back.

    A list of ISINs means the stock had all of them, oldest first.
    """
    create_views(cursor, "05_security_links.sql")

    def add(*stocks) -> dict[str, dict]:
        for symbol, isin, *days in stocks:
            every_isin = isin if isinstance(isin, list) else [isin]
            cursor.execute("INSERT INTO dim_instrument (symbol, instrument_type, isin) "
                           "VALUES (%s, 'EQ', %s) RETURNING instrument_id", (symbol, every_isin[-1]))
            instrument_id = cursor.fetchone()[0]
            for old_isin in every_isin[:-1]:
                cursor.execute("INSERT INTO instrument_isin VALUES (%s, %s)", (instrument_id, old_isin))
            for day in days:
                cursor.execute("INSERT INTO fact_eq_daily (trade_date, instrument_id, close_price) "
                               "VALUES (%s, %s, 100)", (day, instrument_id))
        cursor.execute("SELECT * FROM v_security")
        names = [column[0] for column in cursor.description]
        return {row[names.index("symbol")]: dict(zip(names, row)) for row in cursor.fetchall()}

    return add


def test_a_renamed_company_is_one_security(securities):
    found = securities(("ZOMATO", "INE758T01015", "2025-04-07", "2025-04-08"),
                       ("ETERNAL", "INE758T01015", "2025-04-09", "2025-04-10"))
    assert found["ZOMATO"]["security_id"] == found["ETERNAL"]["security_id"]
    assert found["ZOMATO"]["current_symbol"] == found["ETERNAL"]["current_symbol"] == "ETERNAL"
    assert found["ZOMATO"]["symbols_used"] == 2


def test_a_split_on_the_day_of_the_rename_does_not_break_the_link(securities):
    found = securities(("PHILIPCARB", "INE602A01023", "2022-01-11", "2022-01-12"),
                       ("PCBL", "INE602A01031", "2022-01-13", "2022-01-14"))
    assert found["PHILIPCARB"]["security_id"] == found["PCBL"]["security_id"]


def test_a_fund_that_split_after_its_rename_is_still_linked(securities):
    # A fund's split changes its whole ISIN, so the two latest ISINs no longer match.
    found = securities(("OLDFUND", "INF000K01AA1", "2023-06-14", "2023-06-15"),
                       ("NEWFUND", ["INF000K01AA1", "INF000K01BB9"], "2023-06-16", "2024-02-02"))
    assert found["OLDFUND"]["security_id"] == found["NEWFUND"]["security_id"]
    assert found["OLDFUND"]["current_symbol"] == "NEWFUND"


def test_a_chain_of_renames_and_splits_is_one_security(securities):
    # The first and last names never shared an ISIN; the middle one shared one with each.
    found = securities(("FIRST", "INF000K01AA1", "2022-01-03"),
                       ("MIDDLE", ["INF000K01AA1", "INF000K01BB9"], "2023-01-02"),
                       ("LAST", ["INF000K01BB9", "INF000K01CC7"], "2024-01-01"),
                       ("OTHERFUND", ["INF000K01DD5", "INF000K01EE3"], "2024-01-01"))
    assert len({found[name]["security_id"] for name in ("FIRST", "MIDDLE", "LAST")}) == 1
    assert (found["FIRST"]["current_symbol"], found["FIRST"]["symbols_used"]) == ("LAST", 3)
    assert found["OTHERFUND"]["symbols_used"] == 1


@pytest.mark.parametrize("one, other", [
    (("TCS", "INE467B01029"), ("INFY", "INE009A01021")),                # two companies
    (("NIFTYBEES", "INF204KB14I2"), ("HNGSNGBEES", "INF204KB19I1")),    # two funds of one fund house
    (("GATECH", "INE224E01028"), ("GATECHDVR", "INE224E01036")),        # two kinds of share
    (("AAA", None), ("BBB", None)),                                     # unknown ISINs never match
])
def test_different_shares_stay_apart(securities, one, other):
    found = securities((*one, "2024-01-01"), (*other, "2024-01-01"))
    assert found[one[0]]["security_id"] != found[other[0]]["security_id"]
    assert {row["symbols_used"] for row in found.values()} == {1}


def test_funds_are_marked(securities):
    found = securities(("TCS", "INE467B01029", "2024-01-01"), ("NIFTYBEES", "INF204KB14I2", "2024-01-01"))
    assert (found["TCS"]["kind"], found["NIFTYBEES"]["kind"]) == ("Stock", "Fund")


# ---------- 06_nifty_future.sql ----------

@pytest.fixture
def nifty_future(cursor):
    """Add futures as (expiry, {day: settlement price}) and read v_nifty_future back by day."""
    create_views(cursor, "06_nifty_future.sql")

    def add(*futures, symbol="NIFTY") -> dict[str, dict]:
        for expiry, prices in futures:
            cursor.execute("INSERT INTO dim_instrument (symbol, instrument_type, expiry_date) "
                           "VALUES (%s, 'FUTIDX', %s) RETURNING instrument_id", (symbol, expiry))
            instrument_id = cursor.fetchone()[0]
            for day, price in prices.items():
                cursor.execute("INSERT INTO fact_fno_daily (trade_date, instrument_id, settle_price) "
                               "VALUES (%s, %s, %s)", (day, instrument_id, price))
        cursor.execute("SELECT * FROM v_nifty_future ORDER BY trade_date")
        names = [column[0] for column in cursor.description]
        return {str(row[0]): dict(zip(names, row)) for row in cursor.fetchall()}

    return add


# January expires on Thursday the 30th. February always costs 10% more, a gap far bigger than real ones.
JANUARY = ("2025-01-30", {"2025-01-28": 100, "2025-01-29": 102, "2025-01-30": 104})
FEBRUARY = ("2025-02-27", {"2025-01-28": 110, "2025-01-29": 112.2, "2025-01-30": 114.4, "2025-01-31": 114.4})


def test_it_switches_the_day_before_expiry(nifty_future):
    days = nifty_future(JANUARY, FEBRUARY)
    assert [str(row["contract_month"])[:7] for row in days.values()] == ["2025-01", "2025-01", "2025-02", "2025-02"]
    assert [row["is_new_contract"] for row in days.values()] == [None, False, True, False]


def test_the_price_gap_between_contracts_is_not_a_return(nifty_future):
    days = nifty_future(JANUARY, FEBRUARY)
    # Glued together, 29 to 30 January would be 102 -> 114.4, a fake +12%.
    assert float(days["2025-01-30"]["daily_return"]) == pytest.approx(114.4 / 112.2 - 1, abs=1e-7)
    assert days["2025-01-28"]["daily_return"] is None       # nothing to compare the first day with


def test_continuous_price_ends_at_the_real_price_and_follows_the_returns(nifty_future):
    rows = list(nifty_future(JANUARY, FEBRUARY).values())
    assert float(rows[-1]["continuous_price"]) == float(rows[-1]["settle_price"]) == 114.4
    for before, after in zip(rows, rows[1:]):
        change = float(after["continuous_price"] / before["continuous_price"]) - 1
        assert change == pytest.approx(float(after["daily_return"]), abs=1e-3)      # prices are rounded to paise


def test_a_moved_expiry_date_is_still_the_same_contract(nifty_future):
    days = nifty_future(("2025-09-25", {"2025-07-31": 200}), ("2025-09-30", {"2025-08-01": 198}))
    assert float(days["2025-08-01"]["daily_return"]) == pytest.approx(-0.01)
    assert days["2025-08-01"]["is_new_contract"] is False


def test_other_index_futures_are_ignored(nifty_future):
    nifty_future(("2025-01-30", {"2025-01-28": 500}), symbol="BANKNIFTY")
    days = nifty_future(JANUARY, FEBRUARY)
    assert float(days["2025-01-28"]["settle_price"]) == 100


# ---------- 07_adjusted_prices.sql ----------

@pytest.fixture
def adjusted(cursor):
    """Add stocks as {symbol: (isin, {day: close})} and actions; read v_adjusted_price back."""
    create_views(cursor, "05_security_links.sql")
    create_views(cursor, "07_adjusted_prices.sql")

    def add(stocks: dict, *listed) -> dict[tuple[str, str], float]:
        for symbol, (isin, closes) in stocks.items():
            cursor.execute("INSERT INTO dim_instrument (symbol, instrument_type, isin) "
                           "VALUES (%s, 'EQ', %s) RETURNING instrument_id", (symbol, isin))
            instrument_id = cursor.fetchone()[0]
            for day, close in closes.items():
                cursor.execute("INSERT INTO fact_eq_daily (trade_date, instrument_id, open_price, close_price) "
                               "VALUES (%s, %s, %s, %s)", (day, instrument_id, close, close))
        rows = [Action(symbol, day, kind, factor, "test") for symbol, day, kind, factor in listed]
        assert replace_table(cursor, rows) == replace_table(cursor, rows) == len(rows)      # safe to repeat
        cursor.execute("SELECT current_symbol, trade_date::text, adj_close, adj_open FROM v_adjusted_price")
        found = cursor.fetchall()
        assert len(found) == sum(len(closes) for _, closes in stocks.values()), "rows were lost or doubled"
        assert all(row[2] == row[3] for row in found)
        return {(symbol, day): float(close) for symbol, day, close, _ in found}

    return add


def test_prices_before_a_bonus_are_halved_and_later_ones_kept(adjusted):
    prices = adjusted({"RELIANCE": ("INE002A01018", {"2024-10-25": 2655.70, "2024-10-28": 1334.35}),
                       "TCS": ("INE467B01029", {"2024-10-25": 4000, "2024-10-28": 4100})},
                      ("RELIANCE", "2024-10-28", "bonus", 0.5))
    assert prices[("RELIANCE", "2024-10-25")] == pytest.approx(1327.85)
    assert prices[("RELIANCE", "2024-10-28")] == 1334.35
    assert prices[("TCS", "2024-10-25")] == 4000            # another company is untouched


def test_several_actions_multiply(adjusted):
    prices = adjusted({"ABC": ("INE111A01011", {"2024-01-01": 1000, "2024-03-01": 110, "2024-06-03": 60})},
                      ("ABC", "2024-03-01", "split", 0.2), ("ABC", "2024-03-01", "bonus", 0.5),     # same day
                      ("ABC", "2024-06-03", "bonus", 0.5))
    assert prices[("ABC", "2024-01-01")] == pytest.approx(50)       # 1000 x 0.2 x 0.5 x 0.5
    assert prices[("ABC", "2024-03-01")] == pytest.approx(55)       # only the June bonus
    assert prices[("ABC", "2024-06-03")] == 60


def test_an_action_after_a_rename_also_adjusts_the_old_symbol(adjusted):
    prices = adjusted({"OLD": ("INE222A01011", {"2024-01-01": 100}), "NEW": ("INE222A01029", {"2024-02-01": 20})},
                      ("NEW", "2024-02-01", "split", 0.2))
    assert prices[("NEW", "2024-01-01")] == pytest.approx(20)


def test_an_action_without_a_factor_changes_nothing(adjusted):
    prices = adjusted({"ABC": ("INE111A01011", {"2024-01-01": 100, "2024-01-02": 90})},
                      ("ABC", "2024-01-02", "rights", None))
    assert prices[("ABC", "2024-01-01")] == 100


# ---------- 08_daily_returns.sql ----------

@pytest.fixture
def returns(cursor, adjusted):
    """Same input as adjusted; reads v_daily_return back. Every day used is a trading day."""
    create_views(cursor, "08_daily_returns.sql")

    def add(stocks: dict, *listed) -> dict[tuple[str, str], dict]:
        adjusted(stocks, *listed)
        cursor.execute("UPDATE dim_date SET is_trading_day = TRUE WHERE trade_date IN (SELECT trade_date FROM fact_eq_daily)")
        cursor.execute("SELECT * FROM v_daily_return")
        names = [column[0] for column in cursor.description]
        rows = [dict(zip(names, row)) for row in cursor.fetchall()]
        return {(row["current_symbol"], str(row["trade_date"])): row for row in rows}

    return add


EVERY_DAY = ("INE999A01011", {"2024-10-25": 10, "2024-10-28": 10, "2024-10-29": 10})     # keeps the calendar full


def test_a_return_compares_with_the_trading_day_before(returns):
    days = returns({"ABC": ("INE111A01011", {"2024-10-25": 100, "2024-10-28": 110})})       # Friday, Monday
    assert float(days[("ABC", "2024-10-28")]["simple_return"]) == pytest.approx(0.1)
    assert float(days[("ABC", "2024-10-28")]["log_return"]) == pytest.approx(0.0953102)     # ln(1.1)
    assert days[("ABC", "2024-10-25")]["simple_return"] is None
    assert days[("ABC", "2024-10-25")]["why_no_return"] == "first day"


def test_a_bonus_is_not_a_crash(returns):
    days = returns({"RELIANCE": ("INE002A01018", {"2024-10-25": 2655.70, "2024-10-28": 1334.35})},
                   ("RELIANCE", "2024-10-28", "bonus", 0.5))
    assert float(days[("RELIANCE", "2024-10-28")]["simple_return"]) == pytest.approx(0.004895, abs=1e-6)


def test_a_change_over_several_days_is_not_a_daily_return(returns):
    days = returns({"ALL": EVERY_DAY, "ABC": ("INE111A01011", {"2024-10-25": 100, "2024-10-29": 150})})
    row = days[("ABC", "2024-10-29")]
    assert (row["simple_return"], row["log_return"], row["why_no_return"]) == (None, None, "gap")


def test_only_the_day_of_a_rights_issue_is_left_out(returns):
    days = returns({"ABC": ("INE111A01011", {"2024-10-25": 100, "2024-10-28": 80, "2024-10-29": 88})},
                   ("ABC", "2024-10-28", "rights", None))
    assert days[("ABC", "2024-10-28")]["simple_return"] is None
    assert days[("ABC", "2024-10-28")]["why_no_return"] == "not adjusted"
    assert float(days[("ABC", "2024-10-29")]["simple_return"]) == pytest.approx(0.1)


def test_a_rename_does_not_break_the_chain(returns):
    days = returns({"ZOMATO": ("INE758T01015", {"2025-04-08": 200}), "ETERNAL": ("INE758T01015", {"2025-04-09": 210})})
    assert float(days[("ETERNAL", "2025-04-09")]["simple_return"]) == pytest.approx(0.05)


# ---------- 09_rolling_risk.sql ----------

@pytest.fixture
def risk(cursor, returns):
    """Add stocks as {symbol: list of closes, one per day; None = didn't trade}; read v_rolling_risk back in order."""
    create_views(cursor, "06_nifty_future.sql")
    create_views(cursor, "09_rolling_risk.sql")

    def add(stocks: dict, *listed) -> dict[str, list[dict]]:
        returns({symbol: (f"INE{number}A01011", {str(day_number(i)): close for i, close in enumerate(closes) if close})
                 for number, (symbol, closes) in enumerate(stocks.items(), start=100)}, *listed)
        cursor.execute("SELECT * FROM v_rolling_risk ORDER BY trade_date")
        names = [column[0] for column in cursor.description]
        found = {}
        for row in cursor.fetchall():
            row = dict(zip(names, row))
            found.setdefault(row["current_symbol"], []).append(row)
        return found

    return add


def day_number(i: int) -> date:
    return date(2024, 1, 1) + timedelta(days=i)


def zigzag(days: int) -> list[float]:
    """A price that moves up and down by about 1% a day."""
    return [100 if i % 2 else 101 for i in range(days)]


def yearly_volatility(closes: list[float]) -> float:
    """The same sum done in Python, from the daily log returns."""
    return stdev(log(after / before) for before, after in zip(closes, closes[1:])) * sqrt(250)


def test_volatility_is_the_yearly_standard_deviation_of_the_last_days(risk):
    closes = [100 + (i * 7) % 11 for i in range(260)]
    last = risk({"ABC": closes})["ABC"][-1]
    for column, days in (("vol_20d", 20), ("vol_60d", 60), ("vol_250d", 250)):
        assert float(last[column]) == pytest.approx(yearly_volatility(closes[-days - 1:]), abs=1e-5)


def test_a_crash_leaves_the_window_after_20_days(risk):
    closes = zigzag(40) + [50 if i % 2 else 50.5 for i in range(25)]        # halves on day 40
    rows = risk({"ABC": closes})["ABC"]
    assert rows[39]["vol_20d"] < 0.2
    assert rows[40]["vol_20d"] > 2 and rows[59]["vol_20d"] > 2      # the crash is one of the last 20 days
    assert rows[60]["vol_20d"] < 0.2 < rows[60]["vol_60d"]          # only the longer window remembers it


def test_no_volatility_from_too_few_days(risk):
    rows = risk({"ABC": zigzag(20)})["ABC"]
    assert rows[17]["vol_20d"] is None                  # 17 returns
    assert rows[18]["vol_20d"] is not None              # 18 returns, 90% of 20
    assert rows[19]["vol_60d"] is None


def test_a_share_back_from_a_long_gap_starts_again(risk):
    away = zigzag(30) + [None] * 40 + zigzag(20)
    rows = {row["trade_date"]: row for row in risk({"ALL": zigzag(90), "ABC": away})["ABC"]}
    assert rows[day_number(29)]["vol_20d"] is not None
    assert rows[day_number(75)]["vol_20d"] is None      # 5 returns; the old ones are too old to count
    assert rows[day_number(89)]["vol_20d"] is not None


def test_drawdown_is_measured_from_the_highest_close_so_far(risk):
    rows = risk({"ABC": [100, 120, 90, 110, 130, 117]})["ABC"]
    assert [float(row["drawdown"]) for row in rows] == pytest.approx([0, 0, -0.25, -0.083333, 0, -0.1])
    assert [float(row["worst_drawdown"]) for row in rows] == pytest.approx([0, 0, -0.25, -0.25, -0.25, -0.25])


def test_a_bonus_is_not_a_drawdown(risk):
    rows = risk({"ABC": [100, 50, 51]}, ("ABC", str(day_number(1)), "bonus", 0.5))["ABC"]
    assert [float(row["worst_drawdown"]) for row in rows] == [0, 0, 0]


def test_the_nifty_future_is_included(cursor, nifty_future, risk):
    nifty_future(("2024-02-29", {"2024-01-01": 200, "2024-01-02": 220, "2024-01-03": 198}))
    rows = risk({"ABC": [100, 101, 102]})["NIFTY FUT"]
    assert [float(row["drawdown"]) for row in rows] == pytest.approx([0, 0, -0.1])
    assert {row["security_id"] for row in rows} == {0}


# ---------- 10_analytics_checks.sql: is every kind of damage caught? ----------

CHECKS = re.search(r"\\echo '===[^\n]*\n(.*)", Path("sql/10_analytics_checks.sql").read_text(encoding="utf-8"), re.DOTALL)[1]


def verdicts(cursor) -> dict[int, str]:
    cursor.execute(CHECKS)
    return {row[0]: row[4] for row in cursor.fetchall()}


@pytest.fixture
def good_market(cursor, nifty_future, risk):
    """Thirty days of a share, a fund, a share with a bonus on day 15, one that was away while
    100 of its shares became one, and the NIFTY future."""
    nifty_future(("2024-02-29", {str(day_number(i)): 200 + i % 2 for i in range(30)}))
    risk({"ABC": zigzag(30), "NIFTYBEES": zigzag(30), "BONUS": [100] * 15 + [50] * 15,
          "MERGED": [1] * 10 + [None] * 5 + [100] * 15},
         ("BONUS", str(day_number(15)), "bonus", 0.5), ("MERGED", str(day_number(11)), "split", 100))
    cursor.execute("""UPDATE fact_eq_daily f SET prev_close = x.last_close
                      FROM (SELECT trade_date, instrument_id, lag(close_price, 1, close_price)
                                   OVER (PARTITION BY instrument_id ORDER BY trade_date) AS last_close
                            FROM fact_eq_daily) x
                      WHERE x.trade_date = f.trade_date AND x.instrument_id = f.instrument_id""")
    return cursor


def break_view(cursor, view: str, column: str = "", formula: str = "", where: str = "TRUE") -> None:
    """Put a mistake into a view: a wrong formula for one column, or missing rows."""
    cursor.execute(f"SELECT * FROM {view} LIMIT 0")
    columns = ", ".join(f"{formula} AS {name[0]}" if name[0] == column else name[0] for name in cursor.description)
    cursor.execute("SELECT pg_get_viewdef(%s::regclass)", (view,))
    definition = cursor.fetchone()[0].rstrip().rstrip(";")
    cursor.execute(f"CREATE OR REPLACE VIEW {view} AS SELECT {columns} FROM ({definition}) x WHERE {where}")


def test_good_views_have_no_failures(good_market):
    assert "FAIL" not in verdicts(good_market).values()


@pytest.mark.parametrize("check, damage", [
    (1, "UPDATE dim_instrument SET isin = (SELECT isin FROM dim_instrument WHERE symbol = 'ABC') WHERE symbol = 'BONUS'"),
    (3, "INSERT INTO corporate_action VALUES ('ABC', '2025-01-01', 'split', 0.5, 'test')"),
    (4, "UPDATE corporate_action SET factor = 0.25"),
    (4, "INSERT INTO corporate_action VALUES ('ABC', '2024-01-11', 'split', 0.5, 'never happened')"),
    (5, "DELETE FROM corporate_action"),
    (6, "UPDATE fact_eq_daily SET prev_close = prev_close * 1.01 WHERE trade_date = '2024-01-11'"),
    (8, "DELETE FROM fact_fno_daily WHERE trade_date = '2024-01-11'"),
    (9, "UPDATE fact_fno_daily SET settle_price = settle_price * 1.1 WHERE trade_date = '2024-01-11'"),
    (12, "DELETE FROM corporate_action WHERE symbol = 'MERGED'"),
])
def test_each_kind_of_bad_data_is_caught(good_market, check, damage):
    good_market.execute(damage)
    assert good_market.rowcount > 0, "the damage changed nothing"
    assert verdicts(good_market)[check] == "FAIL"


@pytest.mark.parametrize("check, mistake", [
    (2, dict(view="v_adjusted_price", where="trade_date <> '2024-01-11'")),
    (7, dict(view="v_daily_return", column="log_return", formula="coalesce(log_return, 0)")),       # 0 instead of empty
    (10, dict(view="v_rolling_risk", column="drawdown", formula="drawdown + 0.5")),
    (11, dict(view="v_rolling_risk", column="vol_20d", formula="vol_20d * 1.01")),
])
def test_each_kind_of_wrong_view_is_caught(good_market, check, mistake):
    break_view(good_market, **mistake)
    assert verdicts(good_market)[check] == "FAIL"


def test_a_rights_issue_is_known_not_a_failure(good_market):
    good_market.execute("INSERT INTO corporate_action VALUES ('ABC', '2024-01-11', 'rights', NULL, 'test')")
    found = verdicts(good_market)
    assert found[13] == found[15] == "KNOWN"
    assert "FAIL" not in found.values()
