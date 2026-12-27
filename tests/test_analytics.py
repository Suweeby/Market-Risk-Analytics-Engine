"""Do the Module 2 views give the right answers? Checked on tiny made-up markets.

Run from the project root:  python -m pytest tests/test_analytics.py
"""
import re
from pathlib import Path

import pytest

from src.ingest.actions import Action, replace_table


def create_views(cursor, name: str) -> None:
    """Run a SQL file without its backslash lines, which only psql understands."""
    text = Path("sql", name).read_text(encoding="utf-8")
    cursor.execute(re.sub(r"^\\.*$", "", text, flags=re.MULTILINE))


@pytest.fixture
def securities(cursor):
    """Add stocks as (symbol, isin, first day, last day) and read v_security back."""
    create_views(cursor, "05_security_links.sql")

    def add(*stocks) -> dict[str, dict]:
        for symbol, isin, *days in stocks:
            cursor.execute("INSERT INTO dim_instrument (symbol, instrument_type, isin) "
                           "VALUES (%s, 'EQ', %s) RETURNING instrument_id", (symbol, isin))
            instrument_id = cursor.fetchone()[0]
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
