"""Can luck explain it? Statistical tests for the exceptions of a VaR.

Every test here gives a p-value: how often plain luck would give a result this strange, or
stranger, if nothing is wrong with the VaR. Toss a fair coin 10 times:

  6 heads     p = 0.75    a fair coin is this uneven 75 times in 100. Nothing to see.
  9 heads     p = 0.02    a fair coin is this uneven 2 times in 100. Suspicious.

Below 0.05 we stop believing in luck. A pass is not a proof: it only means that nothing was found.
"""
import numpy as np
from scipy.special import xlogy
from scipy.stats import chi2

LUCK_LIMIT = 0.05       # the usual line: luck does this less than 1 time in 20


def kupiec(exceptions, days: int, share: float):
    """Return the p-value for this many exceptions, when `share` of the days should have one (Kupiec, 1995).

    It compares two explanations of the count: the promised share, and the share that was really seen.
    The better the second one fits, the higher the score and the smaller the p-value. Too many and too
    few exceptions both count as strange. `exceptions` can be one number or an array of them.
    """
    exceptions = np.asarray(exceptions)

    def fit(rate):
        # The log of how likely this count is with that rate. xlogy makes 0 x log(0) = 0, for a count of 0.
        return xlogy(exceptions, rate) + xlogy(days - exceptions, 1 - rate)

    score = 2 * (fit(exceptions / days) - fit(share))
    return chi2.sf(np.maximum(score, 0), df=1)      # rounding can make a perfect score -0.0000001


def luck_range(days: int, share: float) -> tuple[int, int]:
    """Return the lowest and the highest number of exceptions that luck can still explain."""
    counts = np.arange(days + 1)
    possible = counts[kupiec(counts, days, share) >= LUCK_LIMIT]
    return int(possible[0]), int(possible[-1])


def verdict(exceptions: int, days: int, share: float) -> str:
    """Return "pass", or what is wrong with the VaR. Too FEW exceptions mean that it is too HIGH."""
    if kupiec(exceptions, days, share) >= LUCK_LIMIT:
        return "pass"
    return "too high" if exceptions < days * share else "too low"
