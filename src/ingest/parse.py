"""Turn NSE's bhavcopy zips into one clean table layout.

NSE changed its file format on 8 Jul 2024. This module reads the old (legacy)
and new (UDiFF) formats and returns the same columns, units and codes for both.
It only reads files: nothing is written to disk or to the database.

Run from the project root:
    python -m src.ingest.parse data/raw/fo/fo05JUL2024bhav.csv.zip   (preview one file)
    python -m src.ingest.parse --all                                 (check every file)
"""
import argparse
import re
from concurrent.futures import ProcessPoolExecutor
from datetime import date, datetime
from pathlib import Path

import pandas as pd

from src.ingest.download import MONTHS, RAW_DIR

LAKH = 100_000
OPTION_SYMBOLS = ["NIFTY"]          # the only options this project uses

# ---------- the clean layout (names match the database tables) ----------

INSTRUMENT_COLUMNS = ["symbol", "instrument_type", "expiry_date", "strike_price",
                      "option_type", "isin", "lot_size"]
EQ_COLUMNS = ["trade_date", *INSTRUMENT_COLUMNS,
              "open_price", "high_price", "low_price", "close_price", "prev_close",
              "volume", "turnover", "num_trades"]
FNO_COLUMNS = ["trade_date", *INSTRUMENT_COLUMNS,
               "open_price", "high_price", "low_price", "close_price", "settle_price",
               "underlying_price", "open_interest", "change_in_oi", "volume", "turnover"]
CONTRACT_KEY = ["symbol", "instrument_type", "expiry_date", "strike_price", "option_type"]
WHOLE_NUMBERS = ["lot_size", "volume", "num_trades", "open_interest", "change_in_oi"]
DECIMALS = ["strike_price", "open_price", "high_price", "low_price", "close_price",
            "prev_close", "settle_price", "underlying_price", "turnover"]

# ---------- NSE's column name -> our column name ----------

LEGACY_CM = {
    "TIMESTAMP": "trade_date", "SYMBOL": "symbol", "SERIES": "series", "ISIN": "isin",
    "OPEN": "open_price", "HIGH": "high_price", "LOW": "low_price", "CLOSE": "close_price",
    "PREVCLOSE": "prev_close", "TOTTRDQTY": "volume", "TOTTRDVAL": "turnover",
    "TOTALTRADES": "num_trades",
}
LEGACY_FO = {
    "TIMESTAMP": "trade_date", "INSTRUMENT": "instrument_type", "SYMBOL": "symbol",
    "EXPIRY_DT": "expiry_date", "STRIKE_PR": "strike_price", "OPTION_TYP": "option_type",
    "OPEN": "open_price", "HIGH": "high_price", "LOW": "low_price", "CLOSE": "close_price",
    "SETTLE_PR": "settle_price", "CONTRACTS": "volume", "VAL_INLAKH": "turnover",
    "OPEN_INT": "open_interest", "CHG_IN_OI": "change_in_oi",
}
_UDIFF_SHARED = {
    "TradDt": "trade_date", "TckrSymb": "symbol",
    "OpnPric": "open_price", "HghPric": "high_price", "LwPric": "low_price",
    "ClsPric": "close_price", "TtlTradgVol": "volume", "TtlTrfVal": "turnover",
}
UDIFF_CM = {
    **_UDIFF_SHARED, "SctySrs": "series", "ISIN": "isin",
    "PrvsClsgPric": "prev_close", "TtlNbOfTxsExctd": "num_trades",
}
# XpryDt, not FininstrmActlXpryDt: the second changes when a contract is ended
# early (e.g. the ITC demerger), which would make one contract look like two.
UDIFF_FO = {
    **_UDIFF_SHARED, "FinInstrmTp": "instrument_type", "XpryDt": "expiry_date",
    "StrkPric": "strike_price", "OptnTp": "option_type", "SttlmPric": "settle_price",
    "UndrlygPric": "underlying_price", "OpnIntrst": "open_interest",
    "ChngInOpnIntrst": "change_in_oi", "NewBrdLotQty": "lot_size",
}

LEGACY_TYPES = {code: code for code in ("FUTIDX", "FUTSTK", "OPTIDX", "OPTSTK")}
UDIFF_TYPES = {"IDF": "FUTIDX", "STF": "FUTSTK", "IDO": "OPTIDX", "STO": "OPTSTK"}

LEGACY_DATE = "%d-%b-%Y"            # 05-JUL-2024 or 25-Jul-2024
UDIFF_DATE = "%Y-%m-%d"             # 2025-11-14


class ParseError(Exception):
    """The file isn't what we expect. Better to stop than to load wrong data."""


# ---------- reading ----------

def describe_file(path: Path) -> tuple[date, str, str]:
    """Work out (trade date, segment, format) from NSE's own file name."""
    new = re.fullmatch(r"BhavCopy_NSE_(CM|FO)_0_0_0_(\d{8})_F_0000\.csv\.zip", path.name)
    if new:
        return datetime.strptime(new[2], "%Y%m%d").date(), new[1], "udiff"
    old = re.fullmatch(r"(cm|fo)(\d{2})([A-Z]{3})(\d{4})bhav\.csv\.zip", path.name)
    if old and old[3] in MONTHS:
        return date(int(old[4]), MONTHS.index(old[3]) + 1, int(old[2])), old[1].upper(), "legacy"
    raise ParseError(f"{path.name}: not an NSE bhavcopy file name")


def read_columns(path: Path, names: dict) -> pd.DataFrame:
    """Read only the columns we need and give them our names."""
    df = pd.read_csv(path, usecols=lambda column: column.strip() in names, low_memory=False)
    df = df.rename(columns=lambda column: names[column.strip()])
    absent = [theirs for theirs, ours in names.items() if ours not in df.columns]
    if absent:
        raise ParseError(f"{path.name}: missing columns {absent}")
    return df


# ---------- cleaning ----------

def zero_to_null(df: pd.DataFrame, columns: list[str]) -> None:
    """NSE writes 0 for "no price". Left alone, it would look like a real price of 0."""
    for column in columns:
        df[column] = df[column].where(df[column] != 0)


def clean_equity(df: pd.DataFrame) -> pd.DataFrame:
    df = df[df["series"].str.strip() == "EQ"].copy()
    df["instrument_type"] = "EQ"
    zero_to_null(df, ["open_price", "high_price", "low_price", "prev_close"])
    return df


def clean_derivatives(df: pd.DataFrame, file_format: str, name: str) -> pd.DataFrame:
    types = LEGACY_TYPES if file_format == "legacy" else UDIFF_TYPES
    codes = df["instrument_type"].str.strip()
    unknown = sorted(map(str, set(codes) - set(types)))
    if unknown:
        raise ParseError(f"{name}: unknown instrument types {unknown}")
    df["instrument_type"] = codes.map(types)

    is_future = df["instrument_type"].isin(["FUTIDX", "FUTSTK"])
    is_our_option = ((df["instrument_type"] == "OPTIDX")
                     & df["symbol"].str.strip().isin(OPTION_SYMBOLS))
    df = df[is_future | is_our_option].copy()

    # Legacy futures carry a dummy strike of 0 and option type XX.
    future = df["instrument_type"].isin(["FUTIDX", "FUTSTK"])
    df["strike_price"] = df["strike_price"].mask(future)
    df["option_type"] = df["option_type"].str.strip().mask(future)

    zero_to_null(df, ["open_price", "high_price", "low_price", "settle_price"])
    if file_format == "legacy":
        df["turnover"] = (df["turnover"] * LAKH).round(2)
    return df


def validate(df: pd.DataFrame, expected_date: date, segment: str, name: str) -> None:
    """Refuse anything that would put wrong rows in the database."""
    if df.empty:
        raise ParseError(f"{name}: no rows left after filtering")
    if set(df["trade_date"].dt.date) != {expected_date}:
        raise ParseError(f"{name}: the dates inside don't match the file name")

    required = ["symbol", "close_price", "volume"] + (["expiry_date"] if segment == "FO" else [])
    for column in required:
        if df[column].isna().any():
            raise ParseError(f"{name}: blank values in {column}")
    if (df["close_price"] <= 0).any():
        raise ParseError(f"{name}: close_price is zero or negative")

    options = df[df["instrument_type"].str.startswith("OPT")]
    if not options["option_type"].isin(["CE", "PE"]).all():
        raise ParseError(f"{name}: an option is neither CE nor PE")
    if not (options["strike_price"] > 0).all():
        raise ParseError(f"{name}: an option has no strike price")
    if df.duplicated(CONTRACT_KEY).any():
        raise ParseError(f"{name}: the same instrument appears twice")


def parse_file(path: Path) -> pd.DataFrame:
    """Read one bhavcopy and return clean rows: EQ_COLUMNS for CM, FNO_COLUMNS for FO."""
    path = Path(path)
    trade_date, segment, file_format = describe_file(path)
    names = {("CM", "legacy"): LEGACY_CM, ("CM", "udiff"): UDIFF_CM,
             ("FO", "legacy"): LEGACY_FO, ("FO", "udiff"): UDIFF_FO}[segment, file_format]
    date_style = LEGACY_DATE if file_format == "legacy" else UDIFF_DATE

    df = read_columns(path, names)
    df = clean_equity(df) if segment == "CM" else clean_derivatives(df, file_format, path.name)
    df["symbol"] = df["symbol"].str.strip()

    # Same columns, order and types every time; what a format lacks becomes NULL.
    df = df.reindex(columns=EQ_COLUMNS if segment == "CM" else FNO_COLUMNS)
    for column in ("trade_date", "expiry_date"):
        df[column] = pd.to_datetime(df[column], format=date_style)
    for column in df.columns.intersection(WHOLE_NUMBERS):
        df[column] = df[column].astype("Int64")     # Int64 (capital I) allows NULLs
    for column in df.columns.intersection(DECIMALS):
        df[column] = df[column].astype("float64")   # even if every value today is whole
    for column in ("option_type", "isin"):
        df[column] = df[column].astype("str")

    validate(df, trade_date, segment, path.name)
    return df.reset_index(drop=True)


# ---------- command line ----------

def _summary(path: Path) -> dict:
    """Parse one file for --all and report what happened instead of crashing."""
    try:
        trade_date, segment, file_format = describe_file(path)
        return {"segment": segment, "format": file_format, "rows": len(parse_file(path)),
                "error": None}
    except Exception as error:      # one bad file must not hide the others
        return {"segment": path.parent.name.upper(), "format": "?", "rows": 0,
                "error": str(error) if isinstance(error, ParseError)
                else f"{path.name}: {type(error).__name__}: {error}"}


def check_all(raw_dir: Path = RAW_DIR) -> int:
    """Parse every downloaded file, print totals and return the number of failures."""
    files = sorted([*(raw_dir / "cm").glob("*.zip"), *(raw_dir / "fo").glob("*.zip")])
    if not files:
        print(f"No files found in {raw_dir}")
        return 1
    print(f"Parsing {len(files):,} files, about a minute...", flush=True)
    with ProcessPoolExecutor(max_workers=4) as pool:
        results = pd.DataFrame(pool.map(_summary, files, chunksize=20))
    totals = results.groupby(["segment", "format"])["rows"].agg(files="count", rows="sum")
    print(totals.to_string(formatters={"rows": "{:,}".format}))
    failed = results["error"].dropna()
    for message in failed:
        print("FAILED", message)
    print(f"\nTotal {results['rows'].sum():,} rows, {len(failed)} files failed")
    return len(failed)


def main() -> None:
    parser = argparse.ArgumentParser(description="Parse NSE bhavcopy files.")
    parser.add_argument("file", nargs="?", type=Path, help="one zip to preview")
    parser.add_argument("--all", action="store_true", help="check every downloaded file")
    args = parser.parse_args()
    if args.all:
        raise SystemExit(1 if check_all() else 0)
    if args.file is None:
        parser.error("give a file, or use --all")

    df = parse_file(args.file)
    print(f"{args.file.name}: {len(df):,} clean rows")
    print(df["instrument_type"].value_counts().to_string())
    # One row per line would be too wide, so show the first rows turned on their side.
    print(df.groupby("instrument_type").head(1).T.to_string())


if __name__ == "__main__":
    main()
