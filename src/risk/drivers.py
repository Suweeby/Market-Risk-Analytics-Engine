"""Where does the risk come from? Which holdings cause it, and which common forces move them.

Component VaR shares the main VaR (filtered historical with EWMA, see src/risk/var.py) out over the
holdings, so that the parts add up to it. A holding that loses on the portfolio's bad days gets a
large part. A hedge gains on those days, so its part is negative.

Two limits. The parts describe the portfolio as it is: selling a holding completely changes the VaR
by a different amount. And they use how the holdings moved together over all past days, which can
differ from recent weeks (in late 2026 gold moved against the shares, over five years it didn't).

PCA (principal component analysis) looks for hidden forces. The shares move every day, but mostly
together. PCA finds the one force that explains most of that movement, then the next one, and so on.

Run from the project root:
    python -m src.risk.drivers      (about 15 seconds, changes nothing)
"""
import numpy as np
import pandas as pd

from src.db import get_engine
from src.risk.history import LAKH, daily_table, read_history
from src.risk.var import RECENT_DAYS, historical_es, historical_var, rescale_to_today
from src.risk.volatility import ewma_sizes


# ---------- which holdings ----------

def own_var(pnl: pd.Series) -> float:
    """Return the main 95% VaR of one holding alone. So it is rescaled with its own sizes: one share can be calm in a wild market."""
    return historical_var(rescale_to_today(pnl, ewma_sizes(pnl)), 0.95)


def component_table(by_holding: pd.DataFrame) -> pd.DataFrame:
    """Share the main VaR and ES out over the holdings (one column each, one row per day). Largest part first."""
    sizes = ewma_sizes(by_holding.sum(axis=1))
    # For the parts, every holding is rescaled with the portfolio's sizes, so a day's holdings still add up to its total.
    rescaled = by_holding.mul(sizes[-1] / sizes[:-1], axis=0)
    total = rescaled.sum(axis=1)

    # VaR rests on a single point of the list, too little to share out. So it is shared by how much each holding
    # moves with the total (its covariance). ES is an average of days, so there each holding's own average is its part.
    share_of_moves = rescaled.apply(lambda holding: holding.cov(total)) / total.var()
    worst_days = total.nsmallest(max(1, int(len(total) * (1 - 0.975)))).index
    return pd.DataFrame({
        "own VaR": by_holding.apply(own_var),
        "part of VaR": share_of_moves * historical_var(total, 0.95),
        "part of ES": -rescaled.loc[worst_days].mean(),
    }).sort_values("part of VaR", ascending=False)


# ---------- which forces ----------

def common_forces(moves: pd.DataFrame) -> tuple[pd.Series, pd.DataFrame]:
    """Find the forces behind the daily moves (one column per holding), strongest first.

    Returns each force's strength (1 = as much movement as one average holding has), and its weights:
    how strongly, and in which direction, it moves each holding.
    Correlations are used, so a large or a jumpy holding doesn't count for more than the others.
    """
    strengths, weights = np.linalg.eigh(moves.corr())           # weakest first
    strengths, weights = strengths[::-1], weights[:, ::-1]
    weights = weights * np.where(weights.sum(axis=0) < 0, -1, 1)        # a force and its opposite are the same thing
    names = [f"Force {number}" for number in range(1, len(strengths) + 1)]
    return pd.Series(strengths, names), pd.DataFrame(weights, moves.columns, names)


def chance_limit(moves: pd.DataFrame) -> float:
    """Return the strength that chance alone can reach when holdings have nothing in common (Marchenko-Pastur).

    It is a strict limit: a force below it can still be real, but it is weak.
    """
    days, holdings = moves.shape
    return (1 + (holdings / days) ** 0.5) ** 2


def explained(pnl: pd.Series, moves: pd.DataFrame, weights: pd.DataFrame) -> pd.Series:
    """Return how much of the ups and downs of pnl each force explains (0 to 1)."""
    standard = (moves - moves.mean()) / moves.std()
    return (standard @ weights).corrwith(pnl) ** 2


# ---------- the report ----------

def show(history: pd.DataFrame) -> None:
    by_holding = daily_table(history, "holding")
    if len(by_holding) <= RECENT_DAYS:
        raise SystemExit(f"This needs more than {RECENT_DAYS} days of prices, and there are {len(by_holding)}.")
    total = by_holding.sum(axis=1)

    parts = component_table(by_holding) / LAKH
    var, es = parts["part of VaR"].sum(), parts["part of ES"].sum()
    print(f"Who causes the 95% VaR of {var:.2f} and the 97.5% ES of {es:.2f}? In lakh rupees, filtered with EWMA\n")
    print(f"{'':12} {'own VaR':>8} {'part of VaR':>12} {'':>6} {'part of ES':>11}")
    for holding, row in parts.iterrows():
        print(f"{holding:12} {row['own VaR']:8.2f} {row['part of VaR']:12.2f} {row['part of VaR'] / var:6.0%} "
              f"{row['part of ES']:11.2f} {row['part of ES'] / es:6.0%}")
    print(f"{'Together':12} {parts['own VaR'].sum():8.2f} {var:12.2f} {1:6.0%} {es:11.2f} {1:6.0%}")

    names = history.loc[history.kind.isin(["share", "gold"]), "holding"].unique()
    moves = by_holding[names]
    strengths, weights = common_forces(moves)
    real = strengths[strengths > chance_limit(moves)].index
    print(f"\nWhich common forces move the {len(names)} holdings, hedges left out? {len(real)} of {len(strengths)} are clearly stronger than chance\n")
    print(f"{'':28} " + " ".join(f"{force:>8}" for force in real))
    for label, row in [("Share of all their movement", strengths / len(strengths)),
                       ("Of the portfolio's profits", explained(total, moves, weights)),
                       ("The same without hedges", explained(moves.sum(axis=1), moves, weights))]:
        print(f"{label:28} " + " ".join(f"{row[force]:8.0%}" for force in real))
    print("\nHow strongly each one is moved:")
    for holding, row in weights[real].sort_values("Force 1", ascending=False).iterrows():
        print(f"  {holding:26} " + " ".join(f"{weight:8.2f}" for weight in row))


def main() -> None:
    connection = get_engine().raw_connection()
    try:
        with connection.cursor() as cursor:
            show(read_history(cursor))
    finally:
        connection.close()


if __name__ == "__main__":
    main()
