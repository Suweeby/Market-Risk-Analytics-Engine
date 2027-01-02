"""Does the risk engine (Module 3) give the right answers? Checked on tiny made-up markets.

Run from the project root:  python -m pytest tests/test_risk.py
"""
import re
from contextlib import nullcontext
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from src.ingest import actions
from src.risk import daily_var, drivers, history, portfolio, var, volatility
from src.risk.portfolio import Position, Quote, Target
from test_actions import HEADER, write_prices, write_report
from test_analytics import break_view, create_views


# ---------- 11_nifty_put.sql ----------

@pytest.fixture
def nifty_put(cursor):
    """Add NIFTY contracts and read v_nifty_put back by day.

    futures: {expiry: {day: price}}
    puts:    {(expiry, strike): {day: price}}, or (price, volume) for a put that didn't trade
    """
    create_views(cursor, "06_nifty_future.sql")
    create_views(cursor, "11_nifty_put.sql")

    def new_contract(*details) -> int:
        cursor.execute("INSERT INTO dim_instrument (symbol, instrument_type, expiry_date, strike_price, option_type) "
                       "VALUES ('NIFTY', %s, %s, %s, %s) RETURNING instrument_id", details)
        return cursor.fetchone()[0]

    def add(futures: dict, puts: dict, option_type: str = "PE") -> dict[str, dict]:
        # NSE lists next month's future every day; its expiry date is the monthly one.
        futures, last = {e: dict(p) for e, p in futures.items()}, {}
        for (expiry, _), prices in puts.items():
            for day in prices:
                last[day, expiry[:7]] = max(expiry, last.get((day, expiry[:7]), ""))
        for (day, month), expiry in last.items():
            if not any(e[:7] == month and day in p for e, p in futures.items()):
                futures.setdefault(expiry, {})[day] = 20000

        contracts = [(new_contract("FUTIDX", expiry, None, None), prices) for expiry, prices in futures.items()]
        contracts += [(new_contract("OPTIDX", expiry, strike, option_type), prices)
                      for (expiry, strike), prices in puts.items()]
        for instrument_id, prices in contracts:
            for day, value in prices.items():
                price, volume = value if isinstance(value, tuple) else (value, 10)
                cursor.execute("INSERT INTO fact_fno_daily (trade_date, instrument_id, settle_price, volume) "
                               "VALUES (%s, %s, %s, %s)", (day, instrument_id, price, volume))
        cursor.execute("SELECT * FROM v_nifty_put ORDER BY trade_date")
        names = [column[0] for column in cursor.description]
        return {str(row[0]): dict(zip(names, row)) for row in cursor.fetchall()}

    return add


MONDAY, TUESDAY, WEDNESDAY = "2025-01-06", "2025-01-07", "2025-01-08"
JANUARY, FEBRUARY = "2025-01-30", "2025-02-27"
FALLING = {JANUARY: {MONDAY: 20000, TUESDAY: 19000}}        # NIFTY falls 5%, so the 95% strike goes from 19000 to 18100


def test_it_picks_next_months_put_nearest_to_95_percent(nifty_put):
    day = nifty_put(FALLING, {(FEBRUARY, 18900): {MONDAY: 90}, (FEBRUARY, 19000): {MONDAY: 100},
                              (FEBRUARY, 19100): {MONDAY: 110}, (JANUARY, 19000): {MONDAY: 50}})[MONDAY]
    assert (str(day["expiry_date"]), day["strike_price"], day["settle_price"]) == (FEBRUARY, 19000, 100)
    assert day["daily_move"] is None        # nothing was held before the first day


def test_the_same_put_is_compared_even_when_another_is_chosen_next(nifty_put):
    day = nifty_put(FALLING, {(FEBRUARY, 19000): {MONDAY: 100, TUESDAY: 500},
                              (FEBRUARY, 18100): {MONDAY: 20, TUESDAY: 120}})[TUESDAY]
    assert day["strike_price"] == 18100                                         # today's choice
    assert (day["held_strike"], day["held_before"], day["held_now"]) == (19000, 100, 500)
    assert float(day["daily_move"]) == pytest.approx((500 - 100) / 20000)       # not 120 against 100


def test_the_change_of_month_is_not_a_profit(nifty_put):
    march, before_expiry, expiry = "2025-03-27", "2025-01-29", JANUARY
    futures = {JANUARY: {before_expiry: 20000}, FEBRUARY: {before_expiry: 20000, expiry: 20000}}
    days = nifty_put(futures, {(FEBRUARY, 19000): {before_expiry: 100, expiry: 98},
                               (march, 19000): {before_expiry: 200, expiry: 198}})
    assert str(days[expiry]["expiry_date"]) == march
    assert float(days[expiry]["daily_move"]) == pytest.approx(-2 / 20000)       # not 198 against 100


@pytest.mark.parametrize("strike, price", [
    (18950, 95),                # an in-between strike: thinly traded, sometimes mispriced by NSE
    (19000, (100, 0)),          # didn't trade today
    (19000, (None, 10)),        # no settlement price
])
def test_unreliable_puts_are_never_chosen(nifty_put, strike, price):
    futures = {JANUARY: {MONDAY: 19950 if strike == 18950 else 20000}}
    day = nifty_put(futures, {(FEBRUARY, strike): {MONDAY: price}, (FEBRUARY, 18800): {MONDAY: 80}})[MONDAY]
    assert day["strike_price"] == 18800


def test_a_weekly_put_in_the_same_month_is_ignored(nifty_put):
    day = nifty_put(FALLING, {("2025-02-06", 19000): {MONDAY: 60}, (FEBRUARY, 18800): {MONDAY: 80}})[MONDAY]
    assert (str(day["expiry_date"]), day["strike_price"]) == (FEBRUARY, 18800)


def test_a_weekly_put_that_expires_after_the_monthly_one_is_ignored(nifty_put):
    futures = {JANUARY: {MONDAY: 20000}, FEBRUARY: {MONDAY: 20000}}
    day = nifty_put(futures, {(FEBRUARY, 18800): {MONDAY: 80}, ("2025-02-28", 19000): {MONDAY: 60}})[MONDAY]
    assert (str(day["expiry_date"]), day["strike_price"]) == (FEBRUARY, 18800)


def test_a_moved_expiry_date_is_still_the_same_put(nifty_put):
    day = nifty_put(FALLING, {("2025-02-27", 19000): {MONDAY: 100}, ("2025-02-25", 19000): {TUESDAY: 500}})[TUESDAY]
    assert float(day["daily_move"]) == pytest.approx(400 / 20000)


def test_a_missing_price_leaves_the_move_empty(nifty_put):
    futures = {JANUARY: {MONDAY: 20000, TUESDAY: 20000, WEDNESDAY: 20000}}
    days = nifty_put(futures, {(FEBRUARY, 19000): {MONDAY: 100}, (FEBRUARY, 19100): {TUESDAY: 110, WEDNESDAY: 121}})
    assert days[TUESDAY]["daily_move"] is None                                  # never 0
    assert float(days[WEDNESDAY]["daily_move"]) == pytest.approx(11 / 20000)    # and it recovers the next day


def test_calls_are_ignored(nifty_put):
    days = nifty_put(FALLING, {(FEBRUARY, 19000): {MONDAY: 100}}, option_type="CE")
    assert days[MONDAY]["strike_price"] is None         # the day is still listed, with nothing chosen


# ---------- 12_portfolio.sql and src/risk/portfolio.py ----------

DAY = date(2025, 1, 6)
PLAN = [Target("ABC", "share", "Banks", Decimal(60)), Target("GOLDBEES", "gold", "Gold", Decimal(30)),
        Target("NIFTY FUT", "future", "Index hedge", Decimal(-2)), Target("NIFTY PUT", "put", "Index hedge", Decimal(3))]
QUOTES = {"ABC": Quote(1, Decimal("700.50"), Decimal("700.50"), None),
          "GOLDBEES": Quote(2, Decimal(100), Decimal(100), None),
          "NIFTY FUT": Quote(3, Decimal(20000), Decimal(20000), 50),
          "NIFTY PUT": Quote(4, Decimal(100), Decimal(20000), 50)}


def positions_by_name(**changes) -> dict[str, portfolio.Position]:
    details = dict(plan=PLAN, quotes=QUOTES, as_of=DAY, capital=Decimal(1_000_000)) | changes
    return {p.holding: p for p in portfolio.build_positions(**details)}


def test_shares_are_whole_and_never_cost_more_than_planned():
    share = positions_by_name()["ABC"]
    assert share.quantity == 856                                # 600,000 / 700.50 = 856.5
    assert share.value == share.exposure == Decimal("599628.00")


def test_a_sold_future_is_worth_nothing_but_gains_when_nifty_falls():
    future = positions_by_name()["NIFTY FUT"]
    assert (future.quantity, future.value) == (-100, 0)         # 2 lots of 50, sold
    assert future.exposure * Decimal("-0.01") == 20_000         # NIFTY falls 200 points x 100 units


def test_a_puts_exposure_turns_its_daily_move_into_rupees():
    put = positions_by_name()["NIFTY PUT"]
    assert (put.quantity, put.value) == (150, 15_000)           # what we paid
    daily_move = Decimal(400) / 20000                           # v_nifty_put: the put went from 100 to 500
    assert put.exposure * daily_move == 150 * 400


def test_everything_adds_up_to_the_capital():
    positions = positions_by_name()
    assert sum(p.value for p in positions.values()) == 1_000_000
    assert positions["CASH"].value == 1_000_000 - Decimal("599628.00") - 300_000 - 15_000
    assert positions["CASH"].exposure == 0


@pytest.mark.parametrize("changes, message", [
    (dict(quotes={k: v for k, v in QUOTES.items() if k != "ABC"}), "ABC has no price"),
    (dict(quotes=QUOTES | {"NIFTY FUT": Quote(3, Decimal(20000), Decimal(20000), None)}), "no lot size"),
    (dict(plan=PLAN + [Target("NIFTY PUT", "put", "Index hedge", Decimal(100))]), "more than"),
])
def test_an_impossible_portfolio_is_refused(changes, message):
    with pytest.raises(ValueError, match=message):
        positions_by_name(**changes)


@pytest.mark.parametrize("lines, message", [
    (["ABC,share,Banks,60", "XYZ,share,IT,41"], "more than 100"),
    (["ABC,share,Banks,10", "ABC,share,Banks,10"], "Listed twice"),
    (["ABC,shares,Banks,10"], "unknown kind"),
    (["ABC,share,Banks,-5"], "above 0"),
    (["NIFTY FUT,future,Index hedge,1.5"], "whole number"),
])
def test_a_plan_with_a_mistake_is_refused(tmp_path, lines, message):
    path = tmp_path / "plan.csv"
    path.write_text("\n".join(["holding,kind,sector,target", *lines]), encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        portfolio.read_plan(path)


def test_the_real_plan_is_the_one_agreed():
    plan = portfolio.read_plan()
    assert sum(t.target for t in plan if t.kind == "share") == 85
    assert {t.holding: t.target for t in plan if t.kind != "share"} == {"GOLDBEES": 10, "NIFTY FUT": -10, "NIFTY PUT": 20}


def test_prices_come_from_the_newest_day_and_saving_twice_changes_nothing(cursor, nifty_put):
    for name in ("05_security_links.sql", "12_portfolio.sql"):
        create_views(cursor, name)
    nifty_put(FALLING, {(FEBRUARY, 19000): {MONDAY: 100}, (FEBRUARY, 18100): {TUESDAY: 120}})
    # In January 2025 NSE's lots really were 25 for the future and 75 for next month's put.
    cursor.execute("""UPDATE fact_fno_daily f
                      SET lot_size = CASE WHEN f.trade_date = %s THEN 50 WHEN d.instrument_type = 'FUTIDX' THEN 25 ELSE 75 END
                      FROM dim_instrument d WHERE d.instrument_id = f.instrument_id""", (MONDAY,))
    for symbol, isin, closes in [("OLD", "INE222A01011", {MONDAY: 10}), ("ABC", "INE222A01011", {TUESDAY: 700.50}),  # renamed
                                 ("GOLDBEES", "INF204KB17I5", {MONDAY: 90, TUESDAY: 100})]:
        cursor.execute("INSERT INTO dim_instrument (symbol, instrument_type, isin) VALUES (%s, 'EQ', %s) "
                       "RETURNING instrument_id", (symbol, isin))
        instrument_id = cursor.fetchone()[0]
        for day, close in closes.items():
            cursor.execute("INSERT INTO fact_eq_daily (trade_date, instrument_id, close_price) VALUES (%s, %s, %s)",
                           (day, instrument_id, close))

    as_of, quotes = portfolio.read_quotes(cursor, PLAN)
    assert str(as_of) == TUESDAY
    assert {name: (q.price, q.moves_with, q.lot_size) for name, q in quotes.items()} == {
        "ABC": (Decimal("700.50"), Decimal("700.50"), None), "GOLDBEES": (100, 100, None),
        "NIFTY FUT": (19000, 19000, 25), "NIFTY PUT": (120, 19000, 75)}

    positions = portfolio.build_positions(PLAN, quotes, as_of)
    assert portfolio.replace_table(cursor, positions) == portfolio.replace_table(cursor, positions) == 5
    cursor.execute("SELECT sum(value), count(*) FILTER (WHERE instrument_id IS NULL) FROM portfolio_position")
    assert cursor.fetchone() == (portfolio.CAPITAL, 1)


def test_the_portfolio_is_not_saved_before_the_newest_splits_and_bonuses(cursor, monkeypatch, tmp_path, capsys):
    """A 1:1 bonus that is missing looks like a 50% crash in every number that follows."""
    for name in ("05_security_links.sql", "07_adjusted_prices.sql", "12_portfolio.sql"):
        create_views(cursor, name)
    cursor.execute("INSERT INTO dim_instrument (symbol, instrument_type, isin) VALUES ('ABC', 'EQ', 'INE222A01011') RETURNING instrument_id")
    instrument_id = cursor.fetchone()[0]                        # one is enough: this test is not about prices
    quotes = {name: quote._replace(instrument_id=instrument_id) for name, quote in QUOTES.items()}
    connection = SimpleNamespace(cursor=lambda: nullcontext(cursor), commit=lambda: None, close=lambda: None)
    monkeypatch.setattr(portfolio, "get_engine", lambda: SimpleNamespace(raw_connection=lambda: connection))
    monkeypatch.setattr(portfolio, "read_plan", lambda: PLAN)
    monkeypatch.setattr(portfolio, "read_quotes", lambda cursor, plan: (date(2025, 1, 7), quotes))
    monkeypatch.setattr("sys.argv", ["portfolio", "--load"])
    monkeypatch.chdir(tmp_path)                                 # data/raw/pr is looked up from here

    def saved_rows() -> int:
        cursor.execute("SELECT count(*) FROM portfolio_position")
        return cursor.fetchone()[0]

    reports = tmp_path / "data" / "raw" / "pr"
    write_report(reports, date(2025, 1, 6), HEADER, "EQ,ABC,A Name,,,,07/01/2025,,,BONUS 1:1")
    with pytest.raises(SystemExit, match="2025-01-06.*2025-01-07.*download_actions"):       # Tuesday's prices, Monday's report
        portfolio.main()
    assert saved_rows() == 0

    write_report(reports, date(2025, 1, 7), HEADER)                                         # an empty list, as on 10 Jan 2022
    with pytest.raises(SystemExit, match="ABC 2025-01-07.*actions --load"):                 # downloaded, but not in the table
        portfolio.main()
    assert saved_rows() == 0

    actions.replace_table(cursor, actions.read_all())
    portfolio.main()
    assert saved_rows() == len(PLAN) + 1                                                    # and the cash

    cursor.execute("DELETE FROM portfolio_position")
    write_prices(reports.parent, date(2025, 1, 3), "ABC,EQ,100,100")                        # an older trading day without a report
    with pytest.raises(SystemExit, match="2025-01-03.*download_actions.*--force"):
        portfolio.main()
    assert saved_rows() == 0
    monkeypatch.setattr("sys.argv", ["portfolio", "--load", "--force"])
    portfolio.main()
    assert saved_rows() == len(PLAN) + 1


# ---------- 13_portfolio_pnl.sql and src/risk/history.py ----------

THREE_DAYS = {JANUARY: {MONDAY: 20000, TUESDAY: 19000, WEDNESDAY: 19000}}
TWO_PUTS = {(FEBRUARY, 19000): {MONDAY: 100, TUESDAY: 500}, (FEBRUARY, 18100): {TUESDAY: 120, WEDNESDAY: 100}}


@pytest.fixture
def replay(cursor, nifty_put):
    """Replay a small portfolio (exposures 1000, 500, -2000 and 3000) and return the cursor.

    share:   {day: close} for ABC. Leave a day out and ABC didn't trade that day.
    futures: {expiry: {day: price}}
    """
    for name in ("05_security_links.sql", "07_adjusted_prices.sql", "08_daily_returns.sql", "12_portfolio.sql", "13_portfolio_pnl.sql"):
        create_views(cursor, name)

    def add(share: dict, as_of: str = WEDNESDAY, futures: dict = THREE_DAYS):
        nifty_put(futures, TWO_PUTS)
        for symbol, isin, closes in [("ABC", "INE111A01011", share), ("OTHER", "INE333A01011", {MONDAY: 10, TUESDAY: 99}),
                                     ("GOLDBEES", "INF204KB17I5", {MONDAY: 50, TUESDAY: 51, WEDNESDAY: 51})]:
            cursor.execute("INSERT INTO dim_instrument (symbol, instrument_type, isin) VALUES (%s, 'EQ', %s) "
                           "RETURNING instrument_id", (symbol, isin))
            instrument_id = cursor.fetchone()[0]
            for day, close in closes.items():
                cursor.execute("INSERT INTO fact_eq_daily (trade_date, instrument_id, close_price) VALUES (%s, %s, %s)",
                               (day, instrument_id, close))
        cursor.execute("UPDATE dim_date SET is_trading_day = TRUE WHERE trade_date IN (%s, %s, %s)", (MONDAY, TUESDAY, WEDNESDAY))
        held = [("ABC", "share", 1000), ("GOLDBEES", "gold", 500), ("NIFTY FUT", "future", -2000), ("NIFTY PUT", "put", 3000)]
        rows = [portfolio.Position(name, kind, kind, as_of, instrument_id, 1, 1, 0, exposure) for name, kind, exposure in held]
        portfolio.replace_table(cursor, rows + [portfolio.Position("CASH", "cash", "Cash", as_of, None, None, None, 100, 0)])
        return cursor

    return add


def day_totals(cursor) -> dict[str, dict]:
    cursor.execute("SELECT * FROM v_portfolio_pnl ORDER BY trade_date")
    names = [column[0] for column in cursor.description]
    return {str(row[0]): dict(zip(names, row)) for row in cursor.fetchall()}


ABC = {MONDAY: 100, TUESDAY: 90, WEDNESDAY: 99}


def test_profit_is_exposure_times_the_days_move(replay):
    days = day_totals(replay(ABC))
    assert list(days) == [TUESDAY, WEDNESDAY]                   # Monday has no day before it
    tuesday = days[TUESDAY]
    assert tuesday["shares_pnl"] == -100                        # 1000 x -10%
    assert tuesday["gold_pnl"] == 10                            # 500 x +2%
    assert tuesday["future_pnl"] == 100                         # sold, and NIFTY fell 5%
    assert tuesday["put_pnl"] == 60                             # 3000 x (500 - 100) / 20000
    assert tuesday["pnl"] == -100 + 10 + 100 + 60


def test_each_day_starts_from_the_same_exposure(replay):
    # ABC fell to 90 and then rose 10%. That is +10% of 1000, not of the 900 left after Tuesday.
    assert day_totals(replay(ABC))[WEDNESDAY]["shares_pnl"] == 100


def test_the_switch_to_the_next_future_is_not_a_profit(replay):
    # The January future expires on Wednesday, so the replay moves to February's, which costs 1000 more.
    futures = {WEDNESDAY: {MONDAY: 20000, TUESDAY: 19000, WEDNESDAY: 18000},
               FEBRUARY: {MONDAY: 21000, TUESDAY: 20000, WEDNESDAY: 19000}}
    days = day_totals(replay(ABC, futures=futures))
    assert days[TUESDAY]["future_pnl"] == 100           # January's: 20000 to 19000, and we sold 2000 of it
    assert days[WEDNESDAY]["future_pnl"] == 100         # February's: 20000 to 19000, not 19000 (January's) to 19000


def test_a_position_without_a_move_empties_the_total(replay):
    cursor = replay({MONDAY: 100, TUESDAY: 90})
    wednesday = day_totals(cursor)[WEDNESDAY]
    assert (wednesday["pnl"], wednesday["positions_without_move"]) == (None, 1)
    with pytest.raises(ValueError, match=f"Moves missing: 1, for example ABC on {WEDNESDAY}"):
        history.read_history(cursor)


def test_days_after_the_portfolio_was_priced_are_left_out(replay):
    assert list(day_totals(replay(ABC, as_of=TUESDAY))) == [TUESDAY]


def test_python_reads_the_same_totals(replay):
    cursor = replay(ABC)
    rows = history.read_history(cursor)
    totals = [float(day["pnl"]) for day in day_totals(cursor).values()]
    assert set(rows.holding) == {"ABC", "GOLDBEES", "NIFTY FUT", "NIFTY PUT"}       # no cash, no OTHER
    for column in ("holding", "kind", "sector"):
        assert history.daily_table(rows, column).sum(axis=1).tolist() == pytest.approx(totals)


def test_the_printed_total_adds_up_all_four_kinds(capsys):
    lakhs = {MONDAY: {"share": -5, "gold": 1, "future": 2, "put": 0.5}, TUESDAY: {"share": 4, "gold": 1, "future": -2, "put": -0.5}}
    history.show(pd.DataFrame([(day, kind, kind, kind, amount * history.LAKH) for day, kinds in lakhs.items()
                               for kind, amount in kinds.items()], columns=["trade_date", "holding", "kind", "sector", "pnl"]))
    printed = capsys.readouterr().out

    def numbers_after(label: str) -> list[float]:
        return [float(number) for number in re.search(rf"^{label} +(.+)$", printed, re.MULTILINE)[1].split()]

    for day, kinds in lakhs.items():
        assert numbers_after(day) == [sum(kinds.values()), *kinds.values()]     # total, shares, gold, future, put
    assert numbers_after("Worst day") == [-1.5, -4]                             # with hedges, without hedges
    assert numbers_after("Best day") == [2.5, 5]


def test_an_empty_portfolio_is_explained(replay):
    cursor = replay(ABC)
    cursor.execute("DELETE FROM portfolio_position")
    with pytest.raises(SystemExit, match="src.risk.portfolio --load"):
        history.read_history(cursor)


# ---------- v_similar_put, in 13_portfolio_pnl.sql ----------

WEEKLY = "2025-02-06"


@pytest.fixture
def similar_put(cursor, nifty_put):
    """Hold the January 19000 put, priced on Wednesday: 22 days left, 95% of its future. Read v_similar_put back by day."""
    for name in ("05_security_links.sql", "07_adjusted_prices.sql", "08_daily_returns.sql", "12_portfolio.sql", "13_portfolio_pnl.sql"):
        create_views(cursor, name)

    def add(puts: dict, futures: dict | None = None) -> dict[str, dict]:
        level = {MONDAY: 20000, TUESDAY: 20000, WEDNESDAY: 20000}
        usual = {(FEBRUARY, 19000): {MONDAY: 200, TUESDAY: 300, WEDNESDAY: 300}}        # what v_nifty_put picks: +100
        ours = {(JANUARY, 19000): {WEDNESDAY: 50}}
        for contract, prices in puts.items():
            ours[contract] = ours.get(contract, {}) | prices
        nifty_put(futures or {JANUARY: level, FEBRUARY: level}, usual | ours)
        cursor.execute("SELECT instrument_id FROM dim_instrument WHERE instrument_type = 'OPTIDX' AND expiry_date = %s "
                       "AND strike_price = 19000", (JANUARY,))
        portfolio.replace_table(cursor, [Position("NIFTY PUT", "put", "Index hedge", WEDNESDAY, cursor.fetchone()[0], 1, 50, 50, 20000)])
        cursor.execute("SELECT * FROM v_similar_put ORDER BY trade_date")
        names = [column[0] for column in cursor.description]
        return {str(row[0]): dict(zip(names, row)) for row in cursor.fetchall()}

    return add


def test_a_put_like_ours_is_replayed_instead_of_the_usual_one(similar_put):
    day = similar_put({(JANUARY, 19000): {MONDAY: 60, TUESDAY: 90}})[TUESDAY]
    assert (day["is_similar"], str(day["expiry_date"]), day["days_left"]) == (True, JANUARY, 24)
    assert (day["held_before"], day["held_now"]) == (60, 90)
    assert float(day["daily_move"]) == pytest.approx(30 / 20000)        # not the usual put's 100


def test_the_nearest_number_of_days_wins_then_the_nearest_strike(similar_put):
    day = similar_put({(JANUARY, 18900): {MONDAY: 55, TUESDAY: 56}, (JANUARY, 19100): {MONDAY: 70, TUESDAY: 72},
                       (JANUARY, 19000): {MONDAY: 60, TUESDAY: 90}, ("2025-01-23", 19000): {MONDAY: 30, TUESDAY: 31}})[TUESDAY]
    assert (str(day["expiry_date"]), day["strike_price"]) == (JANUARY, 19000)       # 24 days beats 17; ours has 22


def test_a_weekly_put_is_measured_against_the_price_between_two_futures(similar_put):
    # The put expires a quarter of the way from the January future (20000) to the February one (20800), so NIFTY is worth
    # 20200 on that date. 95% of it is 19190: strike 19200, not 19000 (95% of January's) or 19800 (95% of February's).
    futures = {JANUARY: {MONDAY: 20000, TUESDAY: 20000, WEDNESDAY: 20000}, FEBRUARY: {MONDAY: 20800, TUESDAY: 20800, WEDNESDAY: 20800}}
    day = similar_put({(WEEKLY, strike): {TUESDAY: 80, WEDNESDAY: 85} for strike in (19000, 19200, 19800)}, futures)[WEDNESDAY]
    assert (day["is_similar"], str(day["expiry_date"]), day["strike_price"]) == (True, WEEKLY, 19200)


@pytest.mark.parametrize("contract, prices", [
    ((JANUARY, 18700), {MONDAY: 60, TUESDAY: 90}),              # 93.5%: more than 1% away from 95%
    ((JANUARY, 19050), {MONDAY: 60, TUESDAY: 90}),              # an in-between strike
    ((WEEKLY, 19000), {MONDAY: 60, TUESDAY: 90}),               # 31 days left: more than 8 away from 22
    ((JANUARY, 19000), {MONDAY: (60, 0), TUESDAY: 90}),         # didn't trade on Monday
    ((JANUARY, 19000), {MONDAY: 60}),                           # no price on Tuesday
])
def test_without_a_put_like_ours_the_usual_one_is_used_and_marked(similar_put, contract, prices):
    day = similar_put({contract: prices})[TUESDAY]
    assert (day["is_similar"], day["strike_price"]) == (False, None)
    assert float(day["daily_move"]) == pytest.approx(100 / 20000)


def test_the_replay_uses_the_similar_put_and_carries_the_mark(similar_put, cursor):
    similar_put({(JANUARY, 19000): {MONDAY: 60, TUESDAY: 90, WEDNESDAY: (50, 0)}})
    cursor.execute("UPDATE dim_date SET is_trading_day = TRUE WHERE trade_date IN (%s, %s, %s)", (MONDAY, TUESDAY, WEDNESDAY))
    rows = history.read_history(cursor)
    assert rows.pnl.tolist() == [30, -40]               # exposure 20000: one unit of the put, 60 to 90 to 50
    assert rows.is_similar.tolist() == [True, True]


# ---------- src/risk/var.py ----------

LADDER = pd.Series(range(-50, 51))      # 101 days: one lost 50, one lost 49, ... one gained 50


def test_historical_var_is_read_off_the_sorted_days():
    assert var.historical_var(LADDER, 0.95) == pytest.approx(45)        # 5 of the 101 days lost more
    assert var.historical_var(LADDER, 0.99) == pytest.approx(49)
    assert var.historical_es(LADDER, 0.975) == pytest.approx(49.5)      # the worst 2.5% are two days: 50 and 49


def test_a_worse_worst_day_moves_es_but_not_var():
    crash = LADDER.replace(-50, -500)
    assert var.historical_var(crash, 0.99) == var.historical_var(LADDER, 0.99)
    assert var.historical_es(crash, 0.975) == pytest.approx((500 + 49) / 2)


def test_normal_var_uses_the_one_sided_numbers():
    assert var.normal_var(100, 0.95) == pytest.approx(164.5, abs=0.1)   # not 200
    assert var.normal_var(100, 0.99) == pytest.approx(232.6, abs=0.1)
    assert var.normal_es(100, 0.975) == pytest.approx(233.8, abs=0.1)


def test_normal_var_ignores_the_average_profit():
    row = "All 101 days, normal"
    assert var.risk_table(LADDER + 1000).loc[row].tolist() == pytest.approx(var.risk_table(LADDER).loc[row].tolist())


def test_the_recent_rows_use_the_newest_days():
    calm, wild = pd.Series([-1.0, 1.0] * 500), pd.Series([-10.0, 10.0] * 125)
    table = var.risk_table(pd.concat([calm, wild], ignore_index=True))
    assert list(table.index) == ["All 1,250 days, historical", "All 1,250 days, normal", "Last 250 days, historical", "Last 250 days, normal",
                                 "EWMA, normal", "EWMA, filtered", "GARCH, normal", "GARCH, filtered"]
    assert table.loc["Last 250 days, historical", "95% VaR"] == 10
    assert len(var.risk_table(wild)) == 2                               # 250 days or fewer: only the plain history


def test_the_report_shows_both_portfolios_and_counts_the_unmatched_days(capsys):
    lakhs = {"share": -8, "gold": 1, "future": 2, "put": 1}             # every day loses 4 with hedges, 7 without
    var.show(pd.DataFrame([(day, kind, kind, kind, amount * history.LAKH, (day == MONDAY) if kind == "put" else None)
                           for day in (MONDAY, TUESDAY, WEDNESDAY) for kind, amount in lakhs.items()],
                          columns=["trade_date", "holding", "kind", "sector", "pnl", "is_similar"]))
    printed = capsys.readouterr().out
    assert re.findall(r"All 3 days, historical +(.+)", printed) == ["4.00      4.00      4.00", "7.00      7.00      7.00"]
    assert "On 2 days no put like the one held" in printed


def test_filtered_days_are_as_wild_as_today():
    pnl, sizes = pd.Series([-10.0, 30.0]), np.array([10.0, 20.0, 40.0])     # a usual loss, then 1.5 usual gains; now 40 is usual
    assert var.rescale_to_today(pnl, sizes).tolist() == [-40, 60]


def test_filtered_var_follows_the_market_and_keeps_the_fat_tail():
    rng = np.random.default_rng(1)
    calm, wild = rng.standard_normal(1000), 5 * rng.standard_normal(250)
    calm[::100] = -6                                                        # ten calm days lost 6 usual moves
    table = var.risk_table(pd.Series(np.concatenate([calm, wild])))
    for name in ("EWMA", "GARCH"):
        assert table.loc[f"{name}, filtered", "95% VaR"] > 1.5 * table.loc["All 1,250 days, historical", "95% VaR"]
        assert table.loc[f"{name}, filtered", "97.5% ES"] > 1.2 * table.loc[f"{name}, normal", "97.5% ES"]


def test_each_row_uses_its_own_estimate():
    pnl = pd.Series(np.random.default_rng(4).standard_normal(400) * np.linspace(1, 3, 400))
    table, garch = var.risk_table(pnl), volatility.garch_sizes(pnl, volatility.fit_garch(pnl))
    for name, sizes in [("EWMA", volatility.ewma_sizes(pnl)), ("GARCH", garch)]:
        assert table.loc[f"{name}, normal", "95% VaR"] == pytest.approx(var.normal_var(sizes[-1], 0.95))
        assert table.loc[f"{name}, filtered", "99% VaR"] == pytest.approx(var.historical_var(var.rescale_to_today(pnl, sizes), 0.99))
    given = volatility.Garch(base=4, react=0, keep=0)                   # a model that says 2 is usual, whatever happens
    assert var.risk_table(pnl, given).loc["GARCH, normal", "95% VaR"] == pytest.approx(var.normal_var(2, 0.95))


def test_a_long_report_says_how_wild_the_days_are_now(capsys):
    pnl = np.random.default_rng(5).standard_normal(300) * 6 * history.LAKH
    var.show(pd.DataFrame([(day, "ABC", "share", "Banks", amount, None) for day, amount in enumerate(pnl)],
                          columns=["trade_date", "holding", "kind", "sector", "pnl", "is_similar"]))
    printed = capsys.readouterr().out
    overall = float(re.search(r"Usual size of a day, with hedges: (\S+) over all days", printed)[1])
    assert overall == pytest.approx(pnl.std(ddof=1) / history.LAKH, abs=0.01)
    assert "GARCH learned" in printed


# ---------- src/risk/volatility.py ----------

def test_ewma_by_hand():
    sizes = volatility.ewma_sizes(pd.Series([3.0, -4.0]))
    first = (9 + 16) / 2
    second = 0.94 * first + 0.06 * 9
    assert np.square(sizes).tolist() == pytest.approx([first, second, 0.94 * second + 0.06 * 16])


def test_a_day_only_changes_the_estimates_after_it():
    days = pd.Series(np.random.default_rng(2).standard_normal(200))
    crash = days.copy()
    crash.iloc[150] = -20
    model = volatility.Garch(0.05, 0.10, 0.85)
    for before, after in [(volatility.ewma_sizes(days), volatility.ewma_sizes(crash)),
                          (volatility.garch_sizes(days, model), volatility.garch_sizes(crash, model))]:
        assert len(after) == 201                                            # one for each day, and one for tomorrow
        assert (after[:151] == before[:151]).all()                          # the crash was not expected on its own day
        assert (after[151:] > before[151:]).all()


def test_garch_is_pulled_back_to_its_long_run_size():
    model = volatility.Garch(base=5.0, react=0.05, keep=0.90)
    assert model.long_run_size == pytest.approx(10)                         # 5 / (1 - 0.95) = 100, and its root is 10
    assert model.half_life == pytest.approx(13.5, abs=0.1)                  # 0.95 ** 13.5 = 0.5


def test_garch_finds_the_numbers_a_market_was_made_with():
    rng, moves, variance = np.random.default_rng(3), [], 100.0
    for _ in range(8000):
        moves.append(rng.standard_normal() * variance ** 0.5)
        variance = 5 + 0.10 * moves[-1] ** 2 + 0.85 * variance
    model = volatility.fit_garch(pd.Series(moves) * 100_000)                # in rupees the squares are huge
    assert (model.react, model.keep) == (pytest.approx(0.10, abs=0.02), pytest.approx(0.85, abs=0.03))
    assert model.long_run_size == pytest.approx(10 * 100_000, rel=0.05)


# ---------- src/risk/drivers.py ----------

def random_days(seed: int, days: int, holdings: int) -> pd.DataFrame:
    return pd.DataFrame(np.random.default_rng(seed).standard_normal((days, holdings)), columns=[f"S{n}" for n in range(holdings)])


def test_the_parts_add_up_to_the_main_var_and_es():
    days = random_days(6, 400, 4) * [1, 2, 3, 4]
    main = var.risk_table(days.sum(axis=1)).loc["EWMA, filtered"]
    parts = drivers.component_table(days)
    assert parts["part of VaR"].sum() == pytest.approx(main["95% VaR"])
    assert parts["part of ES"].sum() == pytest.approx(main["97.5% ES"])
    assert list(parts.index) == ["S3", "S2", "S1", "S0"]                # the largest part first


def test_own_var_is_the_main_var_of_that_holding_alone():
    days = random_days(20, 400, 2).rename(columns={"S0": "calmer", "S1": "wilder"})
    days.loc[370:] *= [0.2, 3]                                          # lately the two went different ways
    own = drivers.component_table(days)["own VaR"]
    for holding in days:
        assert own[holding] == pytest.approx(var.risk_table(days[holding]).loc["EWMA, filtered", "95% VaR"])


def test_a_hedge_gets_a_negative_part():
    share = random_days(7, 400, 1)["S0"]
    parts = drivers.component_table(pd.DataFrame({"share": share, "hedge": -0.25 * share}))     # 0.75 of the share is left
    share_of_var = parts["part of VaR"] / parts["part of VaR"].sum()
    assert share_of_var["share"] == pytest.approx(1 / 0.75)
    assert share_of_var["hedge"] == pytest.approx(-0.25 / 0.75)
    assert parts.loc["hedge", "part of ES"] < 0


def test_a_holding_that_only_loses_in_a_crash_shows_up_in_es():
    days = random_days(8, 400, 1).rename(columns={"S0": "share"})
    days["seller"] = 0.05                                               # like selling puts: a little every day
    days.loc[days.share < -2, "seller"] = -3.0                          # and a big loss when the market falls
    parts = drivers.component_table(days)
    shares = parts / parts.sum()
    assert shares.loc["seller", "part of ES"] > shares.loc["seller", "part of VaR"] + 0.1


def test_one_market_force_is_found_and_the_rest_is_chance():
    own = random_days(9, 1000, 8)
    market = random_days(10, 1000, 1)["S0"]
    moves = own.add(market, axis=0)                                     # half of every move is shared
    strengths, weights = drivers.common_forces(moves)
    assert (strengths > drivers.chance_limit(moves)).tolist() == [True] + [False] * 7
    assert strengths["Force 1"] == pytest.approx(1 + 7 * 0.5, abs=0.3)  # 8 holdings with a correlation of 0.5
    assert weights["Force 1"].tolist() == pytest.approx([8 ** -0.5] * 8, abs=0.03)      # it moves all of them alike
    assert drivers.explained(market, moves, weights)["Force 1"] > 0.85
    assert drivers.explained(moves["S0"], moves, weights).sum() == pytest.approx(1)     # together they explain everything


def test_unrelated_holdings_have_no_common_force():
    moves = random_days(11, 1000, 8)
    assert drivers.common_forces(moves)[0].max() < drivers.chance_limit(moves) + 0.02


def test_the_size_of_a_holding_does_not_change_the_forces():
    moves = random_days(12, 500, 4).add(random_days(13, 500, 1)["S0"], axis=0)
    bigger = moves * [1, 100, 1, 1]
    pd.testing.assert_frame_equal(drivers.common_forces(bigger)[1], drivers.common_forces(moves)[1])


def test_the_drivers_report(capsys):
    days = random_days(14, 300, 3).add(random_days(15, 300, 1)["S0"], axis=0) * history.LAKH
    days["FUT"] = -0.5 * days.sum(axis=1)
    rows = pd.DataFrame([(day, holding, "future" if holding == "FUT" else "share", "Any", pnl, None)
                         for day, row in days.iterrows() for holding, pnl in row.items()],
                        columns=["trade_date", "holding", "kind", "sector", "pnl", "is_similar"])
    drivers.show(rows)
    printed = capsys.readouterr().out
    main = var.risk_table(days.sum(axis=1)).loc["EWMA, filtered"] / history.LAKH
    assert f"95% VaR of {main['95% VaR']:.2f} and the 97.5% ES of {main['97.5% ES']:.2f}" in printed
    assert re.search(r"^FUT +\S+ +-\S+ +-100%", printed, re.MULTILINE)  # it halves the risk of 200%
    assert "move the 3 holdings, hedges left out? 1 of 3" in printed
    with pytest.raises(SystemExit, match="more than 250 days"):
        drivers.show(rows[rows.trade_date < 250])


# ---------- src/risk/daily_var.py ----------

def test_each_day_knows_only_the_days_before_it():
    pnl = random_days(16, 262, 1)["S0"]
    days, changed = daily_var.var_by_day(pnl), pnl.copy()
    changed[258:] *= 20                                                 # a crash in the last four days
    before, after = days.loc[:257], daily_var.var_by_day(changed).loc[:257]
    pd.testing.assert_frame_equal(before, after)
    assert days.index.unique("as_of").tolist() == list(range(250, 262))         # the 251st day is number 250
    assert days.loc[(250, "All days, historical"), "95% VaR"] == var.historical_var(pnl[:251], 0.95)


def test_the_newest_day_is_the_same_as_the_var_report():
    pnl = random_days(17, 257, 1)["S0"]
    newest, report = daily_var.var_by_day(pnl).loc[256], var.risk_table(pnl)
    assert newest.to_numpy() == pytest.approx(report.to_numpy())
    assert newest.index[0] == "All days, historical"                    # the report's name has the number of days in it


def test_a_year_of_prices_is_needed():
    with pytest.raises(SystemExit, match="more than 250 days"):
        daily_var.var_by_day(random_days(18, 250, 1)["S0"])


def test_the_main_number_is_shown_first(capsys):
    pnl = random_days(19, 253, 1)["S0"] * history.LAKH
    days = daily_var.var_by_day(pnl)
    daily_var.show(days)
    lines = capsys.readouterr().out.splitlines()
    assert re.fullmatch(rf"EWMA, filtered +{days.loc[(252, 'EWMA, filtered'), '95% VaR'] / history.LAKH:.2f} .+<- main", lines[3])
    assert sum("<- main" in line for line in lines) == 1


# ---------- 14_daily_var.sql and 15_risk_checks.sql, on a year of made-up prices ----------

RISK_CHECKS = re.search(r"\\echo '===[^\n]*\n(.*)", Path("sql/15_risk_checks.sql").read_text(encoding="utf-8"), re.DOTALL)[1]
LAST_DAY = "2024-12-27"


def risk_verdicts(cursor) -> dict[int, tuple[int, str]]:
    """Return {check number: (found, result)}."""
    cursor.execute(RISK_CHECKS)
    return {row[0]: (row[3], row[4]) for row in cursor.fetchall()}


@pytest.fixture
def full_year(cursor):
    """260 weekdays of a share, gold, and monthly NIFTY futures and puts. The portfolio and its VaR are saved by the real code."""
    for name in ("05_security_links.sql", "06_nifty_future.sql", "07_adjusted_prices.sql", "08_daily_returns.sql",
                 "11_nifty_put.sql", "12_portfolio.sql", "13_portfolio_pnl.sql", "14_daily_var.sql"):
        create_views(cursor, name)
    cursor.execute(f"""
        UPDATE dim_date SET is_trading_day = TRUE
        WHERE trade_date BETWEEN '2024-01-01' AND '{LAST_DAY}' AND extract(isodow FROM trade_date) < 6;

        CREATE TABLE wave AS
        SELECT trade_date, sin(1.3 * n) + cos(0.7 * n) AS up
        FROM (SELECT trade_date, row_number() OVER (ORDER BY trade_date) AS n FROM dim_date WHERE is_trading_day) d;

        INSERT INTO dim_instrument (symbol, instrument_type, isin)
        VALUES ('ABC', 'EQ', 'INE111A01011'), ('GOLDBEES', 'EQ', 'INF204KB17I5');
        INSERT INTO dim_instrument (symbol, instrument_type, expiry_date, strike_price, option_type)
        SELECT 'NIFTY', kind, month::date + 24, strike, side
        FROM generate_series('2024-01-01'::date, '2025-03-01', '1 month') AS month,
             (VALUES ('FUTIDX', NULL::numeric, NULL), ('OPTIDX', 19000, 'PE')) AS contract (kind, strike, side);

        INSERT INTO fact_eq_daily (trade_date, instrument_id, close_price)
        SELECT trade_date, instrument_id, CASE symbol WHEN 'ABC' THEN 500 + 6 * up ELSE 60 + 0.3 * cos(100 * up) END
        FROM wave CROSS JOIN dim_instrument WHERE instrument_type = 'EQ';
        INSERT INTO fact_fno_daily (trade_date, instrument_id, settle_price, close_price, volume, lot_size)
        SELECT trade_date, instrument_id, price, price, 500, 65
        FROM wave JOIN dim_instrument ON expiry_date BETWEEN trade_date AND trade_date + 90,
             LATERAL (SELECT CASE instrument_type WHEN 'FUTIDX' THEN 20000 + 150 * up ELSE 100 - 30 * up END AS price) AS p;

        ANALYZE dim_date, dim_instrument, fact_eq_daily, fact_fno_daily""")      # the loader does this too; without it the views crawl
    as_of, quotes = portfolio.read_quotes(cursor, PLAN)
    portfolio.replace_table(cursor, portfolio.build_positions(PLAN, quotes, as_of))
    save_var(cursor)
    return cursor


def save_var(cursor) -> tuple[int, int]:
    by_holding = history.daily_table(history.read_history(cursor), "holding")
    return (daily_var.replace_table(cursor, daily_var.var_by_day(by_holding.sum(axis=1))),
            daily_var.replace_drivers(cursor, by_holding.index[-1], drivers.component_table(by_holding)))


def test_a_good_year_has_no_failures_and_saving_twice_changes_nothing(full_year):
    found = risk_verdicts(full_year)
    assert {number for number, (_, result) in found.items() if result == "FAIL"} == set()
    assert 0 < found[13][0] < 259                                       # both kinds of put were replayed, so both were checked
    assert save_var(full_year) == (9 * 8, 4)                            # 259 daily moves, so days 251 to 259. Cash has no part.
    full_year.execute("SELECT DISTINCT method FROM daily_var WHERE is_main")
    assert full_year.fetchall() == [("EWMA, filtered",)]


def test_the_saved_parts_add_up_to_the_saved_var(full_year):
    full_year.execute(f"SELECT var_95, es_975 FROM daily_var WHERE is_main AND as_of = '{LAST_DAY}'")
    main = full_year.fetchone()
    full_year.execute("SELECT sum(part_var_95), sum(part_es_975), min(as_of)::text, max(as_of)::text FROM var_driver")
    *parts, first, last = full_year.fetchone()
    assert [float(part) for part in parts] == pytest.approx([float(number) for number in main], abs=0.03)      # each part is rounded
    assert first == last == LAST_DAY
    full_year.execute("SELECT kind FROM var_driver JOIN portfolio_position USING (holding) WHERE part_var_95 < 0")
    assert ("future",) in full_year.fetchall()                          # the sold future takes risk away


@pytest.mark.parametrize("check, damage", [
    (4, "UPDATE portfolio_position SET value = value + 1 WHERE kind = 'cash'"),
    (4, "DELETE FROM portfolio_position"),
    (5, "UPDATE fact_fno_daily SET lot_size = 60"),
    (6, f"UPDATE fact_eq_daily SET close_price = close_price + 1 WHERE trade_date = '{LAST_DAY}'"),
    (7, "UPDATE portfolio_position SET as_of = '2024-12-26'"),
    (8, "DELETE FROM fact_eq_daily WHERE trade_date = '2024-06-12'"),
    (10, "DELETE FROM daily_var WHERE as_of = '2024-12-20' AND method = 'GARCH, normal'"),
    (10, "UPDATE daily_var SET is_main = FALSE WHERE as_of = '2024-12-20'"),
    (10, f"DELETE FROM daily_var WHERE as_of = '{LAST_DAY}'"),
    (11, "UPDATE daily_var SET es_975 = es_975 * 1.01 WHERE is_main"),
    (11, "UPDATE portfolio_position SET exposure = exposure * 2 WHERE kind = 'share'"),     # a new portfolio, the old VaR
    (12, "UPDATE var_driver SET part_var_95 = part_var_95 + 2 WHERE holding = 'ABC'"),
    (12, "UPDATE var_driver SET part_es_975 = part_es_975 * 1.01"),
    (12, "UPDATE var_driver SET own_var_95 = own_var_95 * 1.01 WHERE holding = 'GOLDBEES'"),
    (12, "UPDATE var_driver SET as_of = '2024-12-26'"),
    (12, "DELETE FROM var_driver WHERE holding = 'ABC'"),
    (12, f"INSERT INTO var_driver VALUES ('SOLD', '{LAST_DAY}', 1, 1, 1)"),                 # no longer in the portfolio
])
def test_each_kind_of_bad_risk_data_is_caught(full_year, check, damage):
    full_year.execute(damage)
    assert full_year.rowcount > 0, "the damage changed nothing"
    assert risk_verdicts(full_year)[check][1] == "FAIL"


@pytest.mark.parametrize("check, mistake", [
    (1, dict(view="v_nifty_put", column="expiry_date", formula="expiry_date + 1")),
    (2, dict(view="v_nifty_put", column="held_now", formula="settle_price + 1")),       # today's put, not yesterday's
    (2, dict(view="v_nifty_put", column="daily_move", formula="daily_move * 1.01")),
    (3, dict(view="v_similar_put", column="held_before", formula="(held_before + 1)::numeric(12,2)")),
    (3, dict(view="v_similar_put", column="daily_move", formula="daily_move * 1.01")),
    (9, dict(view="v_portfolio_pnl", column="pnl", formula="pnl + 1")),
    (9, dict(view="v_portfolio_pnl", where="trade_date <> '2024-06-12'")),
])
def test_each_kind_of_wrong_risk_view_is_caught(full_year, check, mistake):
    break_view(full_year, **mistake)
    assert risk_verdicts(full_year)[check][1] == "FAIL"


def test_own_vars_rescaled_like_the_whole_portfolio_are_caught(full_year):
    by_holding = history.daily_table(history.read_history(full_year), "holding")
    sizes = volatility.ewma_sizes(by_holding.sum(axis=1))
    for holding, pnl in by_holding.items():
        wrong = var.historical_var(var.rescale_to_today(pnl, sizes), 0.95)
        full_year.execute("UPDATE var_driver SET own_var_95 = %s WHERE holding = %s", (round(float(wrong), 2), holding))
    assert risk_verdicts(full_year)[12][1] == "FAIL"


def test_a_short_download_has_no_var_to_check(full_year):
    full_year.execute("DELETE FROM daily_var; DELETE FROM var_driver; UPDATE dim_date SET is_trading_day = FALSE WHERE trade_date < '2024-06-03'")
    found = risk_verdicts(full_year)
    assert found[10][1] == found[11][1] == found[12][1] == "PASS"
