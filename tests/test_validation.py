"""Do the checks in sql/03_validation.sql really catch bad data?

A tiny, correct two-day market is loaded first. Each test then breaks one thing on
purpose and expects the matching check to say FAIL. Real tables are never touched.

Run from the project root:  python -m pytest
"""
import re
from datetime import date
from pathlib import Path

import pytest

from conftest import finish
from src.ingest import load, parse

DAY_1, DAY_2 = date(2024, 12, 26), date(2024, 12, 27)
SQL = Path("sql/03_validation.sql").read_text(encoding="utf-8")
ALL_CHECKS = re.search(r"=== 1\..*?\n(.*?)\\echo", SQL, re.DOTALL)[1]    # the first query


def result(cursor) -> dict[int, str]:
    """Run the checks and return {check number: PASS / FAIL / KNOWN}."""
    cursor.execute(ALL_CHECKS)
    return {row[0]: row[4] for row in cursor.fetchall()}


def failed(cursor) -> set[int]:
    return {number for number, verdict in result(cursor).items() if verdict == "FAIL"}


def prices(value, **others):
    return {"open_price": value, "high_price": value * 1.01, "low_price": value * 0.99,
            "close_price": value, **others}


@pytest.fixture
def market(cursor):
    """One stock, its future, three NIFTY futures and a NIFTY option, on two days."""
    ids, isins = load.read_instruments(cursor)
    for day in (DAY_1, DAY_2):
        stock = {"trade_date": day, "symbol": "TCS", "instrument_type": "EQ", "isin": "INE467B01029",
                 **prices(4000.0, prev_close=4000, volume=10, turnover=40000, num_trades=2)}
        futures = [{"trade_date": day, "symbol": symbol, "instrument_type": kind, "expiry_date": expiry,
                    **prices(price, settle_price=price, underlying_price=price, volume=10,
                             open_interest=750, change_in_oi=0, lot_size=75, turnover=price * 750)}
                   for symbol, kind, expiry, price in [
                       ("TCS", "FUTSTK", "2025-01-30", 4000.0),
                       ("NIFTY", "FUTIDX", "2025-01-30", 23750.0),
                       ("NIFTY", "FUTIDX", "2025-02-27", 23750.0),
                       ("NIFTY", "FUTIDX", "2025-03-27", 23750.0)]]
        option = {"trade_date": day, "symbol": "NIFTY", "instrument_type": "OPTIDX",
                  "expiry_date": "2025-01-09", "strike_price": 23500, "option_type": "CE",
                  **prices(350.0, settle_price=350, underlying_price=23750, volume=2000,
                           open_interest=750, change_in_oi=0, lot_size=75, turnover=1e9)}
        load.load_day(cursor, finish([stock], parse.EQ_COLUMNS), day, "CM", "udiff", ids, isins)
        load.load_day(cursor, finish([*futures, option], parse.FNO_COLUMNS), day, "FO", "udiff", ids, isins)
    return cursor


def test_good_data_has_no_failures(market):
    assert failed(market) == set()


ONE_FUTURE = "instrument_id = (SELECT min(instrument_id) FROM dim_instrument WHERE instrument_type = 'FUTIDX')"
STOCK_FUTURE = "instrument_id = (SELECT instrument_id FROM dim_instrument WHERE instrument_type = 'FUTSTK')"


@pytest.mark.parametrize("check, damage", [
    (1, "DELETE FROM fact_eq_daily WHERE trade_date = '2024-12-27'"),
    (2, "DELETE FROM etl_load_log WHERE trade_date = '2024-12-27' AND segment = 'FO'"),
    (3, "UPDATE dim_date SET is_trading_day = FALSE WHERE trade_date = '2024-12-27'"),
    (4, "UPDATE dim_date SET is_trading_day = TRUE WHERE trade_date = '2025-01-10'"),
    (5, "DELETE FROM fact_fno_daily WHERE trade_date = '2024-12-27' AND open_price > 20000"),
    (6, "UPDATE fact_eq_daily SET close_price = high_price + 1"),
    (7, "UPDATE fact_eq_daily SET volume = -5"),
    (8, "UPDATE fact_eq_daily SET turnover = turnover / 100000"),       # forgot lakhs to rupees
    (9, "UPDATE fact_eq_daily SET prev_close = 3990 WHERE trade_date = '2024-12-27'"),
    (10, f"UPDATE fact_fno_daily SET open_price = high_price + 1 WHERE {ONE_FUTURE}"),
    (11, f"UPDATE fact_fno_daily SET settle_price = 0 WHERE {ONE_FUTURE}"),
    (12, "UPDATE dim_instrument SET expiry_date = '2024-12-01' WHERE instrument_type = 'FUTSTK'"),
    (13, f"UPDATE fact_fno_daily SET lot_size = NULL WHERE {ONE_FUTURE}"),
    (14, f"UPDATE fact_fno_daily SET lot_size = 65 WHERE {ONE_FUTURE}"),        # 75 is right
    (15, "UPDATE dim_instrument SET strike_price = 20000 WHERE instrument_type = 'OPTIDX'"),
    (16, f"DELETE FROM fact_fno_daily WHERE {ONE_FUTURE}"),
    (17, "UPDATE dim_instrument SET symbol = 'TCSX' WHERE instrument_type = 'EQ'"),
    (18, f"UPDATE fact_fno_daily SET settle_price = settle_price * 1.5 WHERE {STOCK_FUTURE}"),
])
def test_each_kind_of_damage_is_caught(market, check, damage):
    market.execute(damage)
    assert market.rowcount > 0, "the damage changed nothing"
    assert check in failed(market)


def test_a_stock_split_is_known_not_a_failure(market):
    market.execute("UPDATE fact_eq_daily SET open_price = 2000, high_price = 2020, low_price = 1980, "
                   "close_price = 2000, volume = 20 WHERE trade_date = '2024-12-27'")
    market.execute(f"UPDATE fact_fno_daily SET settle_price = 2000 WHERE trade_date = '2024-12-27' AND {STOCK_FUTURE}")
    verdicts = result(market)
    assert verdicts[21] == "KNOWN"
    assert "FAIL" not in verdicts.values()
