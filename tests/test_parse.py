"""Tests for the parser. They build tiny bhavcopy zips, so no real data is needed.

Run from the project root:  python -m pytest
"""
import zipfile
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from src.ingest import parse

OLD_CM, OLD_FO = "cm05JUL2024bhav.csv.zip", "fo05JUL2024bhav.csv.zip"
NEW_CM = "BhavCopy_NSE_CM_0_0_0_20240708_F_0000.csv.zip"
NEW_FO = "BhavCopy_NSE_FO_0_0_0_20240708_F_0000.csv.zip"

# The trailing comma is in NSE's real files and creates an extra empty column.
OLD_CM_TEXT = """SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,TOTTRDQTY,TOTTRDVAL,TIMESTAMP,TOTALTRADES,ISIN,
RELIANCE,EQ,3100,3180,3090,3177.25,3175,3108,1000,3150000.5,05-JUL-2024,90,INE002A01018,
SOMEBOND,GS,100,100,100,100,100,100,5,500,05-JUL-2024,1,IN0020200000,
"""
OLD_FO_TEXT = """INSTRUMENT,SYMBOL,EXPIRY_DT,STRIKE_PR,OPTION_TYP,OPEN,HIGH,LOW,CLOSE,SETTLE_PR,CONTRACTS,VAL_INLAKH,OPEN_INT,CHG_IN_OI,TIMESTAMP,
FUTIDX,NIFTY,25-Jul-2024,0,XX,24306.9,24419.2,24240,24379.4,24379.4,10,60.95,14171325,-371200,05-JUL-2024,
FUTSTK,TCS,25-Jul-2024,0,XX,0,0,0,4000,4001,0,0,175,0,05-JUL-2024,
OPTIDX,NIFTY,25-Jul-2024,24000,CE,500,520,480,510,0,4,24.51,1000,25,05-JUL-2024,
OPTIDX,BANKNIFTY,31-Jul-2024,52000,CE,500,520,480,510,510,4,30,1000,15,05-JUL-2024,
OPTSTK,TCS,25-Jul-2024,4000,PE,50,52,48,51,51,4,28,1000,175,05-JUL-2024,
"""
NEW_HEADER = ("TradDt,Sgmt,FinInstrmTp,ISIN,TckrSymb,SctySrs,XpryDt,FininstrmActlXpryDt,StrkPric,OptnTp,"
              "OpnPric,HghPric,LwPric,ClsPric,PrvsClsgPric,UndrlygPric,SttlmPric,OpnIntrst,"
              "ChngInOpnIntrst,TtlTradgVol,TtlTrfVal,TtlNbOfTxsExctd,NewBrdLotQty\n")
NEW_CM_TEXT = NEW_HEADER + """2024-07-08,CM,STK,INE002A01018,RELIANCE,EQ,,,,,3180,3200,3170,3201.8,3177.25,,3201.8,,,1000,3190000,95,1
2024-07-08,CM,STK,INE000000001,SMALLCO,SM,,,,,10,10,10,10,10,,10,,,100,1000,2,100
"""
NEW_FO_TEXT = NEW_HEADER + """2024-07-08,FO,IDF,,NIFTY,,2024-07-25,2024-07-25,,,24379.4,24399,24286.5,24375.6,24379.4,24320.55,24375.6,14239275,67950,10,6093900,9,25
2024-07-08,FO,STF,,TCS,,2024-07-25,2024-07-10,,,0,0,0,4000,4000,3990,4001,175,0,0,0,0,175
2024-07-08,FO,IDO,,NIFTY,,2024-07-25,2024-07-25,24000,CE,500,520,480,510,510,24320.55,510,1000,0,4,2451000,4,25
2024-07-08,FO,IDO,,BANKNIFTY,,2024-07-31,2024-07-31,52000,CE,500,520,480,510,510,52425,510,1000,0,4,3150600,4,15
2024-07-08,FO,STO,,TCS,,2024-07-25,2024-07-25,4000,PE,50,52,48,51,51,3990,51,1000,0,4,2835700,4,175
"""
FILES = {OLD_CM: OLD_CM_TEXT, OLD_FO: OLD_FO_TEXT, NEW_CM: NEW_CM_TEXT, NEW_FO: NEW_FO_TEXT}


@pytest.fixture
def parse_text(tmp_path):
    """Zip some CSV text under an NSE file name, then parse it."""
    def run(name, text=None):
        path = tmp_path / name
        with zipfile.ZipFile(path, "w") as z:
            z.writestr(name.removesuffix(".zip"), FILES[name] if text is None else text)
        return parse.parse_file(path)
    return run


# ---------- file names ----------

@pytest.mark.parametrize("name, expected", [
    (OLD_CM, (date(2024, 7, 5), "CM", "legacy")),
    (OLD_FO, (date(2024, 7, 5), "FO", "legacy")),
    (NEW_CM, (date(2024, 7, 8), "CM", "udiff")),
    (NEW_FO, (date(2024, 7, 8), "FO", "udiff")),
])
def test_describe_file(name, expected):
    assert parse.describe_file(Path(name)) == expected


def test_describe_file_rejects_other_names():
    with pytest.raises(parse.ParseError, match="not an NSE"):
        parse.describe_file(Path("Equity, new format (14 Nov 2025).zip"))


# ---------- both formats give the same layout ----------

@pytest.mark.parametrize("old, new, columns", [
    (OLD_CM, NEW_CM, parse.EQ_COLUMNS),
    (OLD_FO, NEW_FO, parse.FNO_COLUMNS),
])
def test_formats_share_columns_and_types(parse_text, old, new, columns):
    a, b = parse_text(old), parse_text(new)
    assert list(a.columns) == list(b.columns) == columns
    assert a.dtypes.to_dict() == b.dtypes.to_dict()


def test_same_contract_is_identical_across_the_format_change(parse_text):
    """Otherwise every contract alive in July 2024 would become two instruments."""
    a, b = parse_text(OLD_FO), parse_text(NEW_FO)
    pd.testing.assert_frame_equal(a[parse.CONTRACT_KEY], b[parse.CONTRACT_KEY])


# ---------- filtering ----------

@pytest.mark.parametrize("name", [OLD_CM, NEW_CM])
def test_only_eq_series_is_kept(parse_text, name):
    df = parse_text(name)
    assert list(df["symbol"]) == ["RELIANCE"]
    assert list(df["instrument_type"]) == ["EQ"]


@pytest.mark.parametrize("name", [OLD_FO, NEW_FO])
def test_keeps_all_futures_but_only_nifty_options(parse_text, name):
    df = parse_text(name)
    assert list(zip(df["symbol"], df["instrument_type"])) == [
        ("NIFTY", "FUTIDX"), ("TCS", "FUTSTK"), ("NIFTY", "OPTIDX")]


# ---------- cleaning ----------

def test_legacy_turnover_becomes_rupees(parse_text):
    assert parse_text(OLD_FO)["turnover"].tolist() == [6_095_000, 0, 2_451_000]
    assert parse_text(NEW_FO)["turnover"].tolist() == [6_093_900, 0, 2_451_000]
    assert parse_text(OLD_CM)["turnover"].tolist() == [3_150_000.5]     # already rupees


@pytest.mark.parametrize("name", [OLD_FO, NEW_FO])
def test_futures_have_no_strike_or_option_type(parse_text, name):
    df = parse_text(name)
    assert df["strike_price"].isna().tolist() == [True, True, False]
    assert df["option_type"].isna().tolist() == [True, True, False]


@pytest.mark.parametrize("name", [OLD_FO, NEW_FO])
def test_untraded_contract_has_null_not_zero_prices(parse_text, name):
    untraded = parse_text(name).iloc[1]
    assert untraded[["open_price", "high_price", "low_price"]].isna().all()
    assert (untraded["close_price"], untraded["volume"], untraded["turnover"]) == (4000, 0, 0)


def test_zero_settlement_becomes_null(parse_text):
    assert parse_text(OLD_FO)["settle_price"].isna().tolist() == [False, False, True]


def test_fields_missing_from_the_old_format_are_null(parse_text):
    old, new = parse_text(OLD_FO), parse_text(NEW_FO)
    assert old[["lot_size", "underlying_price"]].isna().all(axis=None)
    assert new["lot_size"].tolist() == [25, 175, 25]


def test_open_interest_and_its_change_are_not_swapped(parse_text):
    old, new = parse_text(OLD_FO).iloc[0], parse_text(NEW_FO).iloc[0]
    assert (old["open_interest"], old["change_in_oi"]) == (14_171_325, -371_200)
    assert (new["open_interest"], new["change_in_oi"]) == (14_239_275, 67_950)


def test_expiry_is_the_contract_expiry_not_the_early_end(parse_text):
    assert parse_text(NEW_FO)["expiry_date"].iloc[1] == pd.Timestamp("2024-07-25")


# ---------- bad files are refused ----------

@pytest.mark.parametrize("old_text, new_text, message", [
    ("05-JUL-2024", "04-JUL-2024", "don't match the file name"),
    ("CONTRACTS", "LOTS", "missing columns"),
    ("FUTSTK,TCS", "FUTXXX,TCS", "unknown instrument types"),
    ("24000,CE", "24000,XX", "neither CE nor PE"),
    ("24000,CE", "0,CE", "no strike price"),
    ("4000,4001", ",4001", "blank values in close_price"),
    ("4000,4001", "0,4001", "zero or negative"),
    ("FUTSTK,TCS", "FUTIDX,NIFTY", "appears twice"),
])
def test_bad_files_are_refused(parse_text, old_text, new_text, message):
    assert old_text in OLD_FO_TEXT
    with pytest.raises(parse.ParseError, match=message):
        parse_text(OLD_FO, OLD_FO_TEXT.replace(old_text, new_text))
