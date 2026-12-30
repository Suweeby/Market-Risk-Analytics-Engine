"""Do the stress tests (Module 5) give the right rupees? Checked on tiny made-up NSE files. No internet needed.

Run from the project root:  python -m pytest tests/test_stress.py
"""
import zipfile
from datetime import date
from pathlib import Path

import pandas as pd
import pytest
import requests

from src.ingest import download as dl
from src.stress import crashes
from src.stress.crashes import CrashDay, HeldPut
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
