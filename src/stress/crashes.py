"""What would an old crash day do to today's portfolio?

VaR describes ordinary bad days, and it only knows the five years in the database. The worst days of NIFTY are
older. So this takes NSE's own files from those days, works out how far each holding moved, and applies those
moves to the positions held today. It is the replay of sql/13_portfolio_pnl.sql with the same rules, on other days.

The days are in crash_days.csv, next to this file. To add one, add a line with the trading day before it.
Missing files are downloaded once into data/raw/stress/. They never go into the database, whose prices start in
December 2021 without gaps.

Know the limits: each crash is one day, and every company was a different one back then. The put is a real one from
that time, as much like ours as NSE listed. In a crash that has already begun, puts are far dearer than ours is now.

Run from the project root (changes nothing in the database):
    python -m src.stress.crashes
"""
import csv
import time
from datetime import date
from pathlib import Path
from typing import Callable, NamedTuple

import numpy as np
import pandas as pd
import requests

from src.db import get_engine
from src.ingest import download as dl
from src.ingest import parse
from src.risk.history import LAKH, daily_table

DAYS_FILE = Path(__file__).with_name("crash_days.csv")
OLD_SYMBOLS = {"INFY": "INFOSYSTCH"}        # a share's symbol before it was renamed (Infosys: until 2011)
MAX_DAYS_OFF, MAX_STRIKE_OFF = 8, 0.01      # what "a put like ours" means, as in v_similar_put
LOOKS_LIKE_A_SPLIT = -0.25                  # NSE's previous close is not adjusted, so a split would look like a crash


class CrashDay(NamedTuple):
    day_before: date
    day: date
    event: str


class HeldPut(NamedTuple):
    days_left: int
    strike_share: float         # strike / price of the NIFTY future with the same expiry


class OldPut(NamedTuple):
    expiry_date: date
    strike_price: float
    days_left: int
    strike_share: float
    before: float               # its price at the close before the crash, and at the close of the crash day
    now: float
    is_similar: bool


# ---------- the files ----------

def read_days(path: Path = DAYS_FILE) -> list[CrashDay]:
    with path.open(newline="", encoding="utf-8") as f:
        days = [CrashDay(date.fromisoformat(row["day_before"]), date.fromisoformat(row["day"]), row["event"]) for row in csv.DictReader(f)]
    for crash in days:
        if crash.day_before >= crash.day:
            raise ValueError(f"{crash.event}: the day before must be earlier than {crash.day}")
    return days


def find_file(day: date, segment: str, session: requests.Session, raw_dir: Path = dl.RAW_DIR) -> Path:
    """Return NSE's file for that day. Use the one the normal download saved, or fetch it once."""
    for folder in (raw_dir, raw_dir / "stress"):
        path = dl.local_path(day, segment, folder)
        if path.exists():
            return path
    content = dl.fetch(session, dl.build_url(day, segment))
    if content is None:
        raise SystemExit(f"NSE has no {segment} file for {day}. Was that a trading day? Check crash_days.csv.")
    dl.save(content, path)
    print(f"{day} {segment}  downloaded {len(content) / 1024:,.0f} KB", flush=True)
    time.sleep(dl.PAUSE_SECONDS)
    return path


def read_some(path: Path, legacy: dict, udiff: dict, wanted: list[str]) -> pd.DataFrame:
    """Read a few columns of a bhavcopy. parse_file is stricter, and refuses 2008's files: they have no ISIN yet."""
    names = legacy if parse.describe_file(path)[2] == "legacy" else udiff
    df = parse.read_columns(path, {theirs: ours for theirs, ours in names.items() if ours in wanted})
    text = df.select_dtypes(exclude="number").columns
    return df.assign(**{column: df[column].str.strip() for column in text})


def read_shares(path: Path) -> pd.DataFrame:
    """Return close_price and prev_close per symbol."""
    df = read_some(path, parse.LEGACY_CM, parse.UDIFF_CM, ["symbol", "series", "close_price", "prev_close"])
    return df[df.series == "EQ"].set_index("symbol")[["close_price", "prev_close"]].astype(float)


def read_nifty(path: Path) -> tuple[pd.Series, pd.DataFrame]:
    """Return the NIFTY futures (price per expiry) and the puts (settle_price and volume per expiry and strike)."""
    df = read_some(path, parse.LEGACY_FO, parse.UDIFF_FO,
                   ["symbol", "instrument_type", "expiry_date", "strike_price", "option_type", "settle_price", "volume"])
    legacy = parse.describe_file(path)[2] == "legacy"
    df = df[df.symbol == "NIFTY"].copy()
    df["instrument_type"] = df.instrument_type.map(parse.LEGACY_TYPES if legacy else parse.UDIFF_TYPES)
    df["expiry_date"] = pd.to_datetime(df.expiry_date, format=parse.LEGACY_DATE if legacy else parse.UDIFF_DATE).dt.date
    df = df[df.settle_price > 0]            # NSE writes 0 for "no price"
    futures = df[df.instrument_type == "FUTIDX"].set_index("expiry_date").settle_price.astype(float).sort_index()
    # In-between strikes sometimes have a wrong settlement price, so only multiples of 100 count (as in v_nifty_put).
    puts = df[(df.instrument_type == "OPTIDX") & (df.option_type == "PE") & (df.strike_price % 100 == 0)]
    return futures, puts.set_index(["expiry_date", "strike_price"])[["settle_price", "volume"]].astype(float)


# ---------- how far did everything move? ----------

def share_move(symbol: str, before: pd.DataFrame, now: pd.DataFrame, crash: CrashDay) -> float:
    """Return a share's move that day. Refuses anything that would quietly give a wrong one."""
    name = symbol if symbol in now.index else OLD_SYMBOLS.get(symbol, symbol)
    if name not in now.index or name not in before.index:
        raise ValueError(f"{symbol} did not trade on {crash.day} or the day before, so this portfolio can't be put through that crash")
    close, previous = now.loc[name]
    if abs(previous - before.close_price[name]) > 0.005:
        raise ValueError(f"{symbol}: NSE's previous close on {crash.day} is {previous}, but the close of {crash.day_before} was "
                         f"{before.close_price[name]}. Is {crash.day_before} really the trading day before?")
    move = close / previous - 1
    if move < LOOKS_LIKE_A_SPLIT:
        raise ValueError(f"{symbol} fell {-move:.0%} on {crash.day}. That looks like a split or bonus, not like a crash")
    return move


def price_at(futures: pd.Series, expiry: date) -> float:
    """Return the price of a NIFTY future that ends on this date: the line between the futures around it, or the nearest one."""
    return float(np.interp(expiry.toordinal(), [day.toordinal() for day in futures.index], futures.to_numpy()))


def future_move(crash: CrashDay, before: pd.Series, now: pd.Series) -> float:
    """Return the move of the nearest NIFTY future that doesn't end that day, as in v_nifty_future.

    The month identifies the contract, because NSE sometimes moves an expiry date by a day (June 2023: from the 29th to the 28th).
    """
    expiry = min(day for day in now.index if day > crash.day)
    same = [day for day in before.index if (day.year, day.month) == (expiry.year, expiry.month)]
    if len(same) != 1:
        raise ValueError(f"The NIFTY future of {expiry:%B %Y} has {len(same)} prices on {crash.day_before}, not 1")
    return now[expiry] / before[same[0]] - 1


def pick_put(crash: CrashDay, futures: pd.Series, before: pd.DataFrame, now: pd.DataFrame, held: HeldPut) -> OldPut:
    """Return the put of that time that is most like ours, with its two prices.

    Same rules as v_similar_put: it traded the day before, the nearest number of days left wins, then the nearest strike.
    If none is close enough, the least different one is used and marked.
    """
    puts = before[before.volume > 0].join(now.settle_price.rename("now"), how="inner").reset_index()
    puts = puts[puts.expiry_date > crash.day]
    if puts.empty:
        raise ValueError(f"No NIFTY put traded on {crash.day_before} and still had a price on {crash.day}")
    puts["days_left"] = [(expiry - crash.day_before).days for expiry in puts.expiry_date]
    puts["strike_share"] = puts.strike_price / [price_at(futures, expiry) for expiry in puts.expiry_date]
    days_off, strike_off = (puts.days_left - held.days_left).abs(), (puts.strike_share - held.strike_share).abs()
    similar = (days_off <= MAX_DAYS_OFF) & (strike_off <= MAX_STRIKE_OFF)
    if similar.any():
        puts = puts.assign(first=days_off, second=strike_off)[similar]
    else:
        puts = puts.assign(first=days_off / MAX_DAYS_OFF + strike_off / MAX_STRIKE_OFF, second=0)
    best = puts.sort_values(["first", "second", "expiry_date", "strike_price"]).iloc[0]
    return OldPut(best.expiry_date, best.strike_price, int(best.days_left), best.strike_share, best.settle_price, best.now, bool(similar.any()))


def replay(days: list[CrashDay], positions: pd.DataFrame, held: HeldPut,
           get_file: Callable[[date, str], Path]) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Put the positions through every crash day.

    Returns one row per day and position (move, pnl), and one row per day about the future and the put that were used.
    profit = exposure x move, for every kind of position (sql/12_portfolio.sql explains exposure).
    """
    rows, used = [], []
    for crash in days:
        shares_before, shares_now = (read_shares(get_file(day, "CM")) for day in crash[:2])
        (futures_before, puts_before), (futures_now, puts_now) = (read_nifty(get_file(day, "FO")) for day in crash[:2])
        nifty_move = future_move(crash, futures_before, futures_now)
        nifty = futures_before[min(day for day in futures_before.index if day > crash.day_before)]      # what a put's move is measured against
        put = pick_put(crash, futures_before, puts_before, puts_now, held)
        for p in positions.itertuples():
            move = (nifty_move if p.kind == "future" else (put.now - put.before) / nifty if p.kind == "put"
                    else share_move(p.holding, shares_before, shares_now, crash))
            rows.append((crash.day, p.holding, p.kind, p.sector, move, p.exposure * move))
        used.append((crash.day, crash.event, nifty_move, *put, put.before / nifty))
    return (pd.DataFrame(rows, columns=["trade_date", "holding", "kind", "sector", "move", "pnl"]),
            pd.DataFrame(used, columns=["trade_date", "event", "nifty_move", *OldPut._fields, "cost_share"]).set_index("trade_date"))


# ---------- today's portfolio ----------

def read_portfolio(cursor) -> tuple[pd.DataFrame, HeldPut, float]:
    """Return the positions without cash, what our put looks like, and its cost as a share of NIFTY."""
    cursor.execute("SELECT holding, kind, sector, exposure FROM portfolio_position WHERE kind <> 'cash' ORDER BY exposure DESC, holding")
    positions = pd.DataFrame(cursor.fetchall(), columns=["holding", "kind", "sector", "exposure"]).astype({"exposure": float})
    if positions.empty:
        raise SystemExit("There is no portfolio to test. Run  python -m src.risk.portfolio --load  first.")
    cursor.execute("""
        SELECT d.expiry_date - p.as_of, d.strike_price / f.settle_price, p.price * p.quantity / p.exposure
        FROM portfolio_position p
        JOIN dim_instrument d USING (instrument_id)
        JOIN dim_instrument i ON i.symbol = 'NIFTY' AND i.instrument_type = 'FUTIDX' AND i.expiry_date = d.expiry_date
        JOIN fact_fno_daily f ON f.instrument_id = i.instrument_id AND f.trade_date = p.as_of
        WHERE p.kind = 'put'""")
    days_left, strike_share, cost_share = cursor.fetchone()
    return positions, HeldPut(days_left, float(strike_share)), float(cost_share)


def read_main_var(cursor) -> float | None:
    """Return the newest main 95% VaR in rupees, or None if no VaR is saved."""
    cursor.execute("SELECT var_95 FROM daily_var WHERE is_main ORDER BY as_of DESC LIMIT 1")
    row = cursor.fetchone()
    return float(row[0]) if row else None


# ---------- the report ----------

def show(pnl: pd.DataFrame, used: pd.DataFrame, held: HeldPut, cost_share: float, var_95: float | None) -> None:
    kinds = daily_table(pnl, "kind").reindex(columns=["share", "gold", "future", "put"], fill_value=0) / LAKH
    total = kinds.sum(axis=1)
    print("If an old crash day happened again tomorrow: today's portfolio, in lakh rupees\n")
    print(f"{'day':11} {'event':24} {'NIFTY':>7} {'shares':>8} {'gold':>7} {'future':>7} {'put':>7} {'TOTAL':>8} {'no hedges':>10}")
    for day, row in kinds.iterrows():
        print(f"{day!s:11} {used.event[day]:24} {used.nifty_move[day]:7.1%} {row.share:8.2f} {row.gold:7.2f} {row.future:7.2f} "
              f"{row.put:7.2f} {total[day]:8.2f} {row.share + row.gold:10.2f}")

    worst = total.idxmin()
    print(f"\nThe worst is {worst}: {total[worst]:.2f} lakh, {-total[worst] * LAKH / 1e8:.1%} of the Rs 10 crore"
          + (f" and {-total[worst] * LAKH / var_95:.1f} times the main 95% VaR ({var_95 / LAKH:.2f})." if var_95 else "."))
    holdings = pnl[(pnl.trade_date == worst) & pnl.kind.isin(["share", "gold"])].nsmallest(5, "pnl")
    print("Most of it came from " + ", ".join(f"{p.holding} {p.pnl / LAKH:.2f} ({p.move:.0%})" for p in holdings.itertuples()) + ".")

    print(f"\nThe put used on each day. Ours has {held.days_left} days left, a strike at {held.strike_share:.1%} of NIFTY, "
          f"and costs {cost_share:.2%} of it.\n")
    print(f"{'day':11} {'days left':>9} {'strike':>8} {'% of NIFTY':>11} {'cost':>7} {'price before':>13} {'price after':>12}")
    for day, put in used.iterrows():
        print(f"{day!s:11} {put.days_left:9} {put.strike_price:8,.0f} {put.strike_share:11.1%} {put.cost_share:7.2%} {put.before:13,.2f} "
              f"{put.now:12,.2f}" + ("" if put.is_similar else "   not like ours: the nearest there was"))


def main() -> None:
    session = requests.Session()
    session.headers.update(dl.HEADERS)
    connection = get_engine().raw_connection()
    try:
        with connection.cursor() as cursor:
            positions, held, cost_share = read_portfolio(cursor)
            var_95 = read_main_var(cursor)
    finally:
        connection.close()
    try:
        pnl, used = replay(read_days(), positions, held, lambda day, segment: find_file(day, segment, session))
    except dl.DownloadFailed as error:
        raise SystemExit(f"NSE could not be reached ({error}). Wait a while, then run the same command again.")
    show(pnl, used, held, cost_share, var_95)


if __name__ == "__main__":
    main()
