"""Can luck explain it? Statistical tests for the exceptions of a VaR.

Every test here gives a p-value: how often plain luck would give a result this strange, or
stranger, if nothing is wrong with the VaR. Toss a fair coin 10 times:

  6 heads     p = 0.75    a fair coin is this uneven 75 times in 100. Nothing to see.
  9 heads     p = 0.02    a fair coin is this uneven 2 times in 100. Suspicious.

Below 0.05 we stop believing in luck. A pass is not a proof: it only means that nothing was found.

  kupiec           is the NUMBER of exceptions right?
  christoffersen   is an exception more likely right after another one?
  both_tests       the two questions together
  traffic_light    the simple rule that bank regulators use: count, and look up the colour
  es_ratio         on the worst days, was the loss as big as the ES said?
"""
from typing import NamedTuple

import numpy as np
from scipy.special import xlogy
from scipy.stats import chi2

LUCK_LIMIT = 0.05       # the usual line: luck does this less than 1 time in 20


def fit(exceptions, days, rate):
    """Return the log of how likely this count is with that rate. xlogy makes 0 x log(0) = 0, for a count of 0."""
    return xlogy(exceptions, rate) + xlogy(days - exceptions, 1 - rate)


# ---------- the right number? ----------

def kupiec_score(exceptions, days: int, share: float):
    """Return how much better the share that was really seen fits than the promised one. 0 = no better."""
    exceptions = np.asarray(exceptions)
    score = 2 * (fit(exceptions, days, exceptions / days) - fit(exceptions, days, share))
    return np.maximum(score, 0)                     # rounding can make a perfect score -0.0000001


def kupiec(exceptions, days: int, share: float):
    """Return the p-value for this many exceptions, when `share` of the days should have one (Kupiec, 1995).

    It compares two explanations of the count: the promised share, and the share that was really seen.
    The better the second one fits, the higher the score and the smaller the p-value. Too many and too
    few exceptions both count as strange. `exceptions` can be one number or an array of them.
    """
    return chi2.sf(kupiec_score(exceptions, days, share), df=1)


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


# ---------- one right after another? ----------

class NextDays(NamedTuple):
    after_bad: int          # days that came right after an exception
    bad_again: int          # how many of those were an exception too
    after_calm: int         # days that came right after a day without one
    bad_after_calm: int     # how many of those were an exception


def next_days(past: np.ndarray) -> NextDays:
    """Count what happened on the day after. `past` is True for an exception, one value per trading day, oldest first."""
    before, after = np.asarray(past, dtype=bool)[:-1], np.asarray(past, dtype=bool)[1:]
    return NextDays(int(before.sum()), int((before & after).sum()), int((~before).sum()), int((~before & after).sum()))


def grouping_score(past: np.ndarray) -> float:
    """Return how much better two rates (after an exception, after a calm day) fit than one rate for every day."""
    n = next_days(past)
    bad, days = n.bad_again + n.bad_after_calm, n.after_bad + n.after_calm
    two_rates = (fit(n.bad_again, n.after_bad, n.bad_again / max(n.after_bad, 1))
                 + fit(n.bad_after_calm, n.after_calm, n.bad_after_calm / max(n.after_calm, 1)))
    return max(2 * (two_rates - fit(bad, days, bad / max(days, 1))), 0)


def christoffersen(past: np.ndarray) -> float:
    """Return the p-value for "yesterday's exception makes no difference today" (Christoffersen, 1998).

    A good VaR rises after a bad day, so the next day is no more dangerous than any other. The test sees
    only the very next day: exceptions that come a week apart, or all in one year, do not look grouped to it.
    """
    return float(chi2.sf(grouping_score(past), df=1))


def grouping_verdict(past: np.ndarray) -> str:
    """Return "pass", "grouped", or "spread out" when they avoid each other more than luck would."""
    if christoffersen(past) >= LUCK_LIMIT:
        return "pass"
    n = next_days(past)
    return "grouped" if n.bad_again / max(n.after_bad, 1) > n.bad_after_calm / max(n.after_calm, 1) else "spread out"


def both_tests(past: np.ndarray, share: float) -> float:
    """Return one p-value for the right number AND no grouping: the two scores added up."""
    return float(chi2.sf(kupiec_score(np.sum(past), len(past), share) + grouping_score(past), df=2))


# ---------- the traffic light ----------

LIGHT_DAYS = 250        # about one year of trading


def traffic_light(exceptions: int) -> str:
    """Return Basel's colour for this many exceptions past the 99% VaR in 250 days.

    About 2 or 3 are right. A good VaR has 5 or more about 11 times in 100, so yellow can be bad luck: it means
    "explain them". It has 10 or more about 3 times in 10,000, so red means that the VaR is almost certainly too low.
    Too FEW exceptions are always green. The rule only protects against a VaR that is too low.
    """
    return "green" if exceptions <= 4 else "yellow" if exceptions <= 9 else "red"


def exceptions_in_window(past: np.ndarray) -> np.ndarray:
    """Return the number of exceptions in every full 250 days, oldest first. The last one is about today."""
    so_far = np.concatenate([[0], np.cumsum(past)])
    return so_far[LIGHT_DAYS:] - so_far[:-LIGHT_DAYS]


# ---------- the ES ----------

def es_ratio(losses: np.ndarray, es: np.ndarray, share: float = 0.025) -> float:
    """Return the average of loss / ES on the worst 2.5% of the days. 1 = as bad as the ES said, 1.2 = 20% worse.

    "Worst" means compared with that day's ES: losing 5 when the ES was 2 is worse than losing 20 when it was 20.
    It is a comparison, not a test. A real test needs a 97.5% VaR for every day too, and only the ES is saved.
    """
    ratios = np.sort(np.asarray(losses) / np.asarray(es))
    return float(ratios[-max(1, int(len(ratios) * share)):].mean())
