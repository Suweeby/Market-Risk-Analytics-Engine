# Market Risk Analytics Engine

Daily market risk reporting for a simulated NIFTY equity + F&O portfolio,
built on 5 years of NSE data.

> **Educational project, not investment advice.** The portfolio is simulated.

**Stack:** PostgreSQL 18 · Python 3.11 (pandas, NumPy, SciPy) · Docker · Power BI (planned)

## Status
- [x] Project setup
- [x] Module 1: Data ingestion, star schema and data checks
- [ ] Module 2: SQL analytics layer
- [ ] Module 3: Risk engine (VaR, ES, GARCH)
- [ ] Module 4: VaR backtesting
- [ ] Module 5: Stress testing and Greeks exposure
- [ ] Module 6: Power BI dashboard
- [ ] Module 7: Risk memo

There are no risk numbers yet. The limits of the VaR model will be listed here once Module 3 exists.

## The data

**Source:** NSE's public end-of-day files ("bhavcopy"), 1 Dec 2021 to 24 Dec 2026: 1,258 trading days
and about 5.5 million rows. The files are not in this repo; the downloader fetches them from NSE.

**Included:** EQ-series stocks, all index and stock futures, and NIFTY index options.
**Left out:** stock options, options on other indices, and other share series.

**Know before using the numbers:**
- Prices are as NSE published them. They are **not adjusted** for splits, bonuses or demergers,
  so a raw daily return across one of those dates is wrong.
- Data is end of day only. There are no intraday prices.
- Lot size and underlying price exist only from 8 Jul 2024, when NSE changed its file format.
- An option that did not trade keeps an old closing price. Its settlement price is the better value,
  except on expiry day, when NSE puts the index level there.

`sql/03_validation.sql` checks the loaded data for missing days, duplicates and impossible prices.

## Run it with Docker

You need [Docker Desktop](https://www.docker.com/products/docker-desktop/) and Git. Commands are for PowerShell.

```powershell
git clone https://github.com/Suweeby/Market-Risk-Analytics-Engine.git riskdesk
cd riskdesk
Copy-Item .env.example .env        # then open .env and set your own DB_PASSWORD
docker compose up -d --wait        # start Postgres and create the 5 tables
docker compose run --rm app        # run the tests
```

Load one month of data and check it:

```powershell
docker compose run --rm app python -m src.ingest.download --start 2024-07-01 --end 2024-07-31
docker compose run --rm app python -m src.ingest.load --start 2024-07-01 --end 2024-07-31
docker compose exec db psql -U riskdesk_user -d riskdesk -c "SELECT * FROM etl_load_log ORDER BY trade_date DESC LIMIT 5;"
```

Without dates, both commands cover the full five years. The download pauses between files to be polite to NSE.

`docker compose down` stops everything and keeps the data. Adding `-v` **deletes the Docker database**.

## Safety

- The database accepts connections from your own computer only (`127.0.0.1`, port 5433).
- The password lives in `.env`, which is never committed or copied into the Docker image.
- The Python container runs as a non-root user.
- `sql/04_reader_role.sql` creates a read-only database user for reporting tools.

## Licence

See [LICENSE](LICENSE).
