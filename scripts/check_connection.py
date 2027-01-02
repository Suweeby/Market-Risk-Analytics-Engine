"""Does the database answer, and can pandas write a table to it and read it back? For use after the setup.

Run from the project root (nothing stays in the database):
    python -m scripts.check_connection

Don't give a script a name that starts with test_: pytest would run it in every test run.
"""
import pandas as pd
from sqlalchemy import text

from src.db import get_engine


def main() -> None:
    # Everything happens in one transaction that is never committed. So the table disappears, even if a step fails.
    with get_engine().connect() as connection:
        print(connection.execute(text("SELECT version()")).scalar())
        prices = pd.DataFrame({"symbol": ["RELIANCE", "TCS"], "close": [2900.50, 4100.00]})
        prices.to_sql("_smoke_test", connection, if_exists="replace", index=False)
        print(pd.read_sql("SELECT * FROM _smoke_test", connection))
    print("Setup OK")


if __name__ == "__main__":
    main()
