"""One-off: fill instrument_isin for the days that were loaded before the table existed.

The loader fills it for every new day by itself, so a database built from scratch
never needs this. Create the table first (sql/01_schema.sql skips what already exists).

Run from the project root:
    python -m scripts.fill_isin_history            (show what was found, changes nothing)
    python -m scripts.fill_isin_history --load     (save it; safe to run twice)
"""
import argparse
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from src.db import get_engine
from src.ingest.download import RAW_DIR
from src.ingest.load import read_instruments, remember_isins
from src.ingest.parse import describe_file, parse_file


def read_pairs(path: Path) -> set[tuple[str, str]]:
    """Every (symbol, ISIN) in one stock file."""
    df = parse_file(path).dropna(subset="isin")
    return set(zip(df["symbol"], df["isin"]))


def main() -> None:
    parser = argparse.ArgumentParser(description="Fill instrument_isin from the stock files already loaded.")
    parser.add_argument("--load", action="store_true", help="save to the database")
    args = parser.parse_args()

    connection = get_engine().raw_connection()
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT trade_date FROM etl_load_log WHERE segment = 'CM'")
            loaded = {row[0] for row in cursor}
            files = [p for p in (RAW_DIR / "cm").glob("*.zip") if describe_file(p)[0] in loaded]
            if len(files) != len(loaded):
                raise SystemExit(f"{len(loaded):,} days are loaded but only {len(files):,} of their files are here. Nothing changed.")
            with ProcessPoolExecutor(max_workers=4) as pool:
                pairs = sorted(set().union(*pool.map(read_pairs, files, chunksize=20)))
            print(f"{len(files):,} stock files: {len({s for s, _ in pairs}):,} symbols with {len(pairs):,} ISINs")

            if args.load:
                ids, _ = read_instruments(cursor)
                remember_isins(cursor, [ids[symbol, "EQ", None, None, None] for symbol, _ in pairs],
                               [isin for _, isin in pairs])
                cursor.execute("SELECT count(*) FROM instrument_isin")
                print(f"instrument_isin now has {cursor.fetchone()[0]:,} rows")
                connection.commit()
            else:
                print("Preview only. Add --load to save.")
    finally:
        connection.rollback()
        connection.close()


if __name__ == "__main__":
    main()
