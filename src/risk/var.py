"""How much can today's portfolio lose in one day? VaR and Expected Shortfall (ES), in rupees.

  95% VaR     the loss that only 1 day in 20 goes past. It is a line, not the worst case.
  99% VaR     the same for 1 day in 100.
  97.5% ES    the average loss on the worst 2.5% of days: how bad it gets past the line.

Three ways to work them out, all from the replay (src/risk/history.py):
  historical  sort the past days and read the loss off the list. No formula for the shape of the days.
  normal      take the usual size of a day, and assume that days follow the bell curve (parametric VaR).
  filtered    historical, after rescaling every past day from how wild it was then to how wild it is now.

The first two are shown for every past day and for the last 250, which count all their days equally.
The EWMA and GARCH rows start from the usual size of a day right now (src/risk/volatility.py).

Run from the project root:
    python -m src.risk.var      (about 15 seconds, changes nothing)
"""
import numpy as np
import pandas as pd
from scipy.stats import norm

from src.db import get_engine
from src.risk.history import LAKH, daily_table, read_history
from src.risk.volatility import Garch, ewma_sizes, fit_garch, garch_sizes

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

def normal_var(usual_size: float, confidence: float) -> float:
    """Return how far into the bell curve's loss side (1 - confidence) is left: 1.645 usual moves for 95%."""
    return norm.ppf(confidence) * usual_size


def normal_es(usual_size: float, confidence: float) -> float:
    """Return the bell curve's average loss past its VaR."""
    return norm.pdf(norm.ppf(confidence)) / (1 - confidence) * usual_size


# ---------- filtered: the past days, as wild as today ----------

def rescale_to_today(pnl: pd.Series, sizes: np.ndarray) -> pd.Series:
    """Return each day's profit x (tomorrow's usual size / that day's usual size)."""
    return pnl / sizes[:-1] * sizes[-1]


# ---------- the report ----------

def historical_row(pnl: pd.Series) -> dict[str, float]:
    return {"95% VaR": historical_var(pnl, 0.95), "99% VaR": historical_var(pnl, 0.99), "97.5% ES": historical_es(pnl, 0.975)}


def normal_row(usual_size: float) -> dict[str, float]:
    return {"95% VaR": normal_var(usual_size, 0.95), "99% VaR": normal_var(usual_size, 0.99), "97.5% ES": normal_es(usual_size, 0.975)}


def risk_table(pnl: pd.Series, garch: Garch | None = None) -> pd.DataFrame:
    """Return VaR and ES for daily profits listed oldest first, one row per method.

    With 250 days or fewer there is only the plain history: too little to learn how wildness changes.
    GARCH is fitted to these days, unless a model is given.
    """
    rows = {f"All {len(pnl):,} days, historical": historical_row(pnl),
            f"All {len(pnl):,} days, normal": normal_row(pnl.std())}
    if len(pnl) > RECENT_DAYS:
        recent = pnl.iloc[-RECENT_DAYS:]
        rows |= {f"Last {RECENT_DAYS} days, historical": historical_row(recent),
                 f"Last {RECENT_DAYS} days, normal": normal_row(recent.std())}
        for name, sizes in [("EWMA", ewma_sizes(pnl)), ("GARCH", garch_sizes(pnl, garch or fit_garch(pnl)))]:
            rows |= {f"{name}, normal": normal_row(sizes[-1]),
                     f"{name}, filtered": historical_row(rescale_to_today(pnl, sizes))}
    return pd.DataFrame(rows).T


def show(history: pd.DataFrame) -> None:
    kinds = daily_table(history, "kind").reindex(columns=["share", "gold", "future", "put"], fill_value=0)
    total = kinds.sum(axis=1)
    print(f"What today's portfolio can lose in one day, in lakh rupees (past days {kinds.index[0]} to {kinds.index[-1]})")
    for title, pnl in [("With hedges", total), ("Without hedges", kinds.share + kinds.gold)]:
        table = risk_table(pnl) / LAKH
        print(f"\n{title:28} " + " ".join(f"{column:>9}" for column in table.columns))
        for label, row in table.iterrows():
            print(f"  {label:26} " + " ".join(f"{amount:9.2f}" for amount in row))

    if len(total) > RECENT_DAYS:
        garch = fit_garch(total)
        print(f"\nUsual size of a day, with hedges: {total.std() / LAKH:.2f} over all days, {total.iloc[-RECENT_DAYS:].std() / LAKH:.2f} "
              f"over the last {RECENT_DAYS}. Now: {ewma_sizes(total)[-1] / LAKH:.2f} (EWMA), {garch_sizes(total, garch)[-1] / LAKH:.2f} (GARCH).")
        print(f"GARCH learned: react {garch.react:.3f}, keep {garch.keep:.3f}. It is pulled back to {garch.long_run_size / LAKH:.2f}, "
              f"and half of a shock is forgotten in {garch.half_life:.0f} days.")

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
