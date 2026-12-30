"""How much can today's portfolio lose in one day? VaR and Expected Shortfall (ES), in rupees.

  95% VaR     the loss that only 1 day in 20 goes past. It is a line, not the worst case.
  99% VaR     the same for 1 day in 100.
  97.5% ES    the average loss on the worst 2.5% of days: how bad it gets past the line.

Two ways to work them out, both from the replay (src/risk/history.py):
  historical  sort the past days and read the loss off the list. No formula for the shape of the days.
  normal      measure the usual size of a day, and assume that days follow the bell curve (parametric VaR).

Each is shown for every past day and for the last 250. Neither is "the" VaR yet: Part 3.5
gives recent days more weight, and the main number is chosen there.

Run from the project root:
    python -m src.risk.var      (about 15 seconds, changes nothing)
"""
import numpy as np
import pandas as pd
from scipy.stats import norm

from src.db import get_engine
from src.risk.history import LAKH, daily_table, read_history

RECENT_DAYS = 250       # about one year of trading


# ---------- historical: read it off the past days ----------

def historical_var(pnl: pd.Series, confidence: float) -> float:
    """Return the loss that (1 - confidence) of the days went past, as a positive number."""
    return -np.percentile(pnl, 100 * (1 - confidence))


def historical_es(pnl: pd.Series, confidence: float) -> float:
    """Return the average loss on the worst (1 - confidence) of the days."""
    worst_days = max(1, int(len(pnl) * (1 - confidence)))
    return -np.sort(pnl)[:worst_days].mean()


# ---------- normal: assume the bell curve ----------
# The average daily profit is taken as 0, which is the cautious choice. The past average is
# flattered, because the 15 shares were picked in December 2026 from companies that did well.

def normal_var(pnl: pd.Series, confidence: float) -> float:
    """Return how far into the bell curve's loss side (1 - confidence) is left: 1.645 usual moves for 95%."""
    return norm.ppf(confidence) * np.std(pnl, ddof=1)


def normal_es(pnl: pd.Series, confidence: float) -> float:
    """Return the bell curve's average loss past its VaR."""
    return norm.pdf(norm.ppf(confidence)) / (1 - confidence) * np.std(pnl, ddof=1)


# ---------- the report ----------

def risk_table(pnl: pd.Series) -> pd.DataFrame:
    """Return VaR and ES for daily profits listed oldest first: one row per period and method."""
    periods = {f"All {len(pnl):,} days": pnl}
    if len(pnl) > RECENT_DAYS:
        periods[f"Last {RECENT_DAYS} days"] = pnl.iloc[-RECENT_DAYS:]
    return pd.DataFrame({
        f"{period}, {method}": {"95% VaR": var(days, 0.95), "99% VaR": var(days, 0.99), "97.5% ES": es(days, 0.975)}
        for period, days in periods.items()
        for method, var, es in [("historical", historical_var, historical_es), ("normal", normal_var, normal_es)]
    }).T


def show(history: pd.DataFrame) -> None:
    kinds = daily_table(history, "kind").reindex(columns=["share", "gold", "future", "put"], fill_value=0)
    total = kinds.sum(axis=1)
    print(f"What today's portfolio can lose in one day, in lakh rupees (past days {kinds.index[0]} to {kinds.index[-1]})")
    for title, pnl in [("With hedges", total), ("Without hedges", kinds.share + kinds.gold)]:
        table = risk_table(pnl) / LAKH
        print(f"\n{title:28} " + " ".join(f"{column:>9}" for column in table.columns))
        for label, row in table.iterrows():
            print(f"  {label:26} " + " ".join(f"{amount:9.2f}" for amount in row))

    line = historical_var(total, 0.95)
    print(f"\n{(total < -line).sum()} of the {len(total):,} days lost more than the first 95% VaR. "
          f"The worst, {total.idxmin()}, lost {-total.min() / LAKH:.2f}.")
    unmatched = history.is_similar.eq(False).sum()         # it is empty for the other kinds
    print(f"On {unmatched} days no put like the one held was listed, so the usual one was replayed (v_similar_put).")


def main() -> None:
    connection = get_engine().raw_connection()
    try:
        with connection.cursor() as cursor:
            show(read_history(cursor))
    finally:
        connection.close()


if __name__ == "__main__":
    main()
