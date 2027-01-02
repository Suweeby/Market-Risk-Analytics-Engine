"""Is the portfolio hedged enough? The same shares and gold with fewer or more hedges, side by side.

Two hedges are held: NIFTY futures sold, and NIFTY puts bought. Both gain when NIFTY falls, but they cost different things:
  future   costs nothing to sell, but it takes away part of every rise of NIFTY.
  put      costs its price, and never more. It hardly helps on an ordinary bad day, and a lot in a crash.

Twice the lots gain or lose exactly twice as much, on every past day and in every stress test. So the results of today's
hedges only have to be multiplied. They come from several tables, each filled by its own command, and a forgotten command
leaves the results of an older portfolio behind. So the portfolio is replayed once more: the saved daily profits and the
saved main VaR must be the ones it gives. If not, the program stops.

Know the limits: only the number of lots changes, not the kind of put. The put needs to be bought again when it ends,
at the price of that day. Trading costs, and the deposit that NSE asks for a sold future, are left out.

Run from the project root (about 20 seconds, changes nothing):
    python -m src.memo.hedges
"""
from datetime import date
from typing import NamedTuple

import pandas as pd

from src.db import get_engine
from src.risk.history import LAKH, daily_table, read_history
from src.risk.var import historical_row, rescale_to_today
from src.risk.volatility import ewma_sizes

DAYS_A_YEAR = 250
RUN_AGAIN = ("Run these again, in this order:  python -m src.risk.portfolio --load,  python -m src.risk.daily_var --load,  "
             "python -m src.backtest.report --load,  python -m src.stress.save --load")


class Plan(NamedTuple):
    name: str
    future: float           # times the futures sold now
    put: float              # times the puts held now


PLANS = [Plan("No hedges", 0, 0), Plan("Now", 1, 1), Plan("Twice the future", 2, 1), Plan("Twice the put", 1, 2), Plan("Twice both", 2, 2)]


class Results(NamedTuple):
    as_of: date
    kind: pd.Series         # share, gold, future or put, per holding
    days: pd.DataFrame      # profit in rupees: one row per past day, one column per holding
    tests: pd.DataFrame     # the same, one row per stress test
    crashes: list[str]      # the tests that really happened
    delta: pd.Series        # rupees gained when NIFTY rises 1%, per holding
    exposure: pd.Series     # rupees that move with the market, per holding. Below 0 for the sold future
    lots: dict[str, int]    # lots held now, of the future and the put. Sold futures count as a positive number here
    put_price: float        # what all the puts held now cost, in rupees


# ---------- the comparison ----------

def sizes(plan: Plan, kind: pd.Series) -> pd.Series:
    """Return how many times each holding is held in this plan. Shares and gold stay as they are."""
    return kind.map({"future": plan.future, "put": plan.put}).fillna(1.0).astype(float)


def cancel_nifty(results: Results) -> Plan:
    """Return the plan that sells just enough futures to cancel NIFTY's part of the shares and gold, without a put."""
    of_kind = results.delta.groupby(results.kind).sum()
    per_lot = -of_kind["future"] / results.lots["future"]
    lots = round((of_kind.get("share", 0) + of_kind.get("gold", 0)) / per_lot)
    return Plan("Cancel NIFTY", lots / results.lots["future"], 0)


def covered(results: Results, plan: Plan) -> float:
    """Return how much of a further fall the hedges win back once NIFTY is below the put's strike (1 = all of it).

    Down there one put gains as much as one sold future: a rupee for every rupee that NIFTY falls.
    """
    hedges = (results.exposure.abs() * sizes(plan, results.kind))[results.kind.isin(["future", "put"])].sum()
    return hedges / (results.delta[results.kind.isin(["share", "gold"])].sum() * 100)


def compare(results: Results, plans: list[Plan]) -> pd.DataFrame:
    """Return one row per plan, in rupees. Losses are positive numbers, as in VaR; the last two columns are profits."""
    rows = {}
    for plan in plans:
        size = sizes(plan, results.kind)
        pnl, tests = results.days @ size, results.tests @ size
        fall = results.tests.loc["NIFTY falls 5%"] * size
        hedges = size[results.kind.isin(["future", "put"])]
        rows[plan.name] = historical_row(rescale_to_today(pnl, ewma_sizes(pnl))) | {
            "worst crash": -tests[results.crashes].min(),
            "NIFTY -10%": -tests["NIFTY falls 10%"],
            "NIFTY -20%": -tests["NIFTY falls 20%"],
            # Shares, gold and the future gain what they lose in a fall. The put can't lose more than its price.
            "NIFTY +5%": -fall[results.kind != "put"].sum() - plan.put * results.put_price,
            "hedges a year": (results.days[hedges.index] @ hedges).mean() * DAYS_A_YEAR,
        }
    return pd.DataFrame.from_dict(rows, orient="index")


# ---------- the database ----------

def read_results(cursor) -> Results:
    """Read the saved results. Refuses to mix results of different days or different portfolios."""
    def read(query: str) -> pd.DataFrame:
        cursor.execute(query)
        return pd.DataFrame(cursor.fetchall(), columns=[column[0] for column in cursor.description])

    held = read("""
        SELECT p.holding, p.kind, p.as_of, p.value::float AS value, p.exposure::float AS exposure, abs(p.quantity / f.lot_size)::int AS lots
        FROM portfolio_position p
        LEFT JOIN fact_fno_daily f ON f.instrument_id = p.instrument_id AND f.trade_date = p.as_of AND p.kind IN ('future', 'put')
        WHERE p.kind <> 'cash'""").set_index("holding")
    if not {"future", "put"} <= set(held.kind):
        raise SystemExit("This needs a portfolio with a NIFTY future and a put. " + RUN_AGAIN)
    as_of = held.as_of.iloc[0]
    cursor.execute("""
        SELECT 'daily_var', max(as_of) FROM daily_var UNION ALL SELECT 'stress_result', max(as_of) FROM stress_result
        UNION ALL SELECT 'greek_exposure', max(as_of) FROM greek_exposure UNION ALL SELECT 'pnl_attribution', max(trade_date) FROM pnl_attribution""")
    if old := [f"{table} ({day or 'empty'})" for table, day in cursor.fetchall() if day != as_of]:
        raise SystemExit(f"The portfolio is of {as_of}, but these tables are not: {', '.join(old)}. {RUN_AGAIN}")

    # The day can be right and the portfolio wrong. All three stress tables are saved together, so one of them is enough to check.
    days = daily_table(read_history(cursor), "holding")
    saved = read("SELECT trade_date, holding, sum(pnl)::float AS pnl FROM pnl_attribution GROUP BY trade_date, holding")
    gap = (days - saved.pivot(index="trade_date", columns="holding", values="pnl")).abs()       # empty where only one of the two has a result
    if other := list(gap.columns[~(gap <= 1).all()]):
        raise SystemExit(f"The stress results were saved for another portfolio: {', '.join(other)} differ from what is held now. {RUN_AGAIN}")

    tests = read("SELECT test, test_no, crash_day, holding, pnl::float AS pnl FROM stress_result ORDER BY test_no")
    lots, value = held.set_index("kind").lots, held.set_index("kind").value
    return Results(as_of, held.kind,
                   days[held.index],
                   tests.pivot(index="test", columns="holding", values="pnl")[held.index],
                   list(tests.test[tests.crash_day.notna()].unique()),
                   read("SELECT holding, delta::float AS delta FROM greek_exposure").set_index("holding").delta[held.index],
                   held.exposure,
                   {"future": int(lots["future"]), "put": int(lots["put"])}, float(value["put"]))


def check_main_var(table: pd.DataFrame, cursor) -> None:
    """Stop if today's hedges don't give the main VaR that is saved: it was then saved for another portfolio."""
    cursor.execute("SELECT var_95::float FROM daily_var WHERE is_main ORDER BY as_of DESC LIMIT 1")
    saved = cursor.fetchone()[0]
    if abs(table.loc["Now", "95% VaR"] - saved) > 1:
        raise SystemExit(f"Today's hedges give a 95% VaR of Rs {table.loc['Now', '95% VaR']:,.0f}, but Rs {saved:,.0f} is saved. "
                         f"That VaR was saved for another portfolio. {RUN_AGAIN}")


# ---------- the report ----------

def show(results: Results, plans: list[Plan], table: pd.DataFrame) -> None:
    lakh = table / LAKH
    print(f"The same shares and gold with other hedges, at the prices of {results.as_of}. In lakh rupees\n")
    print(f"{'':17} {'lots':>9}   {'what can it lose?':<58} {'what does it gain?':<20}")
    print(f"{'':17} {'fut  put':>9}  " + " ".join(f"{column:>{max(9, len(column))}}" for column in lakh.columns))
    for plan in plans:
        lots = f"{plan.future * results.lots['future']:3.0f} {plan.put * results.lots['put']:4.0f}"
        print(f"{plan.name:17} {lots:>9}  " + " ".join(f"{amount:{max(9, len(column))}.2f}" for column, amount in lakh.loc[plan.name].items()))

    print("\nA minus under \"what can it lose?\" is a gain. worst crash: the worst of the real crash days."
          "\nNIFTY +5%: what is left of the gain if the put ends up worthless."
          "\nhedges a year: what the hedges alone earned in an average year of the replay (below 0 = they cost money).")
    for kind in ("future", "put"):
        pnl = results.days[results.kind.index[results.kind == kind]].sum(axis=1) / LAKH
        unsure = pnl.std() * DAYS_A_YEAR / len(pnl) ** 0.5
        print(f"  The {kind}: {pnl.mean() * DAYS_A_YEAR:.2f}, give or take {2 * unsure:.0f}. Five years are too few to know this well.")
    print(f"\nThe puts held now cost {results.put_price / LAKH:.2f} lakh. That is the most they can lose.")


def main() -> None:
    connection = get_engine().raw_connection()
    try:
        with connection.cursor() as cursor:
            results = read_results(cursor)
            plans = PLANS + [cancel_nifty(results)]
            table = compare(results, plans)
            check_main_var(table, cursor)
    finally:
        connection.close()
    show(results, plans, table)


if __name__ == "__main__":
    main()
