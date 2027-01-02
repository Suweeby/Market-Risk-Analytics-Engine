# Market Risk Analytics Engine

Daily market risk reporting for a simulated portfolio of NIFTY shares, gold and index F&O,
built on 5 years of NSE data.

> **Educational project, not investment advice.** The portfolio is simulated.

**Stack:** PostgreSQL 18 · Python 3.11 (pandas, NumPy, SciPy) · Docker · Power BI

## Status
- [x] Project setup
- [x] Module 1: Data ingestion, star schema and data checks
- [x] Module 2: SQL analytics layer (adjusted prices, returns, volatility, drawdowns)
- [x] Module 3: Risk engine (VaR, ES, GARCH, component VaR, PCA)
- [x] Module 4: VaR backtesting (Kupiec, Christoffersen, Basel traffic light)
- [x] Module 5: Stress testing, Greeks and P&L attribution
- [x] Module 6: Power BI dashboard
- [x] Module 7: [Risk memo](reports/risk_memo.md), one page with a recommendation

`python -m src.risk.var` shows one-day VaR and Expected Shortfall three ways: historical, with the bell curve, and filtered
historical, which rescales every past day to today's volatility (EWMA or GARCH). `python -m src.risk.drivers` shows
which holdings cause that risk and which common forces move them.

**The main number is filtered historical VaR with EWMA.** `python -m src.risk.daily_var --load` saves it for every day since
December 2022, with the other methods beside it, each worked out from the days before it only.

After every trading day, run these in order:

```powershell
# 1. New prices, and the splits and bonuses that belong to them
python -m src.ingest.download           # only the days that are not on your computer yet
python -m src.ingest.load
python -m src.ingest.download_actions
python -m src.ingest.actions --load
psql -U riskdesk_user -d riskdesk -h localhost -f sql/03_validation.sql           # no check may say FAIL
psql -U riskdesk_user -d riskdesk -h localhost -f sql/10_analytics_checks.sql     # the same (about 2 minutes)

# 2. The portfolio and its risk
python -m src.risk.portfolio --load     # buy the portfolio again at the newest prices
python -m src.risk.daily_var --load     # work out its VaR, and which holdings cause it (about a minute)
python -m src.backtest.report --load    # test that VaR against what happened next
python -m src.stress.save --load        # stress tests, Greeks, and why each day was a gain or a loss
psql -U riskdesk_user -d riskdesk -h localhost -f sql/15_risk_checks.sql          # no check may say FAIL
psql -U riskdesk_user -d riskdesk -h localhost -f sql/17_backtest_checks.sql      # the same
psql -U riskdesk_user -d riskdesk -h localhost -f sql/19_stress_checks.sql        # the same
```

A split or bonus that is missing in the database looks like a crash: a 1:1 bonus halves the price. So `portfolio --load` compares the saved ones
with NSE's reports first, and stops when a report is missing or not loaded. `actions --load` also stops when a trading day has no report. If NSE
really has none for that day, add `--force` to both.

Then open the dashboard and click **Home → Refresh**, and write the memo again with `python -m src.memo.write`.

## The risk memo

[**One page for a head of trading**](reports/risk_memo.md): what could this portfolio lose, can the VaR be trusted, and what should we do?

It recommends buying 20 more lots of the NIFTY put, 40 in total, for ₹0.50 lakh. Below the put's strike, today's hedges win back 62% of every
further fall. With 40 lots they win back all of it, so the loss stops growing:

| NIFTY falls in one day by | Loss with today's hedges | Loss with 40 lots of the put |
|---|---|---|
| 10% | ₹49.9 lakh | ₹36.0 lakh |
| 15% | ₹65.8 lakh | ₹35.9 lakh |
| 20% | ₹80.7 lakh | ₹33.8 lakh |

`python -m src.memo.hedges` compares fewer and more hedges. `python -m src.memo.write` fills in every number from the saved results. It writes
nothing when new numbers no longer support the words, and says which claim is no longer true. The words are in `src/memo/template.md`.
Both stop when a saved result belongs to another day or another portfolio, which happens when one of the `--load` commands above was forgotten.

The memo is dated by its prices, 24 December 2026, and the limits below apply to it too.

## The dashboard

![The risk summary page: VaR and ES as cards, the VaR over time, and each holding's part of it](dashboard/screenshots/risk_summary.png)

Four Power BI pages, one question each. Every page explains its own terms.

| Page | The question it answers |
|---|---|
| Risk summary | How much could the portfolio lose on the next trading day, and which holdings cause it? |
| Backtest | Can the VaR be trusted? Every past day is compared with the VaR of the evening before |
| Stress tests | What would a crash do to today's portfolio, and how much do the hedges help? |
| Derivatives | What do the future and the put do on an ordinary day, and why did a day gain or lose? |

| Backtest | Stress tests | Derivatives |
|---|---|---|
| [![Backtest page](dashboard/screenshots/backtest.png)](dashboard/screenshots/backtest.png) | [![Stress tests page](dashboard/screenshots/stress.png)](dashboard/screenshots/stress.png) | [![Derivatives page](dashboard/screenshots/derivatives.png)](dashboard/screenshots/derivatives.png) |

To open it yourself, you need Windows, [Power BI Desktop](https://learn.microsoft.com/power-bi/fundamentals/desktop-get-the-desktop) (free) and a filled database.
The VaR needs more than 250 days of prices. With fewer, the first two pages stay mostly empty.

1. Create the read-only user `riskdesk_reader`. The commands are at the top of `sql/04_reader_role.sql`: two for a Postgres that you installed
   yourself, and two for the one in Docker.
2. Open `dashboard/RiskDesk.pbip`. It reads the database `riskdesk` on `localhost`. **With Docker,** change that server to `localhost:5433` first, under
   **File → Options and settings → Data source settings → Change Source**.
3. Click **Home → Refresh**. Choose **Database** and log in as `riskdesk_reader`.

It is saved as text files, so the formulas can be read here on GitHub:
[`_Measures.tmdl`](dashboard/RiskDesk.SemanticModel/definition/tables/_Measures.tmdl). The data itself is not in the repo, so the pages are empty until you refresh.
The report loads only the saved results, never the 5.5 million price rows.

With the report open, `python -m scripts.check_dashboard` asks it for its numbers and compares them with SQL (31 comparisons, half a minute).
This check runs on your computer, not in Docker, so it needs Python and the packages in `requirements.txt` there. If your database is in Docker, set
`DB_PORT=5433` in `.env` for it. The containers don't use that line.

## The portfolio

A simulated ₹10 crore. The plan is `src/risk/portfolio.csv`, and `src/risk/portfolio.py` turns it into whole shares and lots at the latest prices.

| Part | Holding |
|---|---|
| 85% | 15 large NIFTY shares from 9 sectors |
| 10% | Gold, through the exchange-traded fund GOLDBEES |
| About 5% | Cash |
| Hedges | 10 lots of the NIFTY future sold, and 20 lots of a NIFTY put about 5% below the market bought |

The shares were chosen in December 2026 from today's large companies. Companies that shrank or failed since 2021 are missing,
so past results look better than a real portfolio's would have.

## Did the VaR keep its promise?

A 95% VaR should be passed on about 5 days in 100. `python -m src.backtest.report` compares every saved VaR with the next trading day,
on 1,006 days from December 2022 to December 2026. The main VaR:

| Question | Answer |
|---|---|
| Right number of losses past the 95% VaR? | 52, where 50 are right. Luck explains the difference (Kupiec test, p = 0.81) |
| Past the 99% VaR? | 12, where 10 are right (p = 0.55) |
| Does one bad day follow another? | No: 5.8% of the days after a bad day were bad too, and 5.1% of the others (Christoffersen test, p = 0.84) |
| Is any single year odd? | No, luck can explain every year |
| Basel traffic light | **Yellow**: 6 losses past the 99% VaR in the last 250 days, where 2 or 3 are right |
| As bad as the ES said? | On the worst 2.5% of days the loss was 1.07 times the ES, and 1 is right |

It is the only one of the 8 methods that passes every test, so it stays the main number. Read that with care:

- **It is not fresh evidence.** The method was chosen after a trial on mostly the same days. Only new days can really test it.
- **The 99% VaR has probably been a bit low in 2026.** A right one gets a count of 6 or more only about 4 times in 100.
- **The 99% tests are weak.** They accept 5 to 16 losses, so a VaR that is really a 98% VaR would still pass about 1 time in 5.
- **The ES check is a comparison, not a formal test.** That would need a 97.5% VaR for every day, which isn't saved.
- **It is a replay of today's portfolio,** like the VaR itself.

## What would a disaster cost?

VaR describes ordinary bad days. These tests ask about the others. `python -m src.stress.crashes` puts today's portfolio through 8 real crash
days, and `python -m src.stress.shocks` through 8 made-up shocks. In lakh rupees (1 lakh = ₹100,000), where the main 95% VaR is 9.32:

| One day | With the hedges | Without |
|---|---|---|
| 23 March 2020, Covid lockdown | −64.10 | −107.49 |
| 24 October 2008, financial crisis | −39.26 | −88.52 |
| 4 June 2024, election result | −27.70 | −46.17 |
| NIFTY falls 10% | −49.90 | −80.22 |
| NIFTY falls 20% | −80.67 | −160.45 |
| Bank shares fall 15% | −22.70 | −34.50 |
| Gold falls 10%, which nothing here hedges | −10.00 | −10.00 |

`python -m src.stress.greeks` shows what small changes do. The portfolio gains about ₹6.17 lakh when NIFTY rises 1%. The put gains ₹18,911 when
volatility rises by a tenth, and loses ₹2,361 with every calendar day.

`python -m src.stress.attribution` shows why a day was a gain or a loss: NIFTY, the shares' own moves, time, volatility, and what is left
unexplained. Over 1,257 days NIFTY caused 88% of the ups and downs.

There is no option formula such as Black-Scholes in this project. The put's reaction is read from NSE's own prices for puts with other strikes,
if at least 100 lots traded and the price is that of the last trade.

Know the limits:

- **Each test is one day.** Real crashes last for weeks, and a second bad day would come on top.
- **The put is the least certain part.** On 6 of the 8 crash days NSE had no put like the one held, so the nearest one is used. Counting only the least
  the put must be worth would change five of those totals, from ₹2 lakh better to ₹17 lakh worse.
- **When NIFTY falls 20%,** the put's new price is beyond NSE's list, so it counts as strike minus NIFTY.
- **When NIFTY falls in a made-up shock, every share follows** by its usual amount (its beta). When only banks, gold or volatility change, the other
  shares stand still. On the 8 real crash days the beta rule gives a loss of ₹508 lakh on shares and gold, and the real loss was ₹470 lakh. A single
  share can still fall far more than the rule says.
- **A fall alone is too simple.** On 5 of the crash days, puts much like this one behaved as if volatility had also risen by 36% to 74%.
  That is why one shock combines a 10% fall with 40% more volatility.
- **Some replayed puts have wrong closing prices,** because they hardly traded. On 13 days that leaves over ₹1 lakh unexplained. Without the
  unexplained amounts the main 95% VaR would be 9.23 instead of 9.32.

## What the VaR can't tell you

- **It only knows the past five years.** The data starts in December 2021, so the crash of March 2020 isn't in it.
  Only the stress tests above look at that one. VaR is not the worst case either: on 1 day in 20 the loss should be bigger than the 95% VaR.
- **It reacts, it doesn't predict.** EWMA follows the market, so the first wild day after a calm spell comes as a surprise.
- **It is a replay of today's portfolio,** not a record of real trades. Trading costs, and having to sell when nobody is buying, are left out.
- **The shares are survivors** (see above), so the losses of companies that failed are missing.
- **99% VaR rests on about 13 days** out of 1,257, so it is much less certain than 95% VaR.
- **The put is the weakest part.** On 70 of the 1,257 days NSE had no put like the one held, so a longer-dated one is replayed. On 582 of
  the other days the put had traded under 100 lots, which makes its price less reliable. And on 118 days the replayed put lost more than
  the one held is worth, because it was dearer. Capping those losses would lower the main 95% VaR by only about ₹3,000.
- **Dividends are left out,** about 1.5% a year. That makes the VaR a few thousand rupees too high.
- **The split between holdings uses all five years.** Lately gold has moved against the shares, so it helps more than its part suggests.

## The data

**Source:** NSE's public end-of-day files ("bhavcopy"), 1 Dec 2021 to 24 Dec 2026: 1,258 trading days
and about 5.5 million rows. The files are not in this repo; the downloader fetches them from NSE.

**Included:** EQ-series stocks, all index and stock futures, and NIFTY index options.
**Left out:** stock options, options on other indices, and other share series.

**Know before using the numbers:**
- The tables hold prices as NSE published them, so a split or bonus looks like a crash there.
  Use the views below, which adjust for splits, bonuses and demergers.
- **Dividends and rights issues are not adjusted.** Returns are slightly too low on dividend days.
- Demerger factors are estimates: the opening price that day (or on the first day back) divided by the close before it.
- NSE's list of corporate actions has gaps. `src/ingest/action_fixes.csv` corrects 34 entries, each with its evidence.
- Data is end of day only. There are no intraday prices.
- Lot size and underlying price exist only from 8 Jul 2024, when NSE changed its file format.
- An option that did not trade keeps an old closing price. Its settlement price is the better value,
  except on expiry day, when NSE puts the index level there.

## What you can query

| View | What it gives you |
|---|---|
| `v_security` | One ID per share, even after it changed its symbol (ZOMATO became ETERNAL) |
| `v_adjusted_price` | Share prices without the jumps from splits, bonuses and demergers |
| `v_daily_return` | One-day simple and log returns, left empty when there isn't a true one-day move |
| `v_rolling_risk` | Volatility over 20, 60 and 250 trading days, and drawdowns |
| `v_nifty_future` | One continuous NIFTY future built from about 60 monthly contracts |
| `v_nifty_put` | The daily move of a monthly NIFTY put about 5% below the market, chosen again at each close |
| `v_similar_put` | The daily move of a put like the one in the portfolio: similar days left and strike. Days without one are marked |
| `v_position_pnl` | What each of today's positions would have gained or lost on every past day |
| `v_portfolio_pnl` | The same for the whole portfolio, one row per day |
| `v_backtest` | Each saved VaR beside the profit of the next trading day, and whether the loss went past it |

| Table | What it holds |
|---|---|
| `daily_var` | VaR and ES per day and method. `is_main` marks the number to report |
| `var_driver` | Each holding's part of the newest main VaR and ES. The parts add up; a hedge's part is negative |
| `backtest_result` | The backtest, one row per method. `is_main` as above |
| `stress_result` | What each position would gain or lose in each crash and shock |
| `greek_exposure` | Delta, gamma, vega and theta of each position, in rupees |
| `pnl_attribution` | Each past day's profit per position, split by cause |

The last three have one row per position, so they add up. Join `portfolio_position` on `holding` for the sector.

Filter `v_daily_return` and `v_rolling_risk` by `current_symbol`: one share takes about a second, all of them over a minute.

Five files check the numbers, and say PASS, FAIL or KNOWN for each check:
- `sql/03_validation.sql`: missing days and impossible prices in the loaded data. Duplicates need no check,
  because the database refuses them.
- `sql/10_analytics_checks.sql`: the first five views above. For example, every return is compared with NSE's own
  "previous close", except on days with a corporate action. The views never use that price.
- `sql/15_risk_checks.sql`: the put, the portfolio, the replay and the saved VaR. For example, the main VaR and each holding's
  part of it are worked out a second time in SQL, without the Python code.
- `sql/17_backtest_checks.sql`: the backtest. Every test result is worked out a second time in SQL. It also warns when the main VaR
  fails a test or its traffic light isn't green.
- `sql/19_stress_checks.sql`: the stress tests, the Greeks and the causes. The made-up shocks and the Greeks are worked out a second time in SQL,
  and the causes of every day must add up to that day's profit.

## Run it with Docker

You need [Docker Desktop](https://www.docker.com/products/docker-desktop/) and Git. Commands are for PowerShell.

```powershell
git clone https://github.com/Suweeby/Market-Risk-Analytics-Engine.git riskdesk
cd riskdesk
Copy-Item .env.example .env        # then open .env and set your own DB_PASSWORD
docker compose up -d --wait        # start Postgres, create the tables and views
docker compose run --rm app        # run the tests
```

Load one month of prices, then its splits and bonuses, buy the portfolio, and check everything:

```powershell
docker compose run --rm app python -m src.ingest.download --start 2024-07-01 --end 2024-07-31
docker compose run --rm app python -m src.ingest.load --start 2024-07-01 --end 2024-07-31
docker compose run --rm app python -m src.ingest.download_actions --start 2024-07-01 --end 2024-07-31
docker compose run --rm app python -m src.ingest.actions --load
docker compose run --rm app python -m src.risk.portfolio --load
docker compose run --rm app python -m src.stress.save --load
docker compose exec db psql -U riskdesk_user -d riskdesk -f /sql/03_validation.sql
docker compose exec db psql -U riskdesk_user -d riskdesk -f /sql/10_analytics_checks.sql
docker compose exec db psql -U riskdesk_user -d riskdesk -f /sql/15_risk_checks.sql
docker compose exec db psql -U riskdesk_user -d riskdesk -f /sql/19_stress_checks.sql
```

VaR needs more than 250 days of prices, so one month is too short for it, the backtest, the memo and half of the dashboard.
With enough prices, `docker compose run --rm app python -m src.memo.write` saves the memo in `reports/` on your computer, over the one that is there.
The stress tests do run on one month (they fetch a few old files from NSE first), but their betas are rough then.

Without dates, the commands cover the full five years. The download pauses between files to be polite to NSE.

The tables and views are created only in a new Docker database. If yours is older than this version, run the SQL files it misses, in order,
for example `docker compose exec db psql -U riskdesk_user -d riskdesk -f /sql/11_nifty_put.sql`.

`docker compose down` stops everything and keeps the data. Adding `-v` **deletes the Docker database**.

## Safety

- The database accepts connections from your own computer only (`127.0.0.1`, port 5433).
- The password lives in `.env`, which is never committed or copied into the Docker image.
- The Python container runs as a non-root user.
- `sql/04_reader_role.sql` creates a read-only database user. Power BI logs in as that user, so the dashboard can't change anything.

## Licence

See [LICENSE](LICENSE).
