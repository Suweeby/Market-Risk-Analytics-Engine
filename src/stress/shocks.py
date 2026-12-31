"""What if something big happened tomorrow? Made-up shocks, put through today's portfolio.

crashes.py asks what really happened once. This asks what could happen: NIFTY falls 5, 10, 15 or 20%, volatility
rises by 40%, both at once, all banks fall 15%, gold falls 10%. (When NIFTY has fallen 20%, NSE stops trading for the day.)

How each position reacts:
  NIFTY falls       Every share, and gold, falls by its beta times as much (greeks.py). The sold future gains exactly that much.
  volatility up     Only the put feels it. Its possible moves get 40% bigger, as in greeks.py.
  one sector falls  Our shares of that sector fall, and the other shares stand still. But the sector is part of NIFTY, so NIFTY
                    falls a little too, and the hedges gain. How much is measured on the past days, not assumed.
  the put           It is priced again from NSE's own price list, not with its delta: the delta is only right for small moves.
                    After a 20% fall the list has no strike high enough. The put then counts as strike minus NIFTY,
                    which is within 1.5% of NSE's price at the highest strikes it does list.

Checked on the 8 real days of crash_days.csv: shares and gold lost 470 lakh in total, and the beta rule says 508. On the five
where NIFTY fell 6% or more and puts much like ours traded, they behaved as if volatility had risen by 30 to 75%, so 40% is not extreme.

Know the limits: a real crash is never this tidy. A share can fall far more than its beta says, and everything happens in one day.

Run from the project root (about 10 seconds, changes nothing):
    python -m src.stress.shocks
"""
from typing import NamedTuple

import numpy as np
import pandas as pd

from src.db import get_engine
from src.risk.history import LAKH
from src.stress import crashes, greeks
from src.stress.greeks import HEDGES, Put


class Shock(NamedTuple):
    name: str
    nifty: float = 0            # NIFTY moves by this much, and every share and gold with it
    stretch: float = 1          # every possible move of NIFTY gets this many times as big
    sector: str | None = None   # or: only this sector moves, by sector_move
    sector_move: float = 0


SHOCKS = [
    Shock("NIFTY falls 5%", nifty=-0.05),
    Shock("NIFTY falls 10%", nifty=-0.10),
    Shock("NIFTY falls 15%", nifty=-0.15),
    Shock("NIFTY falls 20%", nifty=-0.20),
    Shock("Volatility up 40%", stretch=1.4),
    Shock("NIFTY falls 10%, volatility up 40%", nifty=-0.10, stretch=1.4),
    Shock("Banks fall 15%", sector="Banks", sector_move=-0.15),
    Shock("Gold falls 10%", sector="Gold", sector_move=-0.10),
]


def nifty_share(sector: str, positions: pd.DataFrame, moves: pd.DataFrame, nifty: pd.Series) -> float:
    """Return how far NIFTY moves when this sector moves 1% and our other shares stand still.

    That is about the sector's weight in NIFTY. It comes from the line that best explains NIFTY's daily moves from two
    baskets: our shares of the sector, and our other shares.
    """
    shares = positions[positions.kind == "share"].set_index("holding")
    inside = shares.sector == sector
    if not inside.any():
        return 0.0              # gold is not in NIFTY
    moves = moves[shares.index].dropna()
    baskets = [moves[held.index] @ held.exposure / held.exposure.sum() for held in (shares[inside], shares[~inside])]
    line = np.linalg.lstsq(np.column_stack([np.ones(len(moves)), *baskets]), nifty[moves.index], rcond=None)[0]
    return float(line[1])


def shocked_put(put: Put, nifty_move: float, stretch: float) -> tuple[float, bool]:
    """Return the put's price after the shock, and whether NSE's list reaches that far."""
    try:
        return greeks.put_price(put, nifty_move, stretch), True
    except ValueError:
        payout = put.strike - put.future * (1 + nifty_move)
        if payout <= 0:
            raise               # NIFTY is above the strike, so strike minus NIFTY says nothing about the price
        return payout, False


def run(shocks: list[Shock], positions: pd.DataFrame, moves: pd.DataFrame, nifty: pd.Series, put: Put) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Put the positions through every shock.

    Returns one row per shock and position (pnl, in rupees), and one row per shock about NIFTY and the put.
    """
    beta = greeks.betas(moves, nifty)
    rows, used = [], []
    for shock in shocks:
        nifty_move, share = shock.nifty, 0.0
        if shock.sector:
            if shock.sector not in set(positions.sector):
                raise ValueError(f"{shock.name}: the portfolio has no sector called {shock.sector}")
            share = nifty_share(shock.sector, positions, moves, nifty)
            nifty_move = shock.sector_move * share
        price, on_list = shocked_put(put, nifty_move, shock.stretch)
        for p in positions.itertuples():
            if p.kind == "put":
                pnl = put.units * (price - greeks.put_price(put))
            elif p.kind == "future":
                pnl = p.exposure * nifty_move
            elif shock.sector:
                pnl = p.exposure * (shock.sector_move if p.sector == shock.sector else 0)
            else:
                pnl = p.exposure * beta[p.holding] * nifty_move
            rows.append((shock.name, p.holding, p.kind, p.sector, pnl + 0.0))       # + 0.0 turns -0.0 into 0.0
        used.append((shock.name, nifty_move + 0.0, share, price, on_list))
    return (pd.DataFrame(rows, columns=["shock", "holding", "kind", "sector", "pnl"]),
            pd.DataFrame(used, columns=["shock", "nifty_move", "nifty_share", "put_price", "on_list"]).set_index("shock"))


# ---------- the report ----------

def show(pnl: pd.DataFrame, used: pd.DataFrame, put: Put, one_percent: float, var_95: float | None) -> None:
    """Print the results. one_percent is what the portfolio gains when NIFTY falls 1% (a loss, so below 0)."""
    kinds = pnl.pivot_table(index="shock", columns="kind", values="pnl", aggfunc="sum", sort=False) / LAKH
    kinds = kinds.reindex(columns=["share", "gold", "future", "put"], fill_value=0)
    total = kinds.sum(axis=1)
    print("What if this happened tomorrow? Today's portfolio, in lakh rupees\n")
    print(f"{'':35} {'NIFTY':>6} {'shares':>8} {'gold':>7} {'future':>7} {'put':>7} {'TOTAL':>8} {'no hedges':>10} {'x VaR':>6}")
    for name, row in kinds.iterrows():
        times = f"{-total[name] * LAKH / var_95:6.1f}" if var_95 and total[name] < 0 else " " * 6
        print(f"{name:35} {used.nifty_move[name]:6.1%} {row.share:8.2f} {row.gold:7.2f} {row.future:7.2f} {row.put:7.2f} "
              f"{total[name]:8.2f} {row.drop(HEDGES).sum():10.2f} {times}{'' if used.on_list[name] else ' *'}")

    if var_95:
        print(f"\nx VaR: how many times the main 95% VaR ({var_95 / LAKH:.2f}) that is.")
    if not used.on_list.all():
        print(f"* NSE's list ends at strike {put.listed.index[-1]:,.0f}, too low for this fall, so the put counts as strike minus NIFTY.")

    worst = total.idxmin()
    print(f"\nThe worst is \"{worst}\": {total[worst]:.2f} lakh, {-total[worst] * LAKH / 1e8:.1%} of the Rs 10 crore.")
    if "NIFTY falls 10%" in total:
        print(f"A 1% fall costs {-one_percent / LAKH:.2f} lakh. Ten times that is {-10 * one_percent / LAKH:.2f}, but a 10% fall costs "
              f"{-total['NIFTY falls 10%']:.2f}: the further NIFTY falls, the more the put helps.")
    for name, share in used.nifty_share[used.nifty_share != 0].items():
        print(f"{name}: with every 1% of that, NIFTY itself falls {share:.2f}% (measured on the past days), so the hedges help here too.")


def main() -> None:
    connection = get_engine().raw_connection()
    try:
        with connection.cursor() as cursor:
            positions = crashes.read_portfolio(cursor)[0]
            put, (moves, nifty) = greeks.read_put(cursor), greeks.read_moves(cursor)
            var_95 = crashes.read_main_var(cursor)
    finally:
        connection.close()
    pnl, used = run(SHOCKS, positions, moves, nifty, put)
    one_percent = greeks.reactions(positions, greeks.betas(moves, nifty), put).falls.sum()
    show(pnl, used, put, one_percent, var_95)


if __name__ == "__main__":
    main()
