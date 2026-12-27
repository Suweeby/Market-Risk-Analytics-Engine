"""Shared by the database tests: temporary tables, and a builder for parsed rows."""
from pathlib import Path

import pandas as pd
import pytest
from sqlalchemy.exc import OperationalError

from src.db import get_engine
from src.ingest import parse


@pytest.fixture
def cursor():
    try:
        connection = get_engine().raw_connection()
    except (OperationalError, TypeError):       # TypeError: no .env, so no port number
        pytest.skip("Postgres is not available")
    try:
        with connection.cursor() as cur:
            cur.execute("CREATE SCHEMA riskdesk_pytest")
            cur.execute("SET LOCAL search_path TO riskdesk_pytest")     # hides the real tables
            for name in ("01_schema.sql", "02_dim_date.sql"):
                cur.execute(Path("sql", name).read_text(encoding="utf-8"))
            yield cur
    finally:
        connection.rollback()
        connection.close()


def finish(rows: list[dict], columns: list[str]) -> pd.DataFrame:
    """Build a table with the same columns and types as parse_file returns."""
    df = pd.DataFrame(rows).reindex(columns=columns)
    for column in ("trade_date", "expiry_date"):
        df[column] = pd.to_datetime(df[column])
    for column in df.columns.intersection(parse.WHOLE_NUMBERS):
        df[column] = df[column].astype("Int64")
    for column in df.columns.intersection(parse.DECIMALS):
        df[column] = df[column].astype("float64")
    return df
