"""Tests for the loader, run against your real Postgres server but not your real tables.

The cursor fixture (conftest.py) gives each test its own empty tables and undoes everything.

Run from the project root:  python -m pytest
"""
from datetime import date

import psycopg2
import pytest

from conftest import finish
from src.ingest import load, parse

DAY_1, DAY_2 = date(2024, 12, 26), date(2024, 12, 27)


def stocks(day, isin="INE081A01012", close=100.0):
    return finish([{"trade_date": day, "symbol": "TATASTEEL", "instrument_type": "EQ", "isin": isin,
                    "close_price": close, "volume": 10, "turnover": 1000.55, "num_trades": 3}],
                  parse.EQ_COLUMNS)


def contracts(day, lot_size=25):
    """One option and one untraded future, like the real NIFTY 24000 CE of March 2025."""
    shared = {"trade_date": day, "symbol": "NIFTY", "expiry_date": "2025-03-27", "lot_size": lot_size}
    return finish([
        {**shared, "instrument_type": "OPTIDX", "strike_price": 24000, "option_type": "CE",
         "open_price": 750, "close_price": 757.6, "volume": 8965, "open_interest": 701850},
        {**shared, "instrument_type": "FUTIDX", "close_price": 24100, "volume": 0, "open_interest": 0},
    ], parse.FNO_COLUMNS)


def query(cursor, sql):
    cursor.execute(sql)
    return cursor.fetchall()


def test_rows_reach_the_right_tables(cursor):
    ids, isins = load.read_instruments(cursor)
    assert load.load_day(cursor, stocks(DAY_1), DAY_1, "CM", "udiff", ids, isins) == 1
    assert load.load_day(cursor, contracts(DAY_1), DAY_1, "FO", "udiff", ids, isins) == 2

    assert query(cursor, "SELECT close_price::float8, turnover::float8, num_trades FROM fact_eq_daily") == [
        (100.0, 1000.55, 3)]
    assert query(cursor, "SELECT segment, source_format, rows_loaded FROM etl_load_log ORDER BY 1") == [
        ("CM", "udiff", 1), ("FO", "udiff", 2)]
    assert query(cursor, "SELECT trade_date FROM dim_date WHERE is_trading_day") == [(DAY_1,)]


def test_blank_prices_arrive_as_null(cursor):
    load.load_day(cursor, contracts(DAY_1), DAY_1, "FO", "udiff", *load.read_instruments(cursor))
    assert query(cursor, "SELECT f.open_price, d.strike_price, d.option_type FROM fact_fno_daily f "
                         "JOIN dim_instrument d USING (instrument_id) WHERE instrument_type = 'FUTIDX'") == [
        (None, None, None)]


def test_same_contract_next_day_reuses_its_id_and_keeps_both_lot_sizes(cursor):
    ids, isins = load.read_instruments(cursor)
    load.load_day(cursor, contracts(DAY_1, lot_size=25), DAY_1, "FO", "udiff", ids, isins)
    ids, isins = load.read_instruments(cursor)      # as if the loader had been restarted
    load.load_day(cursor, contracts(DAY_2, lot_size=75), DAY_2, "FO", "udiff", ids, isins)

    assert query(cursor, "SELECT count(*) FROM dim_instrument") == [(2,)]
    assert query(cursor, "SELECT trade_date, lot_size FROM fact_fno_daily f JOIN dim_instrument d "
                         "USING (instrument_id) WHERE option_type = 'CE' ORDER BY 1") == [(DAY_1, 25), (DAY_2, 75)]


def test_loading_a_day_twice_is_refused(cursor):
    ids, isins = load.read_instruments(cursor)
    load.load_day(cursor, stocks(DAY_1), DAY_1, "CM", "udiff", ids, isins)
    with pytest.raises(psycopg2.errors.UniqueViolation):
        load.load_day(cursor, stocks(DAY_1), DAY_1, "CM", "udiff", ids, isins)


@pytest.mark.parametrize("first, second", [
    ((DAY_1, "OLD"), (DAY_2, "NEW")),
    ((DAY_2, "NEW"), (DAY_1, "OLD")),       # an older file loaded late must not win
])
def test_newest_isin_is_kept(cursor, first, second):
    ids, isins = load.read_instruments(cursor)
    for day, isin in (first, second):
        load.load_day(cursor, stocks(day, isin), day, "CM", "udiff", ids, isins)
    assert query(cursor, "SELECT isin FROM dim_instrument") == [("NEW",)]


def test_every_isin_a_stock_has_had_is_remembered(cursor):
    ids, isins = load.read_instruments(cursor)
    for day, isin in ((date(2024, 12, 24), "OLD"), (DAY_1, "OLD"), (DAY_2, "NEW")):
        load.load_day(cursor, stocks(day, isin), day, "CM", "udiff", ids, isins)
    load.load_day(cursor, contracts(DAY_1), DAY_1, "FO", "udiff", ids, isins)       # futures and options have none
    assert query(cursor, "SELECT symbol, i.isin FROM instrument_isin i JOIN dim_instrument USING (instrument_id) "
                         "ORDER BY i.isin") == [("TATASTEEL", "NEW"), ("TATASTEEL", "OLD")]


def test_files_to_load_skips_loaded_days_and_sorts_by_date(tmp_path):
    old_cm, old_fo = "cm05JUL2024bhav.csv.zip", "fo05JUL2024bhav.csv.zip"
    new_cm = "BhavCopy_NSE_CM_0_0_0_20240708_F_0000.csv.zip"
    for folder, name in (("cm", new_cm), ("cm", old_cm), ("fo", old_fo)):
        (tmp_path / folder).mkdir(exist_ok=True)
        (tmp_path / folder / name).touch()

    def names(start=None, end=None, loaded=()):
        return [p.name for p in load.files_to_load(tmp_path, start, end, set(loaded))]

    assert names() == [old_cm, old_fo, new_cm]
    assert names(loaded=[(date(2024, 7, 5), "CM")]) == [old_fo, new_cm]
    assert names(start=date(2024, 7, 6)) == [new_cm]
    assert names(end=date(2024, 7, 5)) == [old_cm, old_fo]
