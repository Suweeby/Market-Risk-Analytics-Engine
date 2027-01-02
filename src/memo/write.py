"""Write the one-page risk memo: what we can lose, whether the VaR can be trusted, and which hedge to buy.

The words are in template.md, next to this file. Every number in them comes from the saved tables, so none is typed by hand.

Words can go out of date too. "Today's hedges win back only 62%" is an argument for more puts, "only 98%" would not be.
check_words lists what the text claims, and the program stops when a claim is no longer true.

Run from the project root, after the four --load commands in the README (about 20 seconds, changes nothing in the database):
    python -m src.memo.write        (writes reports/risk_memo.md)
"""
from datetime import date
from pathlib import Path

import pandas as pd

from src.backtest import report
from src.db import get_engine
from src.memo import hedges
from src.risk.history import LAKH

TEMPLATE = Path(__file__).with_name("template.md")
MEMO_FILE = Path("reports/risk_memo.md")
CRORE = 100 * LAKH
# What NSE asks for a sold NIFTY future, as a share of its value. It changes every day, so the memo says "about".
DEPOSIT = (0.10, 0.12)
DEPOSIT_SOURCE = "https://aliceblueonline.com/blog/fo-margin-requirements-india-2026"


def long_date(day: date) -> str:
    return f"{day.day} {day:%B %Y}"


def check_backtest(results: hedges.Results, cursor) -> None:
    """Stop if the saved backtest isn't the one that the saved VaR and the portfolio's profits give."""
    cursor.execute("SELECT as_of, method, is_main, var_95::float, var_99::float, es_975::float FROM daily_var WHERE is_main ORDER BY as_of")
    days = pd.DataFrame(cursor.fetchall(), columns=["as_of", "method", "is_main", "var_95", "var_99", "es_975"]).set_index("as_of")
    profit = results.days.sum(axis=1)
    days["pnl"], days["trade_date"] = profit.shift(-1), pd.Series(profit.index, profit.index).shift(-1)     # a VaR is about the next trading day
    days = days.dropna(subset="pnl")
    days["past_var_95"], days["past_var_99"] = days.pnl < -days.var_95, days.pnl < -days.var_99
    right = report.results(days).iloc[0]

    cursor.execute(f"SELECT {', '.join(right.index)} FROM backtest_result WHERE is_main")
    saved = dict(zip(right.index, cursor.fetchone()))
    # The table keeps 4 to 6 decimals, so numbers may differ a little.
    if any(saved[name] != value and not (isinstance(value, float) and abs(float(saved[name]) - value) < 0.0001) for name, value in right.items()):
        raise SystemExit("The backtest was saved for another portfolio, or for an older VaR. Run  python -m src.backtest.report --load  first.")


def read_facts(cursor) -> dict:
    """Return every number and name in the memo. Amounts are in lakh rupees."""
    def one(query: str, *values) -> tuple:
        cursor.execute(query, values or None)
        return cursor.fetchone()

    results = hedges.read_results(cursor)
    table = hedges.compare(results, hedges.PLANS)
    hedges.check_main_var(table, cursor)
    last_day, *backtest = one("SELECT last_day, days, exceptions_95, number_95, grouping_95, light_exceptions, light FROM backtest_result WHERE is_main") or [None]
    if last_day != results.as_of:
        raise SystemExit(f"The backtest ends on {last_day}, but the portfolio is of {results.as_of}. Run  python -m src.backtest.report --load  first.")
    check_backtest(results, cursor)

    table = table / LAKH
    now, puts, futures = table.loc["Now"], table.loc["Twice the put"], table.loc["Twice the future"]
    more_puts = next(plan for plan in hedges.PLANS if plan.name == "Twice the put")
    tests = results.tests @ hedges.sizes(more_puts, results.kind) / LAKH
    worst = (results.tests.loc[results.crashes].sum(axis=1)).idxmin()          # '2020-03-23 Covid lockdown'
    strike, strike_share, put_end, volume = one("""
        SELECT d.strike_price::float, (d.strike_price * p.quantity / p.exposure)::float, d.expiry_date, f.volume
        FROM portfolio_position p JOIN dim_instrument d USING (instrument_id)
        JOIN fact_fno_daily f ON f.instrument_id = p.instrument_id AND f.trade_date = p.as_of WHERE p.kind = 'put'""")
    sector, sector_part = one("""SELECT p.sector, sum(v.part_var_95)::float FROM var_driver v JOIN portfolio_position p USING (holding)
                                 WHERE p.kind = 'share' GROUP BY p.sector ORDER BY 2 DESC LIMIT 1""")
    top, top_part = one("SELECT holding, part_var_95::float FROM var_driver ORDER BY part_var_95 DESC LIMIT 1")
    flat = max(-tests[f"NIFTY falls {percent}%"] for percent in (10, 15, 20))
    money = one("SELECT sum(value)::float FROM portfolio_position")[0]
    return {
        "as_of": long_date(results.as_of), "money": money / CRORE, "cash": one("SELECT value::float FROM portfolio_position WHERE kind = 'cash'")[0] / LAKH,
        "shares": int((results.kind == "share").sum()),
        "future_lots": results.lots["future"], "future_lots_twice": 2 * results.lots["future"], "put_lots": results.lots["put"],
        "extra_lots": results.lots["put"], "new_lots": 2 * results.lots["put"],
        "strike": strike, "strike_share": strike_share, "put_end": long_date(put_end), "volume": volume, "put_cost": results.put_price / LAKH,
        "put_days": (put_end - results.as_of).days,
        "future_end": long_date(one("SELECT d.expiry_date FROM portfolio_position p JOIN dim_instrument d USING (instrument_id) WHERE p.kind = 'future'")[0]),
        "covered_now": hedges.covered(results, hedges.Plan("", 1, 1)), "covered_new": hedges.covered(results, more_puts),
        "flat": flat, "flat_share": flat * LAKH / money,
        "var_95": now["95% VaR"], "var_99": now["99% VaR"], "crash": now["worst crash"], "crash_times": now["worst crash"] / now["95% VaR"],
        "crash_put_is_ours": not one("SELECT bool_or(put_estimated) FROM stress_result WHERE test = %s", worst)[0],
        "crash_day": f"{long_date(date.fromisoformat(worst[:10]))} ({worst[11:]})",
        # How much of the portfolio's ups and downs comes from NIFTY: the slope of NIFTY's part on the whole.
        "nifty_share": one("""SELECT regr_slope(part, whole) FROM (SELECT sum(pnl) FILTER (WHERE cause = 'nifty')::float AS part, sum(pnl)::float AS whole
                              FROM pnl_attribution GROUP BY trade_date) days""")[0],
        "sector": sector, "sector_part": sector_part / LAKH, "top": top, "top_part": top_part / LAKH, "gold": -results.tests.loc["Gold falls 10%"].sum() / LAKH,
        **dict(zip(("days", "past_95", "number_95", "grouping_95", "light_count", "light"), backtest)), "right_95": 0.05 * backtest[0],
        "now_20": now["NIFTY -20%"], "new_5": -tests["NIFTY falls 5%"], "new_10": puts["NIFTY -10%"], "new_15": -tests["NIFTY falls 15%"], "new_20": puts["NIFTY -20%"],
        "new_var": puts["95% VaR"], "new_rise": puts["NIFTY +5%"], "future_var": futures["95% VaR"], "future_20": futures["NIFTY -20%"],
        "future_rise": futures["NIFTY +5%"], "rise_lost": now["NIFTY +5%"] - futures["NIFTY +5%"],
        "deposit_low": 2 * DEPOSIT[0] * abs(results.exposure[results.kind == "future"].sum()) / LAKH,
        "deposit_high": 2 * DEPOSIT[1] * abs(results.exposure[results.kind == "future"].sum()) / LAKH, "deposit_source": DEPOSIT_SOURCE,
        "choices": choices(results, table),
    }


def choices(results: hedges.Results, table) -> str:
    """Return the rows of the memo's table, the recommended one in bold. A loss below 0 is called a gain."""
    def loss(amount: float) -> str:
        amount = round(float(amount), 1) + 0.0          # + 0.0 turns -0.0 into 0.0
        return f"{amount:.1f}" if amount >= 0 else f"gain {-amount:.1f}"

    names = {"No hedges": "None", "Now": "Today"}
    rows = []
    for plan in hedges.PLANS:
        label = f"{names.get(plan.name, plan.name)} ({plan.future * results.lots['future']:.0f}, {plan.put * results.lots['put']:.0f})"
        cells = [label, *(loss(table.loc[plan.name, column]) for column in ("95% VaR", "worst crash", "NIFTY -10%", "NIFTY -20%")), f"{table.loc[plan.name, 'NIFTY +5%']:.1f}"]
        mark = "**" if plan.name == "Twice the put" else ""
        rows.append("| " + " | ".join(f"{mark}{cell}{mark}" for cell in cells) + " |")
    return "\n".join(rows)


def check_words(facts: dict) -> None:
    """Stop when the template claims something that these numbers don't show."""
    falls = [facts["new_10"], facts["new_15"], facts["new_20"]]
    claims = {
        "the 95% VaR passes its tests": facts["number_95"] == facts["grouping_95"] == "pass",
        "the traffic light is yellow": facts["light"] == "yellow",
        "today's hedges win back only a part of a further fall": facts["covered_now"] < 0.9,
        "with the new puts they win back all of it": facts["covered_new"] >= 0.98,
        "falls of 10, 15 and 20% then cost about the same": max(falls) < 1.1 * min(falls),
        "a 20% fall costs much more today": facts["now_20"] > 1.5 * facts["new_20"],
        "more futures calm ordinary days more than more puts": facts["future_var"] < facts["new_var"],
        "more futures leave a larger loss after a 20% fall": facts["future_20"] > facts["new_20"],
        "more futures leave less of a rise": facts["future_rise"] < facts["new_rise"],
        "no put like ours traded before the worst crash": not facts["crash_put_is_ours"],
        "NIFTY is the main cause of the ups and downs": facts["nifty_share"] > 0.5,
        "a 5% fall ends near the strike": abs(facts["strike_share"] - 0.95) < 0.02,
        "the new puts are easy to get": facts["extra_lots"] <= 0.1 * facts["volume"],           # at most a tenth of what traded that day
        "the deposit for more futures is below our cash": facts["deposit_high"] < facts["cash"],
    }
    if wrong := [claim for claim, is_true in claims.items() if not is_true]:
        raise SystemExit(f"The memo was not written. It says this, but the numbers no longer do: {'; '.join(wrong)}.\nChange the words in {TEMPLATE.name}, and then check_words.")


def fill(facts: dict) -> str:
    return TEMPLATE.read_text(encoding="utf-8").format(**facts)


def main() -> None:
    connection = get_engine().raw_connection()
    try:
        with connection.cursor() as cursor:
            facts = read_facts(cursor)
    finally:
        connection.close()
    check_words(facts)
    MEMO_FILE.parent.mkdir(exist_ok=True)
    MEMO_FILE.write_text(fill(facts), encoding="utf-8", newline="\n")
    print(f"Wrote {MEMO_FILE.as_posix()}, with the prices of {facts['as_of']}.")


if __name__ == "__main__":
    main()
