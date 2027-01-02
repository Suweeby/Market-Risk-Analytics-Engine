"""What does the portfolio gain or lose when one thing changes a little? The Greeks, in rupees.

  delta   NIFTY rises by 1%
  gamma   how much the delta itself grows when NIFTY rises by 1%
  vega    NIFTY becomes a tenth more volatile
  theta   one day passes and nothing else happens

Shares and gold only have a delta. It rests on their beta: how much they moved, on average, when NIFTY moved 1%.
The sold future moves exactly with NIFTY. The put has all four.

No option formula is used. The put's new price is read from NSE's own price list of that day, the puts with the
same expiry date and other strikes:
  NIFTY moves       What counts is how far the strike is from NIFTY, in percent. If NIFTY falls 1%, our strike is 1% nearer,
                    and the list says what such a put costs.
  more volatility   Every possible move of NIFTY gets a tenth bigger. A fall of 1,444 points is then as likely as one of
                    1,313 is today. So our put costs what the put 1,313 points away costs, times 1.1 (it also pays a tenth more).
  a day passes      The same the other way round: with less time left, the possible moves get smaller. They grow with the
                    square root of the time (four times the days, twice the move).
Only strikes that traded enough are read (TRUSTED_PRICE below). Of the others, NSE's prices can contradict each other.
On some days no strike below ours traded enough. Then the line through the two lowest strikes is drawn a little further down.

Checked on 680 past days with heavily traded puts: NIFTY's move, the time and the change in volatility, put through
put_price, explain 99% of what the put really did.

Know the limits: this is for small moves, and one thing at a time. When NIFTY really falls, volatility usually rises too,
so the put then gains more than its delta says.

Run from the project root (about 10 seconds, changes nothing):
    python -m src.stress.greeks
"""
from datetime import date
from typing import NamedTuple

import numpy as np
import pandas as pd

from src.db import get_engine

SMALL_MOVE = 0.01           # NIFTY moves by 1%
MORE_VOLATILE = 1.1         # every possible move of NIFTY gets a tenth bigger
HEDGES = ["future", "put"]

# NSE also estimates prices of options that hardly traded, and those can be wrong: on 24 December 2026 the 26,600 put (47 lots) was listed
# 155 points above the 26,500 one, when 100 is the most that is possible. So: at least 100 lots, and NSE's price is the price of the last trade.
# d is dim_instrument, f is fact_fno_daily. sql/19_stress_checks.sql has the same rule.
TRUSTED_PRICE = "mod(d.strike_price, 100) = 0 AND f.volume >= 100 AND f.settle_price = f.close_price AND f.settle_price > 0"

# How far below the lowest strike the line may be drawn, as a share of NIFTY. A rise of 1% needs at most half of it.
# Tried on 1,198 past days, with all strikes below ours hidden: what a rise of 1% costs the put is then typically 3% too much.
LOWER = 0.02


class Put(NamedTuple):
    units: int
    strike: float
    expiry_date: date
    days_left: int
    future: float               # price of the NIFTY future that ends on the same day
    listed: pd.Series           # what the puts with this expiry date cost: price per strike, lowest strike first


# ---------- how each position reacts ----------

def add_lower_strike(listed: pd.Series, future: float) -> pd.Series:
    """Return the price list with one more strike below the lowest one, on the line through the two lowest (see put_price)."""
    if len(listed) < 2:
        return listed
    (lowest, second), (price, second_price) = listed.index[:2], listed.iloc[:2]
    further = LOWER * future
    lower_price = price * (price / second_price) ** (further / (second - lowest))
    return pd.concat([pd.Series([lower_price], index=[lowest - further]), listed])


def put_price(put: Put, nifty_move: float = 0, stretch: float = 1) -> float:
    """Return the put's price after NIFTY moved, and after all its possible moves got `stretch` times as big."""
    future = put.future * (1 + nifty_move)
    distance = put.strike / future - 1
    same_strike = put.future * (1 + distance / stretch)         # as hard to reach today as our strike is after the change
    if not put.listed.index[0] <= same_strike <= put.listed.index[-1]:
        raise ValueError(f"NSE's list has no put near strike {same_strike:,.0f}, so this change is too big to read off")
    # Between two strikes the price grows by about the same percentage per point, so the line is drawn through the logarithms.
    price = np.exp(np.interp(same_strike, put.listed.index, np.log(put.listed)))
    return float(price * stretch * future / put.future)


def betas(moves: pd.DataFrame, nifty: pd.Series) -> pd.Series:
    """Return how much each holding (one column of daily moves each) moved, on average, when NIFTY moved 1%."""
    return moves.apply(lambda move: move.cov(nifty) / nifty[move.dropna().index].var())


def reactions(positions: pd.DataFrame, beta: pd.Series, put: Put) -> pd.DataFrame:
    """Return the rupees each position gains (one row each) when one thing changes and the rest stays the same."""
    changes = {"falls": (-SMALL_MOVE, 1), "rises": (SMALL_MOVE, 1), "volatile": (0, MORE_VOLATILE),
               "one_day": (0, ((put.days_left - 1) / put.days_left) ** 0.5)}
    rows = {}
    for p in positions.itertuples():
        if p.kind == "put":
            rows[p.holding] = [put.units * (put_price(put, *change) - put_price(put)) for change in changes.values()]
        else:
            rows[p.holding] = [p.exposure * (1 if p.kind == "future" else beta[p.holding]) * move for move, _ in changes.values()]
    return pd.DataFrame.from_dict(rows, orient="index", columns=list(changes))


def greeks(reaction: pd.DataFrame) -> pd.DataFrame:
    """Turn the reactions into delta, gamma, vega and theta. Each column adds up to the portfolio's."""
    return pd.DataFrame({"delta": (reaction.rises - reaction.falls) / 2,        # the average of both directions
                         "gamma": reaction.rises + reaction.falls,              # not 0 if a rise and a fall don't mirror each other
                         "vega": reaction.volatile, "theta": reaction.one_day})


# ---------- the database ----------

def read_positions(cursor) -> pd.DataFrame:
    """Return holding, kind and exposure, without cash."""
    cursor.execute("SELECT holding, kind, exposure FROM portfolio_position WHERE kind <> 'cash' ORDER BY exposure DESC, holding")
    positions = pd.DataFrame(cursor.fetchall(), columns=["holding", "kind", "exposure"]).astype({"exposure": float})
    if positions.empty:
        raise SystemExit("There is no portfolio to test. Run  python -m src.risk.portfolio --load  first.")
    return positions


def read_put(cursor) -> Put:
    """Return the put we hold, with NSE's price list for its expiry date on the day the portfolio was priced."""
    cursor.execute("""
        SELECT p.quantity, d.strike_price, d.expiry_date, d.expiry_date - p.as_of, f.settle_price
        FROM portfolio_position p
        JOIN dim_instrument d USING (instrument_id)
        JOIN dim_instrument i ON i.symbol = 'NIFTY' AND i.instrument_type = 'FUTIDX' AND i.expiry_date = d.expiry_date
        JOIN fact_fno_daily f ON f.instrument_id = i.instrument_id AND f.trade_date = p.as_of
        WHERE p.kind = 'put'""")
    units, strike, expiry_date, days_left, future = cursor.fetchone()
    # Our own strike always counts: its price is what the portfolio paid.
    cursor.execute(f"""
        SELECT d.strike_price, f.settle_price
        FROM dim_instrument d
        JOIN fact_fno_daily f USING (instrument_id)
        WHERE d.symbol = 'NIFTY' AND d.instrument_type = 'OPTIDX' AND d.option_type = 'PE' AND d.expiry_date = %s
          AND f.trade_date = (SELECT as_of FROM portfolio_position WHERE kind = 'put')
          AND (d.strike_price = %s OR {TRUSTED_PRICE})
        ORDER BY d.strike_price""", (expiry_date, strike))
    listed = pd.Series({float(k): float(price) for k, price in cursor.fetchall()})
    return Put(units, float(strike), expiry_date, days_left, float(future), add_lower_strike(listed, float(future)))


def read_moves(cursor) -> tuple[pd.DataFrame, pd.Series]:
    """Return the daily moves of the shares and gold (one column each), and of the NIFTY future, on the same days."""
    # ARRAY(...) hands Postgres the list of symbols first, which is far faster than a join (see 13_portfolio_pnl.sql).
    cursor.execute("""
        SELECT current_symbol, trade_date, simple_return
        FROM v_daily_return
        WHERE current_symbol = ANY (ARRAY(SELECT holding FROM portfolio_position WHERE kind IN ('share', 'gold')))
          AND trade_date <= (SELECT max(as_of) FROM portfolio_position)""")
    moves = pd.DataFrame(cursor.fetchall(), columns=["holding", "trade_date", "move"]).astype({"move": float})
    cursor.execute("SELECT trade_date, daily_return FROM v_nifty_future WHERE daily_return IS NOT NULL")
    nifty = pd.Series({day: float(move) for day, move in cursor.fetchall()})
    moves = moves.pivot(index="trade_date", columns="holding", values="move")
    both = moves.index.intersection(nifty.index)
    return moves.loc[both], nifty[both]


# ---------- the report ----------

def show(positions: pd.DataFrame, moves: pd.DataFrame, nifty: pd.Series, put: Put) -> None:
    beta = betas(moves, nifty)
    reaction = reactions(positions, beta, put)
    kind = positions.set_index("holding").kind
    by_kind = reaction.groupby(kind).sum().reindex(["share", "gold", "future", "put"], fill_value=0)

    print("If one thing changes and the rest stays the same: today's portfolio, in rupees\n")
    print(f"{'':27} {'shares':>10} {'gold':>9} {'future':>10} {'put':>9} {'TOTAL':>10} {'no hedges':>11}")
    for label, column in [("NIFTY falls 1%", "falls"), ("NIFTY rises 1%", "rises"), ("Volatility up by a tenth", "volatile"), ("One day passes", "one_day")]:
        row = by_kind[column]
        print(f"{label:27} {row.share:10,.0f} {row.gold:9,.0f} {row.future:10,.0f} {row.put:9,.0f} {row.sum():10,.0f} "
              f"{row.drop(HEDGES).sum():11,.0f}")

    table = greeks(reaction)
    total, unhedged = table.sum(), table[~kind[table.index].isin(HEDGES)].sum()
    print("\nThe same as Greeks, for the whole portfolio:\n")
    print(f"  delta {total.delta:10,.0f}   gained when NIFTY rises 1%, lost when it falls 1%. The hedges take away {1 - total.delta / unhedged.delta:.0%} of it")
    print(f"  gamma {total.gamma:10,.0f}   the delta shrinks by this with every 1% that NIFTY falls: the put starts to help more")
    print(f"  vega  {total.vega:10,.0f}   gained when volatility rises by a tenth")
    print(f"  theta {total.theta:10,.0f}   lost every calendar day: the price of the insurance")

    # At the strike where NIFTY stands now, a put costs half of the average distance NIFTY is expected to move.
    expected = 2 * put_price(put._replace(strike=put.future)) / put.future
    print(f"\nToday's option prices expect NIFTY to be about {expected:.1%} higher or lower on {put.expiry_date}. "
          f"A tenth more volatile makes that {expected * MORE_VOLATILE:.1%}.")

    print(f"\nHow much each one moves when NIFTY moves 1%, on average over {len(moves):,} days:\n")
    print(f"{'':12} {'beta':>6} {'delta, rupees':>14}")
    for holding, delta in table.delta[beta.index].sort_values(ascending=False).items():
        print(f"{holding:12} {beta[holding]:6.2f} {delta:14,.0f}")
    pnl = moves @ positions.set_index("holding").exposure[moves.columns]
    print(f"\nNIFTY explains {pnl.corr(nifty) ** 2:.0%} of the daily ups and downs of the shares and gold together. "
          "The rest is their own, and a NIFTY hedge can't remove it.")


def main() -> None:
    connection = get_engine().raw_connection()
    try:
        with connection.cursor() as cursor:
            positions, put, (moves, nifty) = read_positions(cursor), read_put(cursor), read_moves(cursor)
    finally:
        connection.close()
    show(positions, moves, nifty, put)


if __name__ == "__main__":
    main()
