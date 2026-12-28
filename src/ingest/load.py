"""Load the parsed bhavcopies into Postgres.

Each file is one transaction: its new instruments, its daily rows and its line
in etl_load_log are saved together or not at all. Files already in etl_load_log
are skipped, so it is safe to stop (Ctrl+C) and run the same command again.

Run from the project root:
    python -m src.ingest.load --start 2024-07-01 --end 2024-07-31
    python -m src.ingest.load            (every downloaded file not loaded yet)
"""
import argparse
import io
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from pathlib import Path

import pandas as pd
from psycopg2.extras import execute_values

from src.db import get_engine
from src.ingest.download import RAW_DIR
from src.ingest.parse import CONTRACT_KEY, describe_file, parse_file

BATCH_FILES = 40        # parsed in parallel, then loaded in date order

FACT_TABLES = {
    "CM": ("fact_eq_daily",
           ["trade_date", "instrument_id", "open_price", "high_price", "low_price",
            "close_price", "prev_close", "volume", "turnover", "num_trades"]),
    "FO": ("fact_fno_daily",
           ["trade_date", "instrument_id", "open_price", "high_price", "low_price",
            "close_price", "settle_price", "underlying_price", "open_interest",
            "change_in_oi", "volume", "turnover", "lot_size"]),
}

# Dates as text and strikes as plain numbers, so keys from Postgres and pandas match.
KEY_AND_ID = ("symbol, instrument_type, expiry_date::text, strike_price::float8, "
              "option_type, instrument_id, isin")


class LoadError(Exception):
    """Something doesn't add up, so this file is not saved."""


# ---------- instruments: finding or creating each instrument_id ----------

def read_instruments(cursor) -> tuple[dict, dict]:
    """Return {contract key: instrument_id} and {instrument_id: isin} from the database."""
    cursor.execute(f"SELECT {KEY_AND_ID} FROM dim_instrument")
    ids, isins = {}, {}
    for *key, instrument_id, isin in cursor:
        ids[tuple(key)] = instrument_id
        isins[instrument_id] = isin
    return ids, isins


def contract_keys(df: pd.DataFrame) -> list[tuple]:
    """One (symbol, type, expiry, strike, option type) per row, with None for blanks."""
    key = df[CONTRACT_KEY].copy()
    key["expiry_date"] = key["expiry_date"].dt.strftime("%Y-%m-%d")
    key = key.astype(object).where(key.notna(), None)
    return list(key.itertuples(index=False, name=None))


def add_new_instruments(cursor, keys: list[tuple], file_isins: list, ids: dict, isins: dict) -> int:
    """Insert instruments we haven't seen before. Updates ids and isins; returns how many."""
    new = {key: isin for key, isin in zip(keys, file_isins) if key not in ids}
    if not new:
        return 0
    rows = execute_values(
        cursor,
        "INSERT INTO dim_instrument (symbol, instrument_type, expiry_date, strike_price, "
        f"option_type, isin) VALUES %s RETURNING {KEY_AND_ID}",
        [(*key, isin) for key, isin in new.items()],
        template="(%s, %s, %s::date, %s, %s, %s)", page_size=5000, fetch=True)
    for *key, instrument_id, isin in rows:
        ids[tuple(key)] = instrument_id
        isins[instrument_id] = isin
    return len(rows)


def keep_latest_isins(cursor, trade_date: date, row_ids: list[int], file_isins: list,
                      isins: dict) -> None:
    """A split gives a stock a new ISIN. Store the newest, whatever order files load in."""
    changed = [(i, isin) for i, isin in zip(row_ids, file_isins) if isin != isins[i]]
    if not changed:
        return
    cursor.execute("SELECT max(trade_date) FROM etl_load_log WHERE segment = 'CM'")
    latest_loaded = cursor.fetchone()[0]
    if latest_loaded and trade_date < latest_loaded:
        return
    execute_values(cursor, "UPDATE dim_instrument AS d SET isin = v.isin "
                           "FROM (VALUES %s) AS v (id, isin) WHERE d.instrument_id = v.id", changed)
    isins.update(changed)


def remember_isins(cursor, row_ids: list[int], file_isins: list) -> None:
    """Keep every ISIN a stock has had. A share that was renamed and later split is linked by an old one."""
    execute_values(cursor, "INSERT INTO instrument_isin (instrument_id, isin) VALUES %s ON CONFLICT DO NOTHING",
                   [(i, isin) for i, isin in zip(row_ids, file_isins) if isin], page_size=5000)


# ---------- loading one file ----------

def load_day(cursor, df: pd.DataFrame, trade_date: date, segment: str, file_format: str,
             ids: dict, isins: dict) -> int:
    """Load one parsed file and log it. The caller commits or rolls back."""
    keys = contract_keys(df)
    file_isins = df["isin"].astype(object).where(df["isin"].notna(), None).tolist()
    add_new_instruments(cursor, keys, file_isins, ids, isins)
    row_ids = [ids[key] for key in keys]
    if segment == "CM":
        keep_latest_isins(cursor, trade_date, row_ids, file_isins, isins)
        remember_isins(cursor, row_ids, file_isins)

    # COPY sends all the rows in one go, far faster than one INSERT per row.
    table, columns = FACT_TABLES[segment]
    text = io.StringIO()
    df.assign(instrument_id=row_ids)[columns].to_csv(
        text, index=False, header=False, date_format="%Y-%m-%d")     # blanks become NULL
    text.seek(0)
    cursor.copy_expert(f"COPY {table} ({', '.join(columns)}) FROM STDIN WITH (FORMAT csv)", text)
    if cursor.rowcount != len(df):
        raise LoadError(f"{trade_date} {segment}: sent {len(df)} rows, saved {cursor.rowcount}")

    cursor.execute("UPDATE dim_date SET is_trading_day = TRUE "
                   "WHERE trade_date = %s AND NOT is_trading_day", (trade_date,))
    cursor.execute("INSERT INTO etl_load_log (trade_date, segment, source_format, rows_loaded) "
                   "VALUES (%s, %s, %s, %s)", (trade_date, segment, file_format, len(df)))
    return len(df)


# ---------- loading many files ----------

def files_to_load(raw_dir: Path, start: date | None, end: date | None, loaded: set) -> list[Path]:
    """Downloaded files in date order, leaving out those already in etl_load_log."""
    found = []
    for path in [*(raw_dir / "cm").glob("*.zip"), *(raw_dir / "fo").glob("*.zip")]:
        trade_date, segment, _ = describe_file(path)
        if (trade_date, segment) in loaded or (start and trade_date < start) or (end and trade_date > end):
            continue
        found.append((trade_date, segment, path))
    return [path for *_, path in sorted(found)]


def load_files(connection, files: list[Path]) -> int:
    """Parse and load the files, committing after each one. Returns the rows loaded."""
    total, began = 0, time.perf_counter()
    with connection.cursor() as cursor:
        ids, isins = read_instruments(cursor)
        with ProcessPoolExecutor(max_workers=4) as pool:
            for i in range(0, len(files), BATCH_FILES):
                batch = files[i:i + BATCH_FILES]
                for path, df in zip(batch, pool.map(parse_file, batch)):
                    total += load_day(cursor, df, *describe_file(path), ids, isins)
                    connection.commit()
                print(f"up to {describe_file(batch[-1])[0]}: {i + len(batch):,} of {len(files):,} files, "
                      f"{total:,} rows, {(time.perf_counter() - began) / 60:.1f} min", flush=True)
    return total


def main() -> None:
    parser = argparse.ArgumentParser(description="Load downloaded bhavcopies into Postgres.")
    parser.add_argument("--start", type=date.fromisoformat, help="first date, YYYY-MM-DD")
    parser.add_argument("--end", type=date.fromisoformat, help="last date, YYYY-MM-DD")
    args = parser.parse_args()

    connection = get_engine().raw_connection()
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT trade_date, segment FROM etl_load_log")
            loaded = set(cursor.fetchall())
        files = files_to_load(RAW_DIR, args.start, args.end, loaded)
        print(f"{len(loaded):,} files already loaded, {len(files):,} to load", flush=True)
        if files:
            load_files(connection, files)
            with connection.cursor() as cursor:
                cursor.execute("ANALYZE")       # refresh the statistics Postgres plans queries with
            connection.commit()
        with connection.cursor() as cursor:
            cursor.execute("SELECT segment, count(*), sum(rows_loaded), min(trade_date), max(trade_date) "
                           "FROM etl_load_log GROUP BY segment ORDER BY segment")
            print("\nIn the database now:")
            for segment, days, rows, first, last in cursor:
                print(f"  {segment}: {days:,} days, {rows:,} rows, {first} to {last}")
    except KeyboardInterrupt:
        raise SystemExit("\nStopped by you. Finished files are saved; run the same command to continue.")
    finally:
        connection.rollback()       # drops only a half-loaded file; finished ones are committed
        connection.close()


if __name__ == "__main__":
    main()
