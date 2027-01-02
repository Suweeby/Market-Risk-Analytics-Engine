"""Do the stress tests (Module 5) give the right rupees? Checked on tiny made-up NSE files. No internet needed.

Run from the project root:  python -m pytest tests/test_stress.py
"""
import json
import re
import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import requests
from psycopg2.extras import execute_values
from scipy.stats import norm

from src.ingest import download as dl
from src.risk import portfolio
from src.risk.portfolio import Target
from src.stress import attribution, crashes, greeks, save, shocks
from src.stress.attribution import Market, UsedPut
from src.stress.crashes import CrashDay, HeldPut
from src.stress.greeks import Put
from src.stress.shocks import Shock
from test_analytics import create_views
from test_download import FakeResponse, FakeSession, make_zip, no_waiting      # noqa: F401  (no_waiting: a fixture that skips the pauses)
from test_risk import LAST_DAY, full_year                                       # noqa: F401  (a fixture: a saved portfolio and VaR)

FRIDAY, MONDAY = date(2020, 3, 20), date(2020, 3, 23)
CRASH = CrashDay(FRIDAY, MONDAY, "Made up")
OURS = HeldPut(days_left=32, strike_share=0.94)
POSITIONS = pd.DataFrame([("ABC", "share", "Banks", 1_000_000.0), ("GOLDBEES", "gold", "Gold", 500_000.0),
                          ("NIFTY FUT", "future", "Index hedge", -2_000_000.0), ("NIFTY PUT", "put", "Index hedge", 3_000_000.0)],
                         columns=["holding", "kind", "sector", "exposure"])

MARCH, WEEKLY, APRIL = date(2020, 3, 26), date(2020, 4, 23), date(2020, 4, 30)      # 6, 34 and 41 days after that Friday
FUTURES = pd.Series({MARCH: 10_000.0, APRIL: 10_350.0})                             # so 10,280 on the weekly put's date


def write_zip(path: Path, lines: list[str]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("bhav.csv", "\n".join(lines))
    return path


def cm_file(raw_dir: Path, day: date, shares: dict[str, tuple[float, float]]) -> Path:
    """Write the share file as NSE did in 2008: no ISIN, and an empty last column. shares: {symbol: (previous close, close)}."""
    lines = ["SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,TOTTRDQTY,TOTTRDVAL,TIMESTAMP,"]
    lines += [f"{name},EQ,1,1,1,{close},1,{previous},5,5,{day:%d-%b-%Y}," for name, (previous, close) in shares.items()]
    return write_zip(dl.local_path(day, "CM", raw_dir), lines + [f"ABC,BE,1,1,1,1,1,1,5,5,{day:%d-%b-%Y},"])


def fo_file(raw_dir: Path, day: date, futures: dict[date, float], puts: dict[tuple[date, float], tuple[float, int]]) -> Path:
    """Write the F&O file. puts: {(expiry, strike): (settlement price, contracts traded)}."""
    lines = ["INSTRUMENT,SYMBOL,EXPIRY_DT,STRIKE_PR,OPTION_TYP,OPEN,HIGH,LOW,CLOSE,SETTLE_PR,CONTRACTS,VAL_INLAKH,OPEN_INT,CHG_IN_OI,TIMESTAMP,"]
    lines += [f"FUTIDX,{name},{expiry:%d-%b-%Y},0,XX,1,1,1,1,{price},9,1,1,1,{day:%d-%b-%Y}," for expiry, price in futures.items() for name in ("NIFTY", "BANKNIFTY")]
    lines += [f"OPTIDX,NIFTY,{expiry:%d-%b-%Y},{strike},{kind},1,1,1,1,{price},{traded},1,1,1,{day:%d-%b-%Y},"
              for (expiry, strike), (price, traded) in puts.items() for kind, price in (("PE", price), ("CE", 7))]
    return write_zip(dl.local_path(day, "FO", raw_dir), lines)


# ---------- the rupees ----------

def test_profit_is_exposure_times_the_old_move(tmp_path):
    cm_file(tmp_path, FRIDAY, {"ABC": (99, 100), "GOLDBEES": (50, 50)})
    cm_file(tmp_path, MONDAY, {"ABC": (100, 88), "GOLDBEES": (50, 51)})
    fo_file(tmp_path, FRIDAY, FUTURES, {(APRIL, 9700): (200, 5)})
    fo_file(tmp_path, MONDAY, FUTURES * 0.9, {(APRIL, 9700): (700, 5)})
    pnl, used = crashes.replay([CRASH], POSITIONS, OURS, lambda day, segment: dl.local_path(day, segment, tmp_path))
    assert dict(zip(pnl.holding, pnl.pnl)) == pytest.approx({
        "ABC": -120_000, "GOLDBEES": 10_000,        # -12% and +2%
        "NIFTY FUT": 200_000,                       # sold, so it gains when NIFTY falls 10%
        "NIFTY PUT": 150_000})                      # 500 points of a future at 10,000 = 5% of the exposure
    assert (used.event[MONDAY], used.nifty_move[MONDAY], used.cost_share[MONDAY]) == ("Made up", pytest.approx(-0.1), pytest.approx(0.02))


def test_on_an_expiry_day_the_put_is_measured_against_the_future_that_ends(tmp_path):
    """v_nifty_put does the same: at the close before, that future was still the nearest one."""
    for day in (FRIDAY, MONDAY):
        cm_file(tmp_path, day, {"ABC": (100, 100), "GOLDBEES": (50, 50)})
    fo_file(tmp_path, FRIDAY, {MONDAY: 8_000, APRIL: 10_000}, {(APRIL, 9400): (200, 5)})
    fo_file(tmp_path, MONDAY, {MONDAY: 1, APRIL: 9_000}, {(APRIL, 9400): (600, 5)})
    pnl, _ = crashes.replay([CRASH], POSITIONS, OURS, lambda day, segment: dl.local_path(day, segment, tmp_path))
    assert pnl.set_index("kind").pnl[["future", "put"]].tolist() == pytest.approx([200_000, 150_000])     # -10%, and 400 / 8,000 = 5%


def test_the_new_file_format_gives_the_same_prices(tmp_path):
    day = date(2026, 3, 19)
    cm = write_zip(dl.local_path(day, "CM", tmp_path), ["TckrSymb,SctySrs,ClsPric,PrvsClsgPric", "ABC,EQ,88,100", "ABC,BE,1,1"])
    fo = write_zip(dl.local_path(day, "FO", tmp_path), ["FinInstrmTp,TckrSymb,XpryDt,StrkPric,OptnTp,SttlmPric,TtlTradgVol",
                                                        "IDF,NIFTY,2026-03-30,,,10000,9", "IDO,NIFTY,2026-03-30,9400,PE,70,5",
                                                        "IDO,NIFTY,2026-03-30,9500,PE,0,5", "STO,ABC,2026-03-30,9400,PE,1,5"])
    assert crashes.read_shares(cm).to_dict("index") == {"ABC": {"close_price": 88, "prev_close": 100}}
    futures, puts = crashes.read_nifty(fo)
    assert futures.to_dict() == {date(2026, 3, 30): 10_000}
    assert puts.to_dict("index") == {(date(2026, 3, 30), 9400): {"settle_price": 70, "volume": 5}}      # a price of 0 means no price


# ---------- shares ----------

def shares(**prices) -> pd.DataFrame:
    return pd.DataFrame.from_dict(prices, orient="index", columns=["close_price", "prev_close"])


def test_a_renamed_share_is_found_under_its_old_symbol():
    assert crashes.share_move("INFY", shares(INFOSYSTCH=(1000, 990)), shares(INFOSYSTCH=(950, 1000)), CRASH) == pytest.approx(-0.05)


@pytest.mark.parametrize("before, now, message", [
    ({}, {"ABC": (90, 100)}, "did not trade"),
    ({"ABC": (100, 99)}, {}, "did not trade"),
    ({"ABC": (97, 99)}, {"ABC": (90, 100)}, "really the trading day before"),
    ({"ABC": (100, 99)}, {"ABC": (50, 100)}, "looks like a split"),
])
def test_a_wrong_move_is_refused(before, now, message):
    with pytest.raises(ValueError, match=message):
        crashes.share_move("ABC", shares(**before), shares(**now), CRASH)


# ---------- the future ----------

def test_a_future_that_ends_that_day_is_not_used():
    before, now = pd.Series({MONDAY: 10_000.0, APRIL: 10_100.0}), pd.Series({MONDAY: 1.0, APRIL: 9_090.0})
    assert crashes.future_move(CRASH, before, now) == pytest.approx(-0.1)


def test_a_moved_expiry_date_is_still_the_same_future():
    moved = pd.Series({date(2020, 3, 25): 9_000.0, APRIL: 1.0})
    assert crashes.future_move(CRASH, FUTURES, moved) == pytest.approx(-0.1)
    ends_today = pd.Series({MONDAY: 1.0, APRIL: 9_315.0})                       # moved to the crash day itself: use the next one
    assert crashes.future_move(CRASH, FUTURES, ends_today) == pytest.approx(-0.1)


# ---------- the put ----------

def puts(rows: dict[tuple[date, float], tuple[float, float]]) -> pd.DataFrame:
    return pd.DataFrame.from_dict(rows, orient="index", columns=["settle_price", "volume"]).set_axis(
        pd.MultiIndex.from_tuples(rows, names=["expiry_date", "strike_price"]))


def chosen(before: dict, now: dict | None = None) -> crashes.OldPut:
    return crashes.pick_put(CRASH, FUTURES, puts(before), puts(before if now is None else now), OURS)


NEAR, NEXT = (date(2020, 4, 16), 9600), (WEEKLY, 9700)      # 27 and 34 days left. Ours has 32.


def test_the_nearest_number_of_days_wins_then_the_nearest_strike():
    put = chosen({NEAR: (1, 5), NEXT: (2, 5), (WEEKLY, 9600): (3, 5)})
    assert (put.expiry_date, put.strike_price, put.days_left, put.before, put.is_similar) == (WEEKLY, 9700, 34, 2, True)
    assert put.strike_share == pytest.approx(9700 / 10_280)                     # on the line between the two futures


@pytest.mark.parametrize("before, now", [
    ({NEXT: (2, 0), NEAR: (1, 5)}, None),                   # nobody traded it
    ({NEXT: (2, 5), NEAR: (1, 5)}, {NEAR: (1, 5)}),         # no price on the crash day
])
def test_a_put_without_two_real_prices_is_skipped(before, now):
    assert (chosen(before, now).expiry_date, chosen(before, now).strike_price) == NEAR


def test_in_between_strikes_are_not_read(tmp_path):
    path = fo_file(tmp_path, FRIDAY, FUTURES, {(APRIL, 9650): (1, 5), (APRIL, 9700): (2, 5), (APRIL, 9800): (0, 5)})
    assert crashes.read_nifty(path)[1].index.tolist() == [(APRIL, 9700)]


def test_without_a_put_like_ours_the_least_different_one_is_marked():
    put = chosen({(MARCH, 9400): (1, 5), (APRIL, 9800): (2, 5), (APRIL, 10_300): (3, 5)})
    assert (put.expiry_date, put.strike_price, put.is_similar) == (APRIL, 9800, False)      # 9 days and 0.7% off, against 26 days or 5.5%


@pytest.mark.parametrize("expiry, strike, similar", [
    (WEEKLY, 9700, True),
    (WEEKLY, 9900, False),          # 34 days left is fine, but the strike is 2.3% off
    (APRIL, 9700, False),           # the strike is fine, but 41 days left is 9 off
])
def test_like_ours_needs_both_the_days_and_the_strike(expiry, strike, similar):
    assert chosen({(expiry, strike): (1, 5)}).is_similar is similar


def test_a_put_that_ends_that_day_is_never_used():
    assert chosen({(MONDAY, 9400): (1, 5), (APRIL, 10_300): (3, 5)}).expiry_date == APRIL
    with pytest.raises(ValueError, match="No NIFTY put"):
        chosen({(MONDAY, 9400): (1, 5)})


# ---------- the files ----------

def test_a_file_is_downloaded_once_and_kept_apart(tmp_path):
    session = FakeSession(lambda url: FakeResponse(200, make_zip()))
    path = crashes.find_file(MONDAY, "CM", session, tmp_path)
    assert path == tmp_path / "stress" / "cm" / "cm23MAR2020bhav.csv.zip" and path.exists()
    assert crashes.find_file(MONDAY, "CM", session, tmp_path) == path
    assert len(session.urls) == 1


def test_a_file_from_the_normal_download_is_used(tmp_path):
    path = cm_file(tmp_path, MONDAY, {"ABC": (1, 1)})
    assert crashes.find_file(MONDAY, "CM", FakeSession(lambda url: requests.ConnectionError()), tmp_path) == path


def test_a_day_without_trading_is_explained(tmp_path):
    with pytest.raises(SystemExit, match="Was that a trading day"):
        crashes.find_file(MONDAY, "CM", FakeSession(lambda url: FakeResponse(404)), tmp_path)


def test_the_list_of_crash_days(tmp_path):
    days = crashes.read_days()
    assert len(days) == len({crash.day for crash in days}) == 8
    assert all(0 < (crash.day - crash.day_before).days <= 4 for crash in days)
    wrong = tmp_path / "days.csv"
    wrong.write_text("day_before,day,event\n2020-03-23,2020-03-20,Swapped\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Swapped"):
        crashes.read_days(wrong)


# ---------- the portfolio and the report ----------

def test_the_saved_portfolio_is_read(full_year):                                # noqa: F811
    # The put held ends on 25 February. Give that month's future a price of its own: the strike is measured against it.
    full_year.execute("UPDATE fact_fno_daily SET settle_price = 20900 WHERE trade_date = %s AND instrument_id = "
                      "(SELECT instrument_id FROM dim_instrument WHERE instrument_type = 'FUTIDX' AND expiry_date = '2025-02-25')", (LAST_DAY,))
    positions, held, cost_share = crashes.read_portfolio(full_year)
    assert set(positions.kind) == {"share", "gold", "future", "put"}            # no cash: it never moves
    assert held == (60, pytest.approx(19_000 / 20_900))
    full_year.execute("SELECT (SELECT price FROM portfolio_position WHERE kind = 'put') / (SELECT price FROM portfolio_position WHERE kind = 'future')")
    assert cost_share == pytest.approx(float(full_year.fetchone()[0]))
    full_year.execute("SELECT var_95 FROM daily_var WHERE is_main AND as_of = %s", (LAST_DAY,))
    newest = float(full_year.fetchone()[0])
    assert crashes.read_main_var(full_year) == newest

    full_year.execute("DELETE FROM daily_var; DELETE FROM portfolio_position")
    assert crashes.read_main_var(full_year) is None
    with pytest.raises(SystemExit, match="no portfolio"):
        crashes.read_portfolio(full_year)


def test_the_report(capsys):
    def day(when, *lakhs):
        return POSITIONS.assign(trade_date=when, move=-0.1, pnl=[amount * 100_000 for amount in lakhs])[["trade_date", "holding", "kind", "sector", "move", "pnl"]]
    used = pd.DataFrame([(FRIDAY, "Calm", -0.01, APRIL, 9700, 41, 0.937, 200, 210, False, 0.02), (MONDAY, "Crash", -0.13, WEEKLY, 9700, 34, 0.944, 150, 900, True, 0.015)],
                        columns=["trade_date", "event", "nifty_move", *crashes.OldPut._fields, "cost_share"]).set_index("trade_date")
    crashes.show(pd.concat([day(FRIDAY, -3, 1, 0.5, 0), day(MONDAY, -90, -5, 20, 25)]), used, OURS, 0.0015, 1_000_000)
    printed = capsys.readouterr().out
    rows = [line.split() for line in printed.splitlines()]
    assert ["2020-03-23", "Crash", "-13.0%", "-90.00", "-5.00", "20.00", "25.00", "-50.00", "-95.00"] in rows
    assert "The worst is 2020-03-23: -50.00 lakh, 5.0% of the Rs 10 crore and 5.0 times the main 95% VaR (10.00)." in printed
    assert "Most of it came from ABC -90.00 (-10%), GOLDBEES -5.00 (-10%)." in printed
    assert printed.count("not like ours") == 1 and rows[-2][-1] == "was"        # only Friday's put is marked


# ---------- 5.2: the Greeks ----------

def put_with(listed: dict[float, float], strike: float = 9_000, days_left: int = 32, units: int = 100) -> Put:
    return Put(units, strike, APRIL, days_left, 10_000, pd.Series(listed, dtype=float))


LIST = {8_000: 25, 9_000: 100, 9_500: 160, 10_000: 400}


@pytest.mark.parametrize("change, price", [
    ({}, 100),                                      # nothing happened: NSE's own price
    ({"nifty_move": -0.1}, 400 * 0.9),              # NIFTY falls to our strike: what the put at NIFTY costs, on a 10% lower NIFTY
    ({"nifty_move": 0.125}, 25 * 1.125),            # NIFTY rises to 11,250: our strike is now 20% away, like 8,000 was
    ({"stretch": 2}, 160 * 2),                      # moves twice as big: 1,000 points are as hard to reach as 500 were, and pay double
    ({"nifty_move": -0.1, "stretch": 2}, 400 * 0.9 * 2),
])
def test_the_puts_new_price_is_read_from_the_list(change, price):
    assert greeks.put_price(put_with(LIST), **change) == pytest.approx(price)


def test_between_two_strikes_the_price_grows_by_the_same_percentage():
    assert greeks.put_price(put_with(LIST, strike=8_500)) == pytest.approx(50)      # 25, 50, 100


@pytest.mark.parametrize("change", [{"nifty_move": -0.2}, {"nifty_move": 0.2}, {"stretch": 0.4}])
def test_a_change_beyond_the_list_is_refused(change):
    with pytest.raises(ValueError, match="too big to read off"):
        greeks.put_price(put_with(LIST), **change)


def average_payout(strike: float, future: float, size: float) -> float:
    far = (strike - future) / (size * future)
    return size * future * (far * norm.cdf(far) + norm.pdf(far))


@pytest.mark.parametrize("nifty_move, stretch", [(-0.01, 1), (0.01, 1), (0, 1.1), (0, (31 / 32) ** 0.5), (-0.1, 1.4)])
def test_it_is_right_in_a_market_where_the_answer_is_known(nifty_move, stretch):
    """NIFTY's possible moves follow a bell curve with a usual size of 4%. A put is then worth its average payout."""
    put = put_with({k: average_payout(k, 10_000, 0.04) for k in range(8_000, 12_100, 50)}, strike=9_400)
    right = average_payout(9_400, 10_000 * (1 + nifty_move), 0.04 * stretch)
    assert greeks.put_price(put, nifty_move, stretch) == pytest.approx(right, rel=0.003)


@pytest.mark.parametrize("nifty_move, stretch", [(0.01, 1), (0, (31 / 32) ** 0.5)], ids=["NIFTY rises", "a day passes"])
def test_our_strike_can_be_the_lowest_one_in_the_list(nifty_move, stretch):
    """The same market, but no put below ours traded. The change in price must still be about right."""
    listed = pd.Series({float(k): average_payout(k, 10_000, 0.04) for k in range(9_400, 12_100, 50)})
    put = put_with(greeks.add_lower_strike(listed, 10_000), strike=9_400)
    right = average_payout(9_400, 10_000 * (1 + nifty_move), 0.04 * stretch) - listed[9_400]
    assert greeks.put_price(put, nifty_move, stretch) - greeks.put_price(put) == pytest.approx(right, rel=0.1)
    with pytest.raises(ValueError, match="too big to read off"):
        greeks.put_price(put, 0.03)                             # but only for a small change


def test_beta_is_the_average_move_per_move_of_nifty():
    nifty = pd.Series([0.01, -0.02, 0.03, 0.0])
    moves = pd.DataFrame({"TWICE": 2 * nifty + 0.001, "AGAINST": -0.5 * nifty, "AWAY": [0.015, -0.03, None, 0.0]})     # AWAY has no move on day 3
    assert greeks.betas(moves, nifty).to_dict() == pytest.approx({"TWICE": 2, "AGAINST": -0.5, "AWAY": 1.5})


def test_each_position_gets_its_greeks():
    beta = pd.Series({"ABC": 1.5, "GOLDBEES": 0.1})
    put = put_with({8_000 + 100 * i: 10 * 1.2 ** i for i in range(30)}, days_left=2)
    table = greeks.greeks(greeks.reactions(POSITIONS, beta, put))
    assert table.delta.drop("NIFTY PUT").to_dict() == pytest.approx({"ABC": 15_000, "GOLDBEES": 500, "NIFTY FUT": -20_000})
    assert (table.drop("NIFTY PUT")[["gamma", "vega", "theta"]].abs() < 1e-9).all(axis=None)
    change = {name: 100 * (greeks.put_price(put, *how) - greeks.put_price(put))                     # 100 units
              for name, how in {"falls": (-0.01, 1), "rises": (0.01, 1), "vega": (0, 1.1), "theta": (0, 0.5 ** 0.5)}.items()}
    ours = table.loc["NIFTY PUT"]
    assert (ours.vega, ours.theta) == pytest.approx((change["vega"], change["theta"]))              # 1 of 2 days left: moves are the square root of 1/2 as big
    assert ours.delta == pytest.approx((change["rises"] - change["falls"]) / 2)
    assert ours.gamma == pytest.approx(change["rises"] + change["falls"])
    assert ours.delta < 0 < ours.gamma and ours.theta < 0 < ours.vega                               # what holding a put always means


def test_the_put_and_the_moves_are_read_from_the_database(full_year):           # noqa: F811
    end = date(2025, 2, 25)                         # the last day of the put we hold (strike 19,000)
    full_year.execute("UPDATE fact_fno_daily SET settle_price = 20900 WHERE trade_date = %s AND instrument_id = "
                      "(SELECT instrument_id FROM dim_instrument WHERE instrument_type = 'FUTIDX' AND expiry_date = %s)", (LAST_DAY, end))
    for expiry, strike, side, price, close, traded in [
            (end, 18_000, "PE", 40, 40, 100), (end, 21_000, "PE", 700, 700, 100),
            (end, 18_050, "PE", 1, 1, 100), (end, 18_500, "PE", 1, 1, 0), (end, 18_600, "CE", 1, 1, 100), (date(2025, 1, 28), 18_700, "PE", 1, 1, 100),
            (end, 20_000, "PE", 900, 900, 99), (end, 20_500, "PE", 900, 650, 500)]:         # hardly traded, and not the price of the last trade
        full_year.execute("INSERT INTO dim_instrument (symbol, instrument_type, expiry_date, strike_price, option_type) "
                          "VALUES ('NIFTY', 'OPTIDX', %s, %s, %s) RETURNING instrument_id", (expiry, strike, side))
        full_year.execute("INSERT INTO fact_fno_daily (trade_date, instrument_id, settle_price, close_price, volume) VALUES (%s, %s, %s, %s, %s)",
                          (LAST_DAY, full_year.fetchone()[0], price, close, traded))
    full_year.execute("UPDATE fact_fno_daily SET volume = 5 WHERE instrument_id = (SELECT instrument_id FROM portfolio_position WHERE kind = 'put')")
    put = greeks.read_put(full_year)
    assert (put.strike, put.expiry_date, put.days_left, put.future) == (19_000, end, 60, 20_900)
    assert put.listed.index.tolist() == [18_000 - 418, 18_000, 19_000, 21_000]  # prices to trust, and always our own put: it is what we paid
    assert put.listed.iloc[0] == pytest.approx(40 * (40 / put.listed[19_000]) ** 0.418)     # 2% of NIFTY lower, on the line through the two lowest
    full_year.execute("SELECT quantity, price FROM portfolio_position WHERE kind = 'put'")
    units, price = full_year.fetchone()
    assert (put.units, greeks.put_price(put)) == (units, pytest.approx(float(price)))

    moves, nifty = greeks.read_moves(full_year)
    assert list(moves) == ["ABC", "GOLDBEES"] and len(moves) == len(nifty) == 259
    full_year.execute("SELECT regr_slope(r.simple_return, f.daily_return) FROM v_daily_return r JOIN v_nifty_future f USING (trade_date) "
                      "WHERE r.current_symbol = 'ABC'")
    assert greeks.betas(moves, nifty)["ABC"] == pytest.approx(float(full_year.fetchone()[0]))       # Postgres finds the same slope

    full_year.execute("UPDATE portfolio_position SET as_of = '2024-06-12'")     # an old portfolio must not see later days
    assert str(greeks.read_moves(full_year)[0].index.max()) == "2024-06-12"
    full_year.execute("DELETE FROM portfolio_position")
    with pytest.raises(SystemExit, match="no portfolio"):
        greeks.read_positions(full_year)


def test_the_greeks_report(capsys):
    nifty = pd.Series(np.sin(np.arange(300)) / 100)
    own = pd.Series(np.cos(np.arange(300)) / 100)
    positions = POSITIONS[["holding", "kind", "exposure"]]
    greeks.show(positions, pd.DataFrame({"ABC": 1.5 * nifty + own, "GOLDBEES": 0 * nifty}), nifty, put_with(LIST))
    rows = [line.split() for line in capsys.readouterr().out.splitlines()]
    price = {move: greeks.put_price(put_with(LIST), move) for move in (-0.01, 0.01)}
    falls, rises = (100 * (price[move] - 100) for move in (-0.01, 0.01))
    beta = greeks.betas(pd.DataFrame({"ABC": 1.5 * nifty + own}), nifty)["ABC"]
    amounts = (-10_000 * beta, 0, 20_000, falls, -10_000 * beta + 20_000 + falls, -10_000 * beta)
    assert ["NIFTY", "falls", "1%"] + [f"{amount:,.0f}" for amount in amounts] in rows
    delta = next(r for r in rows if r[:1] == ["delta"])
    assert delta[1] == f"{10_000 * beta - 20_000 + (rises - falls) / 2:,.0f}"
    assert ["ABC", f"{beta:.2f}", f"{10_000 * beta:,.0f}"] in rows
    assert "8.0%" in next(r for r in rows if r[:2] == ["Today's", "option"])       # the put at NIFTY costs 400, so 2 x 4%


# ---------- 5.3: what-if shocks ----------

DAYS = np.arange(200)
BANKS, OTHERS = pd.Series(np.sin(DAYS) / 100), pd.Series(np.cos(DAYS) / 100)
NIFTY = 0.3 * BANKS + 0.7 * OTHERS                                                  # so banks are 30% of this NIFTY
MARKET = pd.DataFrame({"ABC": BANKS + 0.002, "XYZ": OTHERS, "GOLDBEES": 0.5 * NIFTY})
BOOK = pd.concat([POSITIONS, pd.DataFrame([("XYZ", "share", "IT", 4_000_000.0)], columns=list(POSITIONS))])


def shock_book(shock: Shock, put: Put | None = None) -> tuple[pd.Series, pd.Series]:
    """Put BOOK through one shock. Returns the rupees per position, and what NIFTY and the put did."""
    pnl, used = shocks.run([shock], BOOK, MARKET, NIFTY, put or put_with(LIST))
    return pnl.set_index("holding").pnl, used.loc[shock.name]


def test_when_nifty_falls_everything_falls_by_its_beta():
    pnl, used = shock_book(Shock("Crash", nifty=-0.1))
    beta = greeks.betas(MARKET, NIFTY)
    assert beta["GOLDBEES"] == pytest.approx(0.5) and beta["ABC"] != pytest.approx(beta["XYZ"], abs=0.1)
    assert pnl.to_dict() == pytest.approx({
        "ABC": -100_000 * beta["ABC"], "XYZ": -400_000 * beta["XYZ"], "GOLDBEES": -25_000,
        "NIFTY FUT": 200_000,                                   # sold, so it gains
        "NIFTY PUT": 100 * (400 * 0.9 - 100)})                  # 100 units, and the price test_the_puts_new_price_is_read_from_the_list has
    assert used.nifty_move == -0.1 and used.on_list


def test_only_the_put_feels_volatility():
    pnl, used = shock_book(Shock("Fear", stretch=2))
    assert pnl.drop("NIFTY PUT").eq(0).all() and pnl["NIFTY PUT"] == pytest.approx(100 * (320 - 100))
    assert used.nifty_move == 0


def test_two_changes_at_once_are_priced_together():
    pnl, _ = shock_book(Shock("Both", nifty=-0.1, stretch=2))
    assert pnl["NIFTY PUT"] == pytest.approx(100 * (400 * 0.9 * 2 - 100))
    assert pnl["ABC"] == shock_book(Shock("Crash", nifty=-0.1))[0]["ABC"]


def test_when_the_banks_fall_nifty_falls_by_their_share_of_it():
    pnl, used = shock_book(Shock("Banks", sector="Banks", sector_move=-0.2))
    assert used.nifty_share == pytest.approx(0.3) and used.nifty_move == pytest.approx(-0.06)
    assert pnl.drop("NIFTY PUT").to_dict() == pytest.approx({"ABC": -200_000, "XYZ": 0, "GOLDBEES": 0, "NIFTY FUT": 120_000})
    assert pnl["NIFTY PUT"] == pytest.approx(100 * (greeks.put_price(put_with(LIST), -0.06) - 100))


def test_the_share_of_nifty_uses_the_size_of_each_holding():
    """Two banks: one of 3 million that moves with NIFTY's bank part, and one of 1 million that hardly moves."""
    positions = pd.DataFrame([("BIG", "share", "Banks", 3e6), ("SMALL", "share", "Banks", 1e6), ("XYZ", "share", "IT", 1e6)],
                             columns=["holding", "kind", "sector", "exposure"])
    moves = pd.DataFrame({"XYZ": OTHERS, "SMALL": 0 * BANKS, "BIG": BANKS})
    moves.loc[3, "XYZ"] = None                                  # a day without a move is left out
    assert shocks.nifty_share("Banks", positions, moves, NIFTY) == pytest.approx(0.3 / 0.75)
    assert shocks.nifty_share("IT", positions, moves, NIFTY) == pytest.approx(0.7)


def test_gold_is_not_in_nifty_so_nothing_helps_when_it_falls():
    pnl, used = shock_book(Shock("Gold", sector="Gold", sector_move=-0.1))
    assert pnl.to_dict() == {"ABC": 0, "XYZ": 0, "GOLDBEES": pytest.approx(-50_000), "NIFTY FUT": 0, "NIFTY PUT": 0}
    assert used.nifty_move == used.nifty_share == 0


def test_beyond_the_list_the_put_is_worth_strike_minus_nifty():
    pnl, used = shock_book(Shock("Crash", nifty=-0.2))          # strike 9,000 and NIFTY at 8,000
    assert used.put_price == pytest.approx(1_000) and not used.on_list
    assert pnl["NIFTY PUT"] == pytest.approx(100 * (1_000 - 100))
    with pytest.raises(ValueError, match="too big to read off"):
        shock_book(Shock("Boom", nifty=0.2))                    # NIFTY above the strike: that rule would say less than nothing


def test_an_unknown_sector_is_refused():
    with pytest.raises(ValueError, match="no sector called Bank"):
        shock_book(Shock("Typing mistake", sector="Bank", sector_move=-0.1))


@pytest.mark.parametrize("shock", shocks.SHOCKS, ids=lambda shock: shock.name)
def test_each_shock_does_what_its_name_says(shock):
    """'NIFTY falls 10%, volatility up 40%' must be -10% and 1.4 times."""
    said = {}
    for part in shock.name.split(", "):
        what, size = part.rsplit(" ", 1)
        said[what.lower()] = float(size.rstrip("%")) / 100
    does = {"nifty falls": -shock.nifty, "volatility up": shock.stretch - 1, f"{shock.sector} fall".lower(): -shock.sector_move,
            f"{shock.sector} falls".lower(): -shock.sector_move}
    assert said == pytest.approx({what: size for what, size in does.items() if size and what in said})
    assert sum(size != 0 for size in (shock.nifty, shock.stretch - 1, shock.sector_move)) == len(said)      # and nothing else


def about_the_shocks(path: Path) -> str:
    """What the README or the dashboard's stress page says about how the shares move in the made-up shocks."""
    text = path.read_text(encoding="utf-8-sig")
    if path.suffix == ".json":
        lines = json.loads(text)["visual"]["objects"]["general"][0]["properties"]["paragraphs"]
        return next(line for line in ("".join(run["value"] for run in line["textRuns"]) for line in lines) if line.startswith("What-if shock"))
    limits = text.split("## What would a disaster cost?")[1].split("\n## ")[0].split("\n- ")
    return next(" ".join(limit.split()) for limit in limits if "(its beta)" in limit)


@pytest.mark.parametrize("path", [Path("README.md"), Path("dashboard/RiskDesk.Report/definition/pages/stress/visuals/how_to_read/visual.json")],
                         ids=["README", "stress page"])
def test_readers_are_told_when_the_shares_stand_still(path):
    """The shares follow NIFTY only when NIFTY itself falls. XYZ is no bank and no gold: every shock that leaves it alone must be named."""
    if not path.exists():
        pytest.skip("not in the Docker image")
    pnl, _ = shocks.run(shocks.SHOCKS, BOOK, MARKET, NIFTY, put_with(LIST))
    xyz = pnl[pnl.holding == "XYZ"].set_index("shock").pnl
    still = {(shock.sector or "volatility").lower() for shock in shocks.SHOCKS if xyz[shock.name] == 0}
    told = next((sentence.lower() for sentence in about_the_shocks(path).split(". ") if "stand still" in sentence), "nothing")
    assert still and {cause for cause in still if cause not in told} == set()


def test_the_shock_report(capsys):
    todo = [Shock("NIFTY falls 10%", nifty=-0.1), Shock("NIFTY falls 20%", nifty=-0.2), Shock("Fear", stretch=2),
            Shock("Banks fall 20%", sector="Banks", sector_move=-0.2)]
    pnl, used = shocks.run(todo, BOOK, MARKET, NIFTY, put_with(LIST))
    shocks.show(pnl, used, put_with(LIST), one_percent=-41_000, var_95=100_000)
    out = capsys.readouterr().out
    rows = [line.split() for line in out.splitlines()]
    beta = greeks.betas(MARKET, NIFTY)
    shares = -(1e6 * beta["ABC"] + 4e6 * beta["XYZ"]) * 0.1 / 1e5
    ten, twenty = shares - 0.25 + 2 + 0.26, 2 * shares - 0.5 + 4 + 0.9
    assert ["NIFTY", "falls", "10%", "-10.0%", f"{shares:.2f}", "-0.25", "2.00", "0.26", f"{ten:.2f}", f"{shares - 0.25:.2f}", f"{-ten:.1f}"] in rows
    assert ["NIFTY", "falls", "20%", "-20.0%", f"{2 * shares:.2f}", "-0.50", "4.00", "0.90", f"{twenty:.2f}", f"{2 * shares - 0.5:.2f}",
            f"{-twenty:.1f}", "*"] in rows
    assert ["Fear", "0.0%", "0.00", "0.00", "0.00", "0.22", "0.22", "0.00"] in rows                         # a gain is not compared with the VaR
    assert "ends at strike 10,000" in out and f'"NIFTY falls 20%": {twenty:.2f} lakh, {-twenty / 1000:.1%}' in out
    assert f"costs 0.41 lakh. Ten times that is 4.10, but a 10% fall costs {-ten:.2f}" in out
    assert "Banks fall 20%: with every 1% of that, NIFTY itself falls 0.30%" in out

    shocks.show(*shocks.run(todo[2:3], BOOK, MARKET, NIFTY, put_with(LIST)), put_with(LIST), one_percent=-41_000, var_95=None)
    out = capsys.readouterr().out                               # no saved VaR, and no notes about shocks that were not asked for
    assert "VaR (" not in out and "NSE's list" not in out and "Ten times" not in out and "every 1% of that" not in out


# ---------- 5.4: why did we gain or lose? ----------

THURSDAY, NEXT_MONDAY = date(2020, 3, 19), date(2020, 3, 23)                        # 4 days apart
MAY = date(2020, 5, 28)                                                             # April's put has 42 days left on that Thursday, May's 70


def bell_market(day: date, future: float, daily_size: float, months=(APRIL, MAY)) -> Market:
    """A market in which NIFTY's possible moves follow a bell curve: every price is known."""
    size = {month: daily_size * (month - day).days ** 0.5 for month in months}
    return Market(futures=pd.Series(future, index=list(months)),
                  puts={month: pd.Series({k: average_payout(k, future, size[month]) for k in range(7_000, 13_100, 50)}) for month in months},
                  pairs={month: 2 * average_payout(future, future, size[month]) / future for month in months})


@pytest.mark.parametrize("expiry", [APRIL, date(2020, 4, 23), date(2020, 5, 7)], ids=["monthly", "a week shorter", "a week longer"])
def test_the_puts_split_is_right_in_a_market_where_the_answer_is_known(expiry):
    """NIFTY falls 3%, 4 days pass, and every possible move gets a quarter bigger. 50 puts at strike 9,500."""
    before, now = bell_market(THURSDAY, 10_000, 0.006), bell_market(NEXT_MONDAY, 9_700, 0.0075)
    split = attribution.split_put(UsedPut(NEXT_MONDAY, THURSDAY, expiry, 9_500, 10_000), before, now, -0.03, exposure=500_000)
    left, later = (expiry - THURSDAY).days ** 0.5, (expiry - NEXT_MONDAY).days ** 0.5
    worth = [50 * average_payout(9_500, *market) for market in
             [(10_000, 0.006 * left), (9_700, 0.006 * left), (9_700, 0.006 * later), (9_700, 0.0075 * later)]]
    assert split == pytest.approx(dict(zip(["nifty", "time", "volatility"], np.diff(worth))), rel=0.01)
    assert split["nifty"] > 0 > split["time"] and split["volatility"] > 0


def test_a_weekly_put_uses_the_line_between_two_futures_and_its_own_scale():
    """NIFTY's futures cost 10,000 (April) and 10,280 (May). A put halfway is measured against 10,140, and its move against the nearest future."""
    halfway = date(2020, 5, 14)
    before, now = bell_market(THURSDAY, 10_000, 0.006), bell_market(NEXT_MONDAY, 10_000, 0.006)
    may = {k * 1.028: price * 1.028 for k, price in before.puts[MAY].items()}       # the same market, 2.8% higher
    before = before._replace(futures=pd.Series({APRIL: 10_000.0, MAY: 10_280.0}), puts={APRIL: before.puts[APRIL], MAY: pd.Series(may)})
    split = attribution.split_put(UsedPut(NEXT_MONDAY, THURSDAY, halfway, 9_633, 10_000), before, now, -0.02, exposure=1_000_000)
    size = 0.006 * 56 ** 0.5
    assert split["nifty"] == pytest.approx(100 * (average_payout(9_633, 10_140 * 0.98, size) - average_payout(9_633, 10_140, size)), rel=0.01)


def test_halfway_between_two_months_the_later_one_is_used():
    halfway = date(2020, 5, 14)
    before, now = bell_market(THURSDAY, 10_000, 0.006), bell_market(NEXT_MONDAY, 10_000, 0.006)
    now.pairs[MAY] *= 1.5                           # only May gets more nervous
    for market in (before, now):
        for order in (1, -1):
            pairs = dict(list(market.pairs.items())[::order])
            swapped = market._replace(pairs=pairs)
            used = UsedPut(NEXT_MONDAY, THURSDAY, halfway, 9_500, 10_000)
            split = attribution.split_put(used, *((swapped, now) if market is before else (before, swapped)), 0, 1_000_000)
            assert split["volatility"] > 1_000
    used = used._replace(expiry_date=date(2020, 5, 13))         # a day nearer to April
    assert attribution.split_put(used, before, now, 0, 1_000_000)["volatility"] == pytest.approx(0, abs=1)


def test_a_month_must_have_prices_on_both_days():
    before, now = bell_market(THURSDAY, 10_000, 0.006), bell_market(NEXT_MONDAY, 9_900, 0.006, months=(MAY,))
    used = UsedPut(NEXT_MONDAY, THURSDAY, APRIL, 9_500, 10_000)
    assert attribution.split_put(used, before, now, -0.01, 500_000)["nifty"] > 0                    # April has none on Monday, so May is used
    assert attribution.split_put(used, before, now._replace(pairs={}), -0.01, 500_000) == {"nifty": 0, "time": 0, "volatility": 0}


def test_shares_are_split_into_nifty_and_their_own_news():
    own = pd.Series([0.01, -0.01, -0.01, 0.01])
    nifty = pd.Series([0.02, 0.02, -0.02, -0.02])                                   # own news that has nothing to do with NIFTY
    pnl = pd.DataFrame({"ABC": 1_000_000 * (1.5 * nifty + own), "XYZ": 200_000 * nifty})
    from_nifty, rest = attribution.split_shares(pnl, nifty)
    assert from_nifty.ABC.tolist() == pytest.approx([30_000, 30_000, -30_000, -30_000])
    assert rest.ABC.tolist() == pytest.approx([10_000, -10_000, -10_000, 10_000])
    assert rest.XYZ.tolist() == pytest.approx([0, 0, 0, 0], abs=1e-6)


def small_history() -> tuple[pd.DataFrame, pd.Series, list[UsedPut], dict[date, Market]]:
    """Two days of profits. The put gained 7,000 on Friday, and lost 1,000 on Monday."""
    nifty = pd.Series({FRIDAY: -0.01, MONDAY: 0.03})
    profits = {"ABC": ("share", [-20_000, 40_000]), "GOLDBEES": ("gold", [1_000, 3_000]), "NIFTY FUT": ("future", [20_000, -60_000]),
               "NIFTY PUT": ("put", [7_000, -1_000])}
    history = pd.DataFrame([(day, name, kind, amount) for name, (kind, amounts) in profits.items() for day, amount in zip(nifty.index, amounts)],
                           columns=["trade_date", "holding", "kind", "pnl"]).astype({"pnl": float})
    used = [UsedPut(FRIDAY, THURSDAY, APRIL, 9_500, 10_000), UsedPut(MONDAY, FRIDAY, APRIL, 9_400, 9_900)]
    markets = {THURSDAY: bell_market(THURSDAY, 10_000, 0.006), FRIDAY: bell_market(FRIDAY, 9_900, 0.006), MONDAY: bell_market(MONDAY, 10_197, 0.005)}
    return history, nifty, used, markets


def test_every_rupee_gets_one_cause():
    history, nifty, used, markets = small_history()
    parts = attribution.attribute(history, nifty, used, markets, 500_000)
    assert parts.groupby(["trade_date", "holding"]).pnl.sum().to_dict() == pytest.approx(history.set_index(["trade_date", "holding"]).pnl.to_dict())
    assert {kind: set(rows.cause) for kind, rows in parts.groupby("kind")} == {
        "share": {"nifty", "own"}, "gold": {"nifty", "own"}, "future": {"nifty"}, "put": {"nifty", "time", "volatility", "rest"}}
    ours = parts.set_index(["trade_date", "holding", "cause"]).pnl
    assert ours[FRIDAY, "ABC", "nifty"] == pytest.approx(-0.01 * 60_000 / 0.04) and ours[MONDAY, "NIFTY FUT", "nifty"] == -60_000
    for put, move, real in zip(used, nifty, [7_000, -1_000]):
        split = attribution.split_put(put, markets[put.day_before], markets[put.trade_date], move, 500_000)
        assert {cause: ours[put.trade_date, "NIFTY PUT", cause] for cause in split} == pytest.approx(split)
        assert ours[put.trade_date, "NIFTY PUT", "rest"] == pytest.approx(real - sum(split.values()))


def test_the_prices_are_sorted_by_day_and_month():
    futures = pd.DataFrame([(FRIDAY, MAY, 10_100.0), (FRIDAY, APRIL, 10_040.0), (MONDAY, APRIL, 9_000.0)], columns=["trade_date", "expiry_date", "future"])
    options = pd.DataFrame([(FRIDAY, APRIL, side, strike, price) for side, strike, price in [
        ("PE", 5_000.0, 0.05), ("PE", 9_000.0, 90.0), ("PE", 9_900.0, 250.0), ("PE", 10_000.0, 300.0), ("PE", 10_100.0, 350.0),
        ("CE", 9_900.0, 390.0), ("CE", 10_100.0, 270.0)]]           # nobody traded the call at 10,000
        + [(FRIDAY, MAY, "PE", 10_000.0, 500.0), (MONDAY, MAY, "PE", 9_000.0, 1.0), (MONDAY, MAY, "CE", 9_000.0, 1.0)],
        columns=["trade_date", "expiry_date", "side", "strike", "price"])
    markets = attribution.build_markets(futures, options)
    friday = markets[FRIDAY]
    assert friday.futures.to_dict() == {APRIL: 10_040, MAY: 10_100} and list(friday.futures.index) == [APRIL, MAY]
    assert friday.puts[APRIL].to_dict() == {5_020: 0.05, 9_000: 90, 9_900: 250, 10_000: 300, 10_100: 350}      # from half of NIFTY upwards
    assert friday.pairs == {APRIL: pytest.approx(620 / 10_040)}     # 10,100 is nearer to 10,040 than 9,900. May has no call
    assert markets[MONDAY].pairs == {}                              # its May future had no price


def test_the_put_behind_each_day_is_read_from_the_database(full_year):              # noqa: F811
    # More monthly options: 19,500 never trades, 20,500 hardly, and NSE's price for 19,050 can't be trusted. And puts that expire two weeks earlier.
    full_year.execute("""
        INSERT INTO dim_instrument (symbol, instrument_type, expiry_date, strike_price, option_type)
        SELECT 'NIFTY', 'OPTIDX', expiry_date - days, strike, side
        FROM dim_instrument, (VALUES (0, 20000, 'PE'), (0, 20000, 'CE'), (0, 19500, 'PE'), (0, 20500, 'PE'), (0, 19050, 'PE'), (14, 19100, 'PE')) AS more (days, strike, side)
        WHERE instrument_type = 'FUTIDX';
        INSERT INTO fact_fno_daily (trade_date, instrument_id, settle_price, close_price, volume)
        SELECT DISTINCT f.trade_date, d.instrument_id, price, price, CASE d.strike_price WHEN 19500 THEN 0 WHEN 20500 THEN 99 ELSE 100 END
        FROM (SELECT DISTINCT trade_date FROM fact_fno_daily) f
        JOIN dim_instrument d ON d.instrument_type = 'OPTIDX' AND d.expiry_date BETWEEN f.trade_date AND f.trade_date + 90,
             LATERAL (SELECT CASE WHEN d.strike_price = 19100 THEN 80 + extract(day FROM f.trade_date) WHEN d.option_type = 'CE' THEN 520 ELSE 500 END AS price) AS p
        WHERE NOT EXISTS (SELECT FROM fact_fno_daily old WHERE old.instrument_id = d.instrument_id);
        ANALYZE dim_instrument, fact_fno_daily""")
    full_year.execute("SELECT trade_date, daily_move::float, is_similar FROM v_similar_put WHERE daily_move IS NOT NULL")
    moves = {day: (move, similar) for day, move, similar in full_year.fetchall()}
    used = attribution.read_used_puts(full_year)
    assert [put.trade_date for put in used] == sorted(moves) and {similar for _, similar in moves.values()} == {True, False}
    full_year.execute("SELECT f.trade_date, d.expiry_date, d.strike_price::float, f.settle_price::float FROM fact_fno_daily f "
                      "JOIN dim_instrument d USING (instrument_id) WHERE d.option_type = 'PE'")
    price = {key: value for *key, value in full_year.fetchall() for key in [tuple(key)]}
    for put in used:                                                # the same put, day before and future price that the replay used
        change = price[put.trade_date, put.expiry_date, put.strike] - price[put.day_before, put.expiry_date, put.strike]
        assert change / put.nifty == pytest.approx(moves[put.trade_date][0], abs=1e-7)

    assert {(put.expiry_date.day, put.strike) for put in used} == {(25, 19_000), (11, 19_100)}

    markets = attribution.read_markets(full_year)
    market, end = markets[date.fromisoformat(LAST_DAY)], date(2025, 1, 25)
    assert market.futures[end] == price_of_future(full_year, end) and market.pairs[end] == pytest.approx(1_020 / market.futures[end])
    assert market.puts[end].index.tolist() == [market.futures[end] / 2, 19_000, 20_000]
    assert max((expiry - day).days for day, m in markets.items() for expiry in m.puts) <= 75

    profits = attribution.read_history(full_year)
    exposure = crashes.read_portfolio(full_year)[0].set_index("kind").exposure["put"]
    parts = attribution.attribute(profits, attribution.read_nifty(full_year), used, markets, exposure)
    full_year.execute("SELECT trade_date, pnl::float FROM v_portfolio_pnl")
    assert parts.groupby("trade_date").pnl.sum().to_dict() == pytest.approx(dict(full_year.fetchall()))
    full_year.execute("UPDATE portfolio_position SET as_of = '2024-06-12'")
    assert str(attribution.read_used_puts(full_year)[-1].trade_date) == "2024-06-12"


def price_of_future(cursor, expiry: date) -> float:
    cursor.execute("SELECT settle_price::float FROM fact_fno_daily JOIN dim_instrument USING (instrument_id) "
                   "WHERE instrument_type = 'FUTIDX' AND expiry_date = %s AND trade_date = %s", (expiry, LAST_DAY))
    return cursor.fetchone()[0]


def test_the_attribution_report(capsys):
    amounts = {("ABC", "share", "nifty"): -5, ("ABC", "share", "own"): 1.5, ("XYZ", "share", "own"): -2.25, ("GOLDBEES", "gold", "nifty"): -0.1,
               ("GOLDBEES", "gold", "own"): 0.35, ("NIFTY FUT", "future", "nifty"): 1.5, ("NIFTY PUT", "put", "nifty"): 0.75,
               ("NIFTY PUT", "put", "time"): -0.04, ("NIFTY PUT", "put", "volatility"): 0.5, ("NIFTY PUT", "put", "rest"): -1.25}
    parts = pd.DataFrame([(day, *key, 1e5 * size * amount) for day, size in ((FRIDAY, 1), (MONDAY, -0.5)) for key, amount in amounts.items()],
                         columns=["trade_date", "holding", "kind", "cause", "pnl"])
    nifty = pd.Series({FRIDAY: -0.0123, MONDAY: 0.02})
    attribution.show(parts, nifty, FRIDAY)
    out = capsys.readouterr().out
    rows = [line.split() for line in out.splitlines()]
    assert "on 2020-03-20? In lakh rupees. NIFTY moved -1.23%" in out
    for row in ("NIFTY moved -5.00 -0.10 1.50 0.75 -2.85", "Their own moves -0.75 0.35 -0.40", "Time passed -0.04 -0.04", "Volatility changed 0.50 0.50",
                "Not explained -1.25 -1.25", "TOTAL -5.75 0.25 1.50 -0.04 -4.04"):
        assert row.split() in rows
    assert "biggest own moves: XYZ -2.25, ABC +1.50, GOLDBEES +0.35." in out and "Over 1 lakh is not explained" in out
    assert ["NIFTY", "moved", f"{2.85 * 1.5 / 2 ** 0.5:.2f}", f"{2.85 / 4.04:.0%}"] in rows                 # both days are the same, times -0.5
    assert ["TOTAL", f"{4.04 * 1.5 / 2 ** 0.5:.2f}", "100%"] in rows
    assert "2020-03-20 -1.2% -4.04 -2.85 -0.40 -0.04 0.50 -1.25".split() in rows
    attribution.show(parts, nifty, MONDAY)
    assert "Over 1 lakh" not in capsys.readouterr().out
    with pytest.raises(SystemExit, match="no result for 2020-03-21. Was it a trading day between 2020-03-20 and 2020-03-23"):
        attribution.show(parts, nifty, date(2020, 3, 21))


# ---------- 5.5: the saved tables and 19_stress_checks.sql ----------

STRESS_CHECKS = re.search(r"\\echo '===[^\n]*\n(.*)", Path("sql/19_stress_checks.sql").read_text(encoding="utf-8"), re.DOTALL)[1]
BOOK_PLAN = [Target("ABC", "share", "Banks", Decimal(40)), Target("XYZ", "share", "IT", Decimal(20)), Target("GOLDBEES", "gold", "Gold", Decimal(30)),
             Target("NIFTY FUT", "future", "Index hedge", Decimal(-10)), Target("NIFTY PUT", "put", "Index hedge", Decimal(20))]
IN_DATABASE = CrashDay(date(2024, 3, 4), date(2024, 3, 5), "Also in the database")


def stress_verdicts(cursor) -> dict[int, tuple[int, str]]:
    """Return {check number: (found, result)}."""
    cursor.execute(STRESS_CHECKS)
    return {row[0]: (row[3], row[4]) for row in cursor.fetchall()}


def files_from_the_database(cursor, folder: Path) -> None:
    """Write NSE's files for IN_DATABASE, with the prices that the test database has."""
    for day in IN_DATABASE[:2]:
        cursor.execute("SELECT symbol, before::float, close::float FROM (SELECT symbol, trade_date, close_price AS close, lag(close_price) OVER (PARTITION BY symbol "
                       "ORDER BY trade_date) AS before FROM fact_eq_daily JOIN dim_instrument USING (instrument_id)) p WHERE trade_date = %s", (day,))
        cm_file(folder, day, {symbol: prices for symbol, *prices in cursor.fetchall()})
        cursor.execute("SELECT expiry_date, strike_price::float, settle_price::float, volume FROM fact_fno_daily JOIN dim_instrument USING (instrument_id) "
                       "WHERE trade_date = %s AND option_type IS DISTINCT FROM 'CE'", (day,))
        prices = cursor.fetchall()
        fo_file(folder, day, {end: price for end, strike, price, _ in prices if strike is None},
                {(end, strike): (price, lots) for end, strike, price, lots in prices if strike})


@pytest.fixture
def saved(full_year, tmp_path):                                                     # noqa: F811
    """full_year with a second share, and options whose prices follow a bell curve. The results are worked out and saved by the real code."""
    cursor = full_year
    create_views(cursor, "18_stress.sql")
    cursor.execute("""
        INSERT INTO dim_instrument (symbol, instrument_type, isin) VALUES ('XYZ', 'EQ', 'INE222B01011');
        INSERT INTO fact_eq_daily (trade_date, instrument_id, close_price)
        SELECT trade_date, (SELECT instrument_id FROM dim_instrument WHERE symbol = 'XYZ'), 300 + 2 * up + 3 * sin(50 * up) FROM wave;
        INSERT INTO dim_instrument (symbol, instrument_type, expiry_date, strike_price, option_type)
        SELECT 'NIFTY', 'OPTIDX', expiry_date, strike, side
        FROM dim_instrument, generate_series(16500, 23500, 500) AS strike, (VALUES ('PE'), ('CE')) AS s (side)
        WHERE instrument_type = 'FUTIDX' AND (strike, side) <> (19000, 'PE') AND (side = 'PE' OR strike BETWEEN 19500 AND 20500);
        SELECT f.trade_date, o.instrument_id, o.expiry_date - f.trade_date, o.strike_price::float, f.settle_price::float, o.option_type, w.up::float
        FROM fact_fno_daily f JOIN dim_instrument d USING (instrument_id) JOIN wave w USING (trade_date)
        JOIN dim_instrument o ON o.instrument_type = 'OPTIDX' AND o.expiry_date = d.expiry_date
        WHERE d.instrument_type = 'FUTIDX'""")
    rows = []
    for day, instrument, days_left, strike, future, side, up in cursor.fetchall():
        price = average_payout(strike, future, 0.008 * (1 + 0.1 * np.sin(5 * up)) * (days_left + 0.5) ** 0.5) + (future - strike if side == "CE" else 0)
        rows.append((day, instrument, round(float(max(price, 0.05)), 2), 500))
    cursor.execute("DELETE FROM fact_fno_daily WHERE instrument_id IN (SELECT instrument_id FROM dim_instrument WHERE instrument_type = 'OPTIDX')")
    execute_values(cursor, "INSERT INTO fact_fno_daily (trade_date, instrument_id, settle_price, close_price, volume, lot_size) VALUES %s",
                   [(day, instrument, price, price, lots, 65) for day, instrument, price, lots in rows], page_size=5000)
    cursor.execute("ANALYZE dim_instrument, fact_eq_daily, fact_fno_daily")
    as_of, quotes = portfolio.read_quotes(cursor, BOOK_PLAN)
    portfolio.replace_table(cursor, portfolio.build_positions(BOOK_PLAN, quotes, as_of))

    # One crash that is older than the database, and one day that is in it, as files.
    for day, abc, xyz, gold, future, put in [(FRIDAY, (99, 100), (50, 50), (40, 40), 10_000, 60), (MONDAY, (100, 88), (50, 46), (40, 41), 8_700, 900)]:
        cm_file(tmp_path, day, {"ABC": abc, "XYZ": xyz, "GOLDBEES": gold})
        fo_file(tmp_path, day, {APRIL: future}, {(APRIL, 9_500): (put, 500)})
    files_from_the_database(cursor, tmp_path)

    tables = save.work_out(cursor, [CRASH, IN_DATABASE], lambda day, segment: dl.local_path(day, segment, tmp_path))
    save.replace_tables(cursor, tables)
    cursor.execute("ANALYZE stress_result, greek_exposure, pnl_attribution, portfolio_position")
    return cursor, tables


def test_good_results_pass_every_check_and_saving_twice_changes_nothing(saved):
    cursor, tables = saved
    expected = {no: (0, "PASS") for no in range(1, 13)} | {13: (2, "KNOWN")}        # the 2020 put is not like ours, and the list is too short for -20%
    assert stress_verdicts(cursor) == expected
    assert save.replace_tables(cursor, tables) == {"stress_result": 10 * 5, "greek_exposure": 5, "pnl_attribution": 259 * (3 * 2 + 1 + 4)}
    assert stress_verdicts(cursor) == expected

    cursor.execute("SELECT test, crash_day, bool_or(put_estimated), sum(pnl)::float FROM stress_result GROUP BY test, crash_day, test_no ORDER BY test_no")
    rows = cursor.fetchall()
    assert [row[:3] for row in rows[:3]] == [("2020-03-23 Made up", MONDAY, True), ("2024-03-05 Also in the database", IN_DATABASE.day, False),
                                             ("NIFTY falls 5%", None, False)]
    assert [test for test, *_ in rows[2:]] == [shock.name for shock in shocks.SHOCKS]
    cursor.execute("SELECT pnl::float FROM v_portfolio_pnl WHERE trade_date = '2024-03-05'")
    assert rows[1][3] == pytest.approx(cursor.fetchone()[0], abs=1)
    cursor.execute("SELECT holding, beta FROM greek_exposure WHERE holding LIKE 'NIFTY%' ORDER BY holding")
    assert cursor.fetchall() == [("NIFTY FUT", 1), ("NIFTY PUT", None)]             # empty, not "NaN"


DAMAGES = [
    (1, "DELETE FROM stress_result WHERE test = 'NIFTY falls 5%' AND holding = 'ABC'"),
    (1, "INSERT INTO stress_result SELECT test, test_no, crash_day, as_of, nifty_move, put_estimated, 'SOLD', 0 FROM stress_result WHERE test_no = 1 AND holding = 'ABC'"),
    (2, "DELETE FROM stress_result WHERE test = 'Gold falls 10%'"),
    (2, "UPDATE stress_result SET test = 'A new shock' WHERE test = 'Gold falls 10%'"),
    (2, "DELETE FROM stress_result WHERE crash_day IS NOT NULL"),
    (3, "UPDATE stress_result SET as_of = as_of - 1 WHERE test_no = 1"),
    (3, "UPDATE greek_exposure SET as_of = as_of - 1 WHERE holding = 'ABC'"),
    (3, "UPDATE portfolio_position SET as_of = as_of - 1"),
    (4, "UPDATE stress_result SET pnl = pnl + 2 WHERE test = 'NIFTY falls 5%' AND holding = 'ABC'"),
    (4, "UPDATE stress_result SET pnl = pnl + 2 WHERE test = 'NIFTY falls 10%, volatility up 40%' AND holding = 'NIFTY PUT'"),
    (4, "UPDATE stress_result SET pnl = pnl + 2 WHERE test = 'NIFTY falls 20%' AND holding = 'NIFTY PUT'"),
    (4, "UPDATE stress_result SET pnl = pnl + 2 WHERE test = 'Banks fall 15%' AND holding = 'XYZ'"),
    (4, "UPDATE stress_result SET pnl = pnl + 2 WHERE test = 'Banks fall 15%' AND holding = 'NIFTY FUT'"),
    (4, "UPDATE stress_result SET nifty_move = nifty_move + 0.000001 WHERE test = 'Banks fall 15%'"),
    (4, "UPDATE stress_result SET put_estimated = FALSE WHERE test = 'NIFTY falls 20%'"),
    (5, "UPDATE stress_result SET pnl = pnl + 2 WHERE crash_day = '2024-03-05' AND holding = 'NIFTY PUT'"),
    (5, "UPDATE stress_result SET pnl = pnl + 2 WHERE crash_day = '2020-03-23' AND holding = 'NIFTY FUT'"),
    (5, "UPDATE stress_result SET put_estimated = TRUE WHERE crash_day = '2024-03-05'"),
    (6, "DELETE FROM greek_exposure WHERE holding = 'NIFTY PUT'"),
    (6, "INSERT INTO greek_exposure SELECT 'SOLD', as_of, beta, delta, gamma, vega, theta FROM greek_exposure WHERE holding = 'ABC'"),
    (7, "UPDATE greek_exposure SET beta = beta + 0.0001 WHERE holding = 'GOLDBEES'"),
    (7, "UPDATE greek_exposure SET beta = 0 WHERE holding = 'NIFTY PUT'"),
    (7, "UPDATE greek_exposure SET delta = delta + 2 WHERE holding = 'XYZ'"),
    (7, "UPDATE greek_exposure SET delta = delta + 2 WHERE holding = 'NIFTY PUT'"),
    (7, "UPDATE greek_exposure SET gamma = gamma + 2 WHERE holding = 'NIFTY PUT'"),
    (7, "UPDATE greek_exposure SET vega = vega + 2 WHERE holding = 'ABC'"),
    (7, "UPDATE greek_exposure SET theta = theta - 2 WHERE holding = 'NIFTY PUT'"),
    (8, "DELETE FROM pnl_attribution WHERE trade_date = '2024-03-05' AND cause = 'time'"),
    (8, "DELETE FROM pnl_attribution WHERE trade_date = '2024-03-05'"),
    (8, "INSERT INTO pnl_attribution VALUES ('2024-03-05', 'ABC', 'rest', 0)"),
    (9, "UPDATE pnl_attribution SET pnl = pnl + 2 WHERE trade_date = '2024-03-05' AND holding = 'NIFTY PUT' AND cause = 'time'"),
    (10, "UPDATE pnl_attribution SET pnl = pnl + CASE cause WHEN 'own' THEN 2 ELSE -2 END WHERE trade_date = '2024-03-05' AND holding = 'ABC'"),
    (11, "UPDATE pnl_attribution SET pnl = CASE cause WHEN 'rest' THEN -100001 ELSE pnl END WHERE trade_date = '2024-03-05'"),
]


def test_each_kind_of_bad_result_is_caught(saved):
    cursor, _ = saved
    for check, damage in DAMAGES:
        cursor.execute("SAVEPOINT good")
        cursor.execute(damage)
        assert cursor.rowcount > 0, damage
        assert stress_verdicts(cursor)[check][1] == "FAIL", damage
        cursor.execute("ROLLBACK TO good")


def test_a_wrong_price_of_a_put_that_hardly_traded_is_a_known_limit(saved):
    cursor, _ = saved
    cursor.execute("SELECT trade_date FROM v_similar_put WHERE NOT is_similar AND trade_date > '2024-02-01' ORDER BY trade_date LIMIT 1")
    for day in (date(2024, 3, 5), cursor.fetchone()[0]):                            # a day with a similar put, and one with the usual put
        cursor.execute("UPDATE pnl_attribution SET pnl = 100001 WHERE trade_date = %s AND cause = 'rest'", (day,))
    result = stress_verdicts(cursor)
    assert (result[11], result[12]) == ((2, "FAIL"), (2, "KNOWN"))
    cursor.execute("UPDATE fact_fno_daily SET volume = 99 WHERE trade_date = '2024-03-04'")         # it traded little the day before
    assert stress_verdicts(cursor)[11] == (1, "FAIL")
    cursor.execute("UPDATE fact_fno_daily SET volume = 99 WHERE trade_date = %s", (day,))           # or on the day itself
    result = stress_verdicts(cursor)
    assert (result[11], result[12]) == ((0, "PASS"), (2, "KNOWN"))


def save_again(cursor, folder: Path) -> dict[str, pd.DataFrame]:
    tables = save.work_out(cursor, [CRASH, IN_DATABASE], lambda day, segment: dl.local_path(day, segment, folder))
    save.replace_tables(cursor, tables)
    return tables


def test_a_day_without_a_traded_put_below_ours(saved, tmp_path):
    """24 February 2022, 20 January, 9 March and 13 March 2026: nothing to read for a rise of 1%, so the program stopped."""
    cursor, tables = saved
    right = tables["greek_exposure"].set_index("holding").loc["NIFTY PUT"]
    cursor.execute("""UPDATE fact_fno_daily SET volume = 99 WHERE trade_date = (SELECT max(as_of) FROM portfolio_position) AND instrument_id IN (
                      SELECT instrument_id FROM dim_instrument WHERE option_type = 'PE' AND strike_price < (
                          SELECT strike_price FROM portfolio_position JOIN dim_instrument USING (instrument_id) WHERE kind = 'put'))""")
    assert cursor.rowcount > 0
    now = save_again(cursor, tmp_path)["greek_exposure"].set_index("holding").loc["NIFTY PUT"]
    for greek in ("delta", "theta"):
        assert now[greek] == pytest.approx(right[greek], rel=0.1)
    assert now.vega == right.vega                                                   # read from strikes above ours
    assert "FAIL" not in {result for _, result in stress_verdicts(cursor).values()}         # file 19 reads its own price list


def test_a_crash_without_a_put_like_ours_is_not_a_mistake(saved, tmp_path):
    """Then crashes.py takes the least different put and the replay takes the usual one. Both are estimates, and they differ."""
    cursor, _ = saved
    cursor.execute("""UPDATE fact_fno_daily SET volume = 0 WHERE trade_date = %s AND instrument_id IN (
                      SELECT d.instrument_id FROM dim_instrument d JOIN v_similar_put s ON d.expiry_date = s.expiry_date
                           AND abs(d.strike_price - s.strike_price) <= 500          -- the similar one and its two neighbours
                      WHERE s.trade_date = %s AND d.option_type = 'PE')""", IN_DATABASE[:2])
    assert cursor.rowcount == 3
    files_from_the_database(cursor, tmp_path)
    save_again(cursor, tmp_path)
    cursor.execute("""SELECT s.put_estimated, r.is_similar, abs(s.pnl - r.pnl) > 1 FROM stress_result s
                      JOIN v_position_pnl r ON (r.trade_date, r.holding) = (s.crash_day, s.holding) WHERE r.kind = 'put'""")
    assert cursor.fetchall() == [(True, False, True)]
    result = stress_verdicts(cursor)
    assert (result[5], result[13]) == ((0, "PASS"), (3, "KNOWN"))                   # not hidden: it counts as one more estimate
    for damage in ("SET pnl = pnl + 2 WHERE holding = 'ABC' AND", "SET put_estimated = FALSE WHERE"):      # the rest is still compared
        cursor.execute("SAVEPOINT good")
        cursor.execute(f"UPDATE stress_result {damage} crash_day = '2024-03-05'")
        assert stress_verdicts(cursor)[5][1] == "FAIL"
        cursor.execute("ROLLBACK TO good")


@pytest.mark.parametrize("damage", ["volume = 99", "close_price = settle_price - 150"], ids=["hardly traded", "not the last trade"])
def test_a_strike_whose_price_cant_be_trusted_changes_nothing(saved, tmp_path, damage):
    """On 24 December 2026 NSE listed the 26,600 put, with 47 lots, 155 points above the 26,500 one. At most 100 is possible."""
    cursor, _ = saved
    strike = "instrument_id IN (SELECT instrument_id FROM dim_instrument WHERE strike_price = 21000 AND option_type = 'PE')"     # read after a 10% fall

    cursor.execute(f"UPDATE fact_fno_daily SET {damage}, settle_price = settle_price + 150 WHERE {strike}")
    with_wrong_price, verdicts = save_again(cursor, tmp_path), stress_verdicts(cursor)
    cursor.execute(f"DELETE FROM fact_fno_daily WHERE {strike}")
    for name, without_it in save_again(cursor, tmp_path).items():
        pd.testing.assert_frame_equal(with_wrong_price[name], without_it)
    assert verdicts == stress_verdicts(cursor)                                      # file 19 reads its own price list
    assert "FAIL" not in {result for _, result in verdicts.values()}


def test_empty_tables_are_noticed(full_year):                                       # noqa: F811
    create_views(full_year, "18_stress.sql")
    result = stress_verdicts(full_year)
    assert {no for no, (_, verdict) in result.items() if verdict == "FAIL"} == {2, 6, 8}


def test_the_summary_of_what_will_be_saved(capsys):
    stress = pd.DataFrame({"test": ["Crash", "Crash", "Shock"], "put_estimated": [True, True, False], "pnl": [-3e5, 1e5, 5e5]})
    greek = pd.DataFrame({"as_of": [FRIDAY] * 2, "delta": [6e5, 1e5], "gamma": [0, 1e4], "vega": [0, 2e4], "theta": [0, -3e3]})
    causes = pd.DataFrame({"trade_date": [FRIDAY, MONDAY, MONDAY], "pnl": [1e5, 2e5, -3.5e5]})
    save.show({"stress_result": stress, "greek_exposure": greek, "pnl_attribution": causes})
    out = capsys.readouterr().out
    rows = [line.split() for line in out.splitlines()]
    assert "Crash -2.00 the put is an estimate".split() in rows and ["Shock", "5.00"] in rows
    assert "delta 7.00, gamma 0.10, vega 0.20, theta -0.03" in out
    assert "2 days split by cause, 2020-03-20 to 2020-03-23. The newest: -1.50" in out
