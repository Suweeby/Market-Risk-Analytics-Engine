"""Does the risk engine (Module 3) give the right answers? Checked on tiny made-up markets.

Run from the project root:  python -m pytest tests/test_risk.py
"""
import pytest

from test_analytics import create_views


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
