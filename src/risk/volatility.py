"""How wild are the days right now? Two estimates of the usual size of tomorrow's move.

Wild days come in groups: a big move is often followed by another. So the last few weeks
say more about tomorrow than a day from 2022 does. Both methods update one number every day,
the variance (the usual size, squared):

  EWMA         tomorrow = 94% x today's estimate + 6% x today's move squared
  GARCH(1,1)   tomorrow = base + keep x today's estimate + react x today's move squared

EWMA has fixed weights and simply follows the market. GARCH learns its three numbers from the
data, and its base pulls the estimate back to a normal level after a wild or a calm spell.

The average daily move is taken as 0, as in src/risk/var.py. Used by src/risk/var.py.
"""
from typing import NamedTuple

import numpy as np
import pandas as pd
from scipy.optimize import minimize

EWMA_KEEP = 0.94        # the usual choice for daily data (RiskMetrics, 1996)
FIRST_DAYS = 75         # their average starts the estimate; after about 75 more days the start no longer matters


class Garch(NamedTuple):
    base: float         # in squared rupees
    react: float        # how much one move counts
    keep: float         # how much of the old estimate stays

    @property
    def long_run_size(self) -> float:
        """The usual size of a day that the estimate is pulled back to."""
        return (self.base / (1 - self.react - self.keep)) ** 0.5

    @property
    def half_life(self) -> float:
        """Days until half of a shock is forgotten."""
        return np.log(0.5) / np.log(self.react + self.keep)


def follow(squares: np.ndarray, base: float, react: float, keep: float) -> np.ndarray:
    """Return the variance expected for each day from the days before it. The last one, an extra, is for tomorrow."""
    variances = [squares[:FIRST_DAYS].mean()]
    for square in squares.tolist():
        variances.append(base + react * square + keep * variances[-1])
    return np.array(variances)


def ewma_sizes(pnl: pd.Series) -> np.ndarray:
    """Return the usual size of a move expected for each day, and for tomorrow at the end."""
    return np.sqrt(follow(np.square(pnl.to_numpy()), 0, 1 - EWMA_KEEP, EWMA_KEEP))


def garch_sizes(pnl: pd.Series, model: Garch) -> np.ndarray:
    """Return the usual size of a move expected for each day, and for tomorrow at the end."""
    return np.sqrt(follow(np.square(pnl.to_numpy()), *model))


def fit_garch(pnl: pd.Series) -> Garch:
    """Find the three numbers that make the days we really had the most likely (maximum likelihood)."""
    squares = np.square(pnl.to_numpy())
    scale = squares.mean()              # the search works best with numbers near 1
    squares = squares / scale

    def unlikeliness(numbers) -> float:
        variances = follow(squares, *numbers)[:-1]
        return 0.5 * np.sum(np.log(variances) + squares / variances)

    # The search can stop in the wrong place, so start it from four and keep the best.
    searches = [minimize(unlikeliness, (1 - react - keep, react, keep), method="SLSQP",
                         bounds=[(1e-6, 2), (0, 1), (0, 0.9999)],
                         constraints={"type": "ineq", "fun": lambda numbers: 0.9999 - numbers[1] - numbers[2]})
                for react, keep in [(0.05, 0.90), (0.10, 0.80), (0.03, 0.95), (0.15, 0.60)]]
    finished = [search for search in searches if search.success]
    if not finished:
        raise ValueError("GARCH could not be fitted to these days.")
    base, react, keep = min(finished, key=lambda search: search.fun).x
    return Garch(base * scale, react, keep)
