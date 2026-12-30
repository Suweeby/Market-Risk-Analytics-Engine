# Market Risk Analytics Engine

Daily market risk reporting for a simulated portfolio of NIFTY shares, gold and index F&O,
built on 5 years of NSE data.

> **Educational project, not investment advice.** The portfolio is simulated.

**Stack:** PostgreSQL 18 · Python 3.11 (pandas, NumPy, SciPy) · Docker · Power BI (planned)

## Status
- [x] Project setup
- [x] Module 1: Data ingestion, star schema and data checks
- [x] Module 2: SQL analytics layer (adjusted prices, returns, volatility, drawdowns)
- [ ] Module 3: Risk engine (VaR, ES, GARCH)
- [ ] Module 4: VaR backtesting
- [ ] Module 5: Stress testing and Greeks exposure
- [ ] Module 6: Power BI dashboard
- [ ] Module 7: Risk memo

`python -m src.risk.var` shows one-day VaR and Expected Shortfall three ways: historical, with the bell curve, and filtered
historical, which rescales every past day to today's volatility (EWMA or GARCH). `python -m src.risk.drivers` shows
which holdings cause that risk and which common forces move them. The model's limits will be listed here at the end of Module 3.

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

Filter `v_daily_return` and `v_rolling_risk` by `current_symbol`: one share takes about a second, all of them over a minute.

Two files check the numbers, and say PASS, FAIL or KNOWN for each check:
- `sql/03_validation.sql`: missing days and impossible prices in the loaded data. Duplicates need no check,
  because the database refuses them.
- `sql/10_analytics_checks.sql`: the first five views above. For example, every return is compared with NSE's own
  "previous close", except on days with a corporate action. The views never use that price.

## Run it with Docker

You need [Docker Desktop](https://www.docker.com/products/docker-desktop/) and Git. Commands are for PowerShell.

```powershell
git clone https://github.com/Suweeby/Market-Risk-Analytics-Engine.git riskdesk
cd riskdesk
Copy-Item .env.example .env        # then open .env and set your own DB_PASSWORD
docker compose up -d --wait        # start Postgres, create the price tables and the first five views
docker compose run --rm app        # run the tests
```

The portfolio table and the last four views are not created in Docker yet.

Load one month of prices, then its splits and bonuses, and check both:

```powershell
docker compose run --rm app python -m src.ingest.download --start 2024-07-01 --end 2024-07-31
docker compose run --rm app python -m src.ingest.load --start 2024-07-01 --end 2024-07-31
docker compose run --rm app python -m src.ingest.download_actions --start 2024-07-01 --end 2024-07-31
docker compose run --rm app python -m src.ingest.actions --load
docker compose exec db psql -U riskdesk_user -d riskdesk -f /sql/03_validation.sql
docker compose exec db psql -U riskdesk_user -d riskdesk -f /sql/10_analytics_checks.sql
```

Without dates, the commands cover the full five years. The download pauses between files to be polite to NSE.

`docker compose down` stops everything and keeps the data. Adding `-v` **deletes the Docker database**.

## Safety

- The database accepts connections from your own computer only (`127.0.0.1`, port 5433).
- The password lives in `.env`, which is never committed or copied into the Docker image.
- The Python container runs as a non-root user.
- `sql/04_reader_role.sql` creates a read-only database user for reporting tools.

## Licence

See [LICENSE](LICENSE).
