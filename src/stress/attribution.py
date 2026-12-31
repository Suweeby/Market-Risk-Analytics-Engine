"""Why did the portfolio gain or lose on a given day? Every rupee of the day's result gets a cause.

  NIFTY moved          Each share, and gold, gets its beta times NIFTY's move. The sold future gets all of it, the other way round.
  their own moves      What a share did beyond that: its own news.
  time passed          The put has fewer days left, so it is worth a little less.
  volatility changed   The put is dearer when the market is nervous.
  not explained        What is left of the put's result.

It splits the replay of sql/13_portfolio_pnl.sql: today's positions, with the moves of a past day. The parts add up to
that day's profit exactly.

How the put is split: its new price is read from NSE's price list of the day before (put_price in greeks.py), first with
NIFTY's move, then also with the days that passed, then also with the new volatility. The list is always that of the
monthly puts, because they trade the most. A replayed weekly put is looked up there by its strike in percent of NIFTY and its days left.
Volatility is what a monthly put and call at NIFTY's own level cost together: the more nervous the market, the dearer the pair.

"Not explained" is mostly wrong prices. Some replayed puts hardly traded: on 9 March 2026 the 22,800 put closed at 17.40 after
only 3 lots, when the 23,000 put cost 208. The next day it was priced normally, which looks like a gain. For puts that
traded over 5,000 lots on both days, the split explains 99% of what the put did.

Run from the project root (about 30 seconds, changes nothing):
    python -m src.stress.attribution                       (the newest day)
    python -m src.stress.attribution --day 2024-06-04
"""
import argparse
from datetime import date
from typing import NamedTuple

import numpy as np
import pandas as pd

from src.db import get_engine
from src.risk.history import LAKH, read_history
from src.stress import crashes, greeks
from src.stress.greeks import Put
from src.stress.shocks import shocked_put

CAUSES = {"nifty": "NIFTY moved", "own": "Their own moves", "time": "Time passed", "volatility": "Volatility changed", "rest": "Not explained"}
SMALLEST_PRICE = 0.05       # NSE's prices go up in steps of 5 paise


class UsedPut(NamedTuple):
    """The put that the replay used on a day."""
    trade_date: date
    day_before: date
    expiry_date: date
    strike: float
    nifty: float            # price of the nearest NIFTY future the day before: what the put's move is measured against


class Market(NamedTuple):
    """NIFTY's prices at one close. The keys are expiry dates."""
    futures: pd.Series
    puts: dict[date, pd.Series]     # price per strike, monthly puts only
    pairs: dict[date, float]        # a put and a call at NIFTY's own level, together, as a share of NIFTY


# ---------- the split ----------

def split_shares(pnl: pd.DataFrame, nifty: pd.Series) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Split the profits (one row per day, one column per share) into NIFTY's part and the share's own part."""
    from_nifty = pd.DataFrame(np.outer(nifty[pnl.index], greeks.betas(pnl, nifty)), index=pnl.index, columns=pnl.columns)
    return from_nifty, pnl - from_nifty


def split_put(used: UsedPut, before: Market, now: Market, nifty_move: float, exposure: float) -> dict[str, float]:
    """Return the rupees that NIFTY, time and volatility should have brought. What the put really did is not looked at."""
    months = [expiry for expiry in before.pairs if expiry in now.pairs]
    if not months:
        return dict.fromkeys(["nifty", "time", "volatility"], 0.0)          # nothing to read it from, so all of it stays unexplained
    month = min(months, key=lambda expiry: (abs((expiry - used.expiry_date).days), used.expiry_date - expiry))     # halfway: the later one
    days_left, month_days = (used.expiry_date - used.day_before).days, (month - used.day_before).days
    passed = (used.trade_date - used.day_before).days

    # Possible moves grow with the square root of the time (greeks.py). A put with half the days left has moves 0.7 times as big.
    size = (days_left / month_days) ** 0.5
    size_later = ((days_left - passed) / month_days) ** 0.5
    nervous = now.pairs[month] / before.pairs[month] / ((month_days - passed) / month_days) ** 0.5     # a pair gets cheaper with time too

    future = crashes.price_at(before.futures, used.expiry_date)
    same_put = Put(1, used.strike / future * before.futures[month], month, month_days, before.futures[month], before.puts[month])
    rupees = exposure / used.nifty * future / before.futures[month]         # per point of same_put's price
    steps = [(0, size), (nifty_move, size), (nifty_move, size_later), (nifty_move, size_later * nervous)]
    worth = [shocked_put(same_put, move, stretch)[0] * rupees for move, stretch in steps]
    return dict(zip(["nifty", "time", "volatility"], np.diff(worth)))


def attribute(history: pd.DataFrame, nifty: pd.Series, used_puts: list[UsedPut], markets: dict[date, Market], put_exposure: float) -> pd.DataFrame:
    """Return one row per day, holding and cause (pnl, in rupees). They add up to the profits in history."""
    kind = history.drop_duplicates("holding").set_index("holding").kind
    pnl = history.pivot(index="trade_date", columns="holding", values="pnl")
    shares = pnl[kind.index[kind.isin(["share", "gold"])]]
    parts = dict(zip(["nifty", "own"], split_shares(shares, nifty)))
    tables = [part.melt(ignore_index=False, value_name="pnl").assign(cause=cause) for cause, part in parts.items()]
    for holding in kind.index[kind == "future"]:
        tables.append(pd.DataFrame({"holding": holding, "pnl": pnl[holding], "cause": "nifty"}))
    for holding in kind.index[kind == "put"]:
        split = pd.DataFrame({used.trade_date: split_put(used, markets[used.day_before], markets[used.trade_date], nifty[used.trade_date], put_exposure)
                              for used in used_puts}).T.reindex(pnl.index)
        split["rest"] = pnl[holding] - split.sum(axis=1)
        tables.append(split.melt(ignore_index=False, var_name="cause", value_name="pnl").assign(holding=holding))
    table = pd.concat(tables).rename_axis("trade_date").reset_index()
    return table.assign(kind=table.holding.map(kind))[["trade_date", "holding", "kind", "cause", "pnl"]]


# ---------- the database ----------

def read_nifty(cursor) -> pd.Series:
    cursor.execute("SELECT trade_date, daily_return FROM v_nifty_future WHERE daily_return IS NOT NULL")
    return pd.Series({day: float(move) for day, move in cursor.fetchall()})


def read_used_puts(cursor) -> list[UsedPut]:
    """Return the put behind every day of the replay: the one from v_similar_put, or else the one from v_nifty_put."""
    cursor.execute("""
        WITH usual AS (
            SELECT trade_date, held_strike,
                   lag(trade_date)   OVER by_day AS day_before,
                   lag(expiry_date)  OVER by_day AS expiry_date,
                   lag(future_price) OVER by_day AS nifty
            FROM v_nifty_put
            WINDOW by_day AS (ORDER BY trade_date)
        )
        SELECT u.trade_date, u.day_before, coalesce(s.expiry_date, u.expiry_date),
               coalesce(s.strike_price, u.held_strike)::float, u.nifty::float
        FROM usual u
        JOIN v_similar_put s USING (trade_date)
        WHERE u.day_before IS NOT NULL AND u.trade_date <= (SELECT max(as_of) FROM portfolio_position)
        ORDER BY u.trade_date""")
    return [UsedPut(*row) for row in cursor.fetchall()]


def read_markets(cursor) -> dict[date, Market]:
    """Return NIFTY's futures, and the monthly puts and pairs, for every day. Only options that traded, at multiples of 100."""
    cursor.execute("""
        SELECT f.trade_date, d.expiry_date, f.settle_price::float
        FROM dim_instrument d
        JOIN fact_fno_daily f USING (instrument_id)
        WHERE d.symbol = 'NIFTY' AND d.instrument_type = 'FUTIDX' AND f.settle_price > 0 AND d.expiry_date > f.trade_date""")
    futures = pd.DataFrame(cursor.fetchall(), columns=["trade_date", "expiry_date", "future"])
    # Monthly options are the ones that expire together with a future (11_nifty_put.sql). 75 days reach next month's.
    cursor.execute("""
        SELECT f.trade_date, d.expiry_date, d.option_type, d.strike_price::float, f.settle_price::float
        FROM dim_instrument d
        JOIN fact_fno_daily f USING (instrument_id)
        WHERE d.symbol = 'NIFTY' AND d.instrument_type = 'OPTIDX' AND d.strike_price % 100 = 0
          AND d.expiry_date IN (SELECT expiry_date FROM dim_instrument WHERE symbol = 'NIFTY' AND instrument_type = 'FUTIDX')
          AND d.expiry_date > f.trade_date AND d.expiry_date <= f.trade_date + 75
          AND f.volume > 0 AND f.settle_price > 0
        ORDER BY d.strike_price""")
    return build_markets(futures, pd.DataFrame(cursor.fetchall(), columns=["trade_date", "expiry_date", "side", "strike", "price"]))


def build_markets(futures: pd.DataFrame, options: pd.DataFrame) -> dict[date, Market]:
    """Sort the prices by day and expiry date. options: lowest strike first."""
    markets = {day: Market(pd.Series([*rows.future], index=[*rows.expiry_date]).sort_index(), {}, {}) for day, rows in futures.groupby("trade_date")}
    contract = ["trade_date", "expiry_date"]
    options = options.merge(futures, on=contract)                   # leaves out a day on which the future of that month had no price
    puts, calls = options[options.side == "PE"], options[options.side == "CE"]
    for (day, expiry), rows in puts[puts.strike > puts.future / 2].groupby(contract):
        # A put at half of NIFTY's level is as good as worthless. With it the list can't be too short when NIFTY rises.
        half = rows.future.iloc[0] / 2
        markets[day].puts[expiry] = pd.Series([SMALLEST_PRICE, *rows.price], index=[half, *rows.strike])
    pairs = puts.merge(calls[[*contract, "strike", "price"]], on=[*contract, "strike"], suffixes=("", "_call"))
    pairs["off"] = (pairs.strike - pairs.future).abs()
    for pair in pairs.sort_values(["off", "strike"]).drop_duplicates(contract).itertuples():       # the strike nearest to NIFTY
        markets[pair.trade_date].pairs[pair.expiry_date] = (pair.price + pair.price_call) / pair.future
    return markets


# ---------- the report ----------

def show(parts: pd.DataFrame, nifty: pd.Series, day: date) -> None:
    ours = parts[parts.trade_date == day]
    if ours.empty:
        raise SystemExit(f"There is no result for {day}. Was it a trading day between {parts.trade_date.min()} and {parts.trade_date.max()}?")
    print(f"Why did today's portfolio gain or lose on {day}? In lakh rupees. NIFTY moved {nifty[day]:+.2%}\n")
    table = ours.pivot_table(index="cause", columns="kind", values="pnl", aggfunc="sum") / LAKH
    table = table.reindex(index=list(CAUSES), columns=["share", "gold", "future", "put"])
    print(f"{'':20} {'shares':>8} {'gold':>8} {'future':>8} {'put':>8} {'TOTAL':>8}")
    for cause, row in table.iterrows():
        print(f"{CAUSES[cause]:20} " + " ".join(f"{'' if np.isnan(amount) else f'{amount:.2f}':>8}" for amount in row) + f" {row.sum():8.2f}")
    print(f"{'TOTAL':20} " + " ".join(f"{amount:8.2f}" for amount in table.sum()) + f" {table.sum().sum():8.2f}")
    if abs(table.loc["rest"].sum()) > 1:
        print("\nOver 1 lakh is not explained. The put that was replayed probably had a wrong price that day or the day before.")
    own = ours[ours.cause == "own"].set_index("holding").pnl / LAKH
    print("\nThe biggest own moves: " + ", ".join(f"{name} {own[name]:+.2f}" for name in own.abs().nlargest(4).index) + ".")

    causes = parts.pivot_table(index="trade_date", columns="cause", values="pnl", aggfunc="sum")[list(CAUSES)] / LAKH
    total = causes.sum(axis=1)
    print(f"\nWhat moves the portfolio, over all {len(total):,} days:\n")
    print(f"{'':20} {'usual size':>10} {'share of the ups and downs':>27}")
    for cause, amounts in causes.items():
        print(f"{CAUSES[cause]:20} {amounts.std():10.2f} {amounts.cov(total) / total.var():27.0%}")
    print(f"{'TOTAL':20} {total.std():10.2f} {1:27.0%}")
    print("Below 0% means that it softens the ups and downs. The put gets dearer when NIFTY falls, for example.")

    print("\nThe five worst days:\n")
    print(f"{'day':11} {'NIFTY':>7} {'TOTAL':>8} {'NIFTY moved':>12} {'own moves':>10} {'time':>6} {'volatility':>11} {'not explained':>14}")
    for worst in total.nsmallest(5).index:
        row = causes.loc[worst]
        print(f"{worst!s:11} {nifty[worst]:7.1%} {total[worst]:8.2f} {row.nifty:12.2f} {row.own:10.2f} {row.time:6.2f} {row.volatility:11.2f} {row.rest:14.2f}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Split a day's profit or loss by cause.")
    parser.add_argument("--day", type=date.fromisoformat, help="YYYY-MM-DD (default: the newest day)")
    day = parser.parse_args().day
    connection = get_engine().raw_connection()
    try:
        with connection.cursor() as cursor:
            history = read_history(cursor)
            nifty, used_puts, markets = read_nifty(cursor), read_used_puts(cursor), read_markets(cursor)
            positions = crashes.read_portfolio(cursor)[0]
    finally:
        connection.close()
    parts = attribute(history, nifty, used_puts, markets, positions.set_index("kind").exposure["put"])
    show(parts, nifty, day or history.trade_date.max())


if __name__ == "__main__":
    main()
