"""Read the replay: what today's portfolio would have gained or lost on each past day, in rupees.

Every risk number in Parts 3.4 to 3.6 starts from here. The profits themselves are worked
out in the database, by sql/13_portfolio_pnl.sql.

Run from the project root:
    python -m src.risk.history      (prints a summary, changes nothing)
"""
import pandas as pd

from src.db import get_engine

LAKH = 100_000


def read_history(cursor) -> pd.DataFrame:
    """Return one row per position per day: trade_date, holding, kind, sector, pnl, is_similar.

    is_similar is only filled for the put: False on days without a put like the one held (v_similar_put).

    Refuses to continue when a position has no move on some day. Counting it as 0 would
    make the portfolio look safer than it is.
    """
    cursor.execute("SELECT trade_date, holding, kind, sector, pnl, is_similar FROM v_position_pnl ORDER BY trade_date, holding")
    history = pd.DataFrame(cursor.fetchall(), columns=["trade_date", "holding", "kind", "sector", "pnl", "is_similar"])
    if history.empty:
        raise SystemExit("There is no portfolio to replay. Run  python -m src.risk.portfolio --load  first.")
    holes = history[history.pnl.isna()]
    if len(holes):
        first = holes.iloc[0]
        raise ValueError(f"Moves missing: {len(holes)}, for example {first.holding} on {first.trade_date}. "
                         "Use holdings that traded on every day.")
    return history.astype({"pnl": float})


def daily_table(history: pd.DataFrame, column: str) -> pd.DataFrame:
    """One row per day and one column per holding, kind or sector. Each row adds up to that day's profit."""
    return history.pivot_table(index="trade_date", columns=column, values="pnl", aggfunc="sum")


def show(history: pd.DataFrame) -> None:
    kinds = daily_table(history, "kind").reindex(columns=["share", "gold", "future", "put"], fill_value=0) / LAKH
    total, unhedged = kinds.sum(axis=1), kinds.share + kinds.gold
    print(f"Today's portfolio on {len(kinds):,} past days, {kinds.index[0]} to {kinds.index[-1]}, in lakh rupees\n")

    print(f"{'':28} {'with hedges':>12} {'without hedges':>15}")
    for label, measure in [("Usual size of a daily move", pd.Series.std), ("Worst day", pd.Series.min), ("Best day", pd.Series.max)]:
        print(f"{label:28} {measure(total):12.2f} {measure(unhedged):15.2f}")
    print(f"{'Days with a loss':28} {(total < 0).sum():12,} {(unhedged < 0).sum():15,}")

    print("\nThe five worst days, and where the loss came from:")
    print(f"{'day':12} {'total':>8} {'shares':>8} {'gold':>8} {'future':>8} {'put':>8}")
    for day in total.nsmallest(5).index:
        print(f"{day!s:12} {total[day]:8.2f} " + " ".join(f"{amount:8.2f}" for amount in kinds.loc[day]))


def main() -> None:
    connection = get_engine().raw_connection()
    try:
        with connection.cursor() as cursor:
            show(read_history(cursor))
    finally:
        connection.close()


if __name__ == "__main__":
    main()
