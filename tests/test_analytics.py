"""Do the Module 2 views give the right answers? Checked on tiny made-up markets.

Run from the project root:  python -m pytest tests/test_analytics.py
"""
import re
from pathlib import Path

import pytest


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
