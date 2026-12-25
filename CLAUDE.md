# RiskDesk (Market Risk Analytics Engine)

Daily market risk reporting for a simulated NIFTY equity + F&O portfolio, built on about 5 years of NSE data.
Stack: PostgreSQL 18, Python 3.11+, Power BI. Windows, PowerShell.

Full handoff doc (source of truth): https://claude.ai/artifact/1J5QJzeFCBod2u8fpB6M2w
It is a Claude Doc: read it with the Claude Docs tools. When a part finishes or a decision changes, update it
(status table, file structure, loose ends) and tell the user what changed.

## Status

- Done: setup, 1.1 inspect samples, 1.2 star schema (`dim_date` filled, other tables empty)
- Built and tested: 1.3 downloader (`src/ingest/download.py`). The full 5-year run is pending; the user runs it.
- Next: 1.4 parser (`src/ingest/parse.py`)
- To do: 1.5 loader (`src/ingest/load.py`), 1.6 checks (`sql/03_validation.sql`)

## Commands (from the project root, `.venv` active)

- Test the DB connection: `python -m scripts.test_connection`
- Run any script: `python -m scripts.<name>` (not the VS Code ▶ button, which breaks `from src...` imports)
- Run the tests (no internet needed): `python -m pytest`
- Download files: `python -m src.ingest.download --start YYYY-MM-DD --end YYYY-MM-DD` (no dates = the full range)
- Run a SQL file: `psql -U riskdesk_user -d riskdesk -h localhost -f sql/<file>.sql`
- Install packages: `pip install -r requirements.txt`

## Scope

- Download: every trading day from 2021-12-01 to today, CM and FO, saved unchanged in `data/raw/cm/` and `data/raw/fo/`.
- Load: series EQ equities, all futures (FUTIDX, FUTSTK), NIFTY index options only. Roughly 6-7M rows.

## NSE data facts

Base URL: `https://nsearchives.nseindia.com/content/`. `{MON}` is upper case, e.g. JUL.

- Legacy format, up to 2024-07-05:
  - CM: `historical/EQUITIES/{YYYY}/{MON}/cm{DD}{MON}{YYYY}bhav.csv.zip`
  - FO: `historical/DERIVATIVES/{YYYY}/{MON}/fo{DD}{MON}{YYYY}bhav.csv.zip`
- UDiFF format, from 2024-07-08:
  - CM: `cm/BhavCopy_NSE_CM_0_0_0_{YYYYMMDD}_F_0000.csv.zip`
  - FO: `fo/BhavCopy_NSE_FO_0_0_0_{YYYYMMDD}_F_0000.csv.zip`
- A browser-like User-Agent is enough for downloads; no cookie was needed (Dec 2026). A missing file returns 404.
- NSE sometimes trades on weekends (e.g. Sat 2025-02-01, Sun 2026-02-01), so never filter out weekend dates.
- `data/raw/missing_dates.csv` lists every absent file with a reason. Investigate rows marked GAP or FAILED.
- UDiFF type codes: STK -> EQ, STF -> FUTSTK, STO -> OPTSTK, IDF -> FUTIDX, IDO -> OPTIDX.
- Legacy files have an empty trailing column (drop it). Legacy futures use strike 0 and option type XX (store NULL).
- Legacy FO turnover is in lakhs (multiply by 100,000). Legacy CM and all UDiFF turnover is in rupees.
- Lot size and underlying price exist only in UDiFF.
- Open question for 1.4: are legacy `CONTRACTS` and UDiFF `TtlTradgVol` in the same unit? Check, don't assume.

## Working rules

- The user is new to much of this stack. Explain each idea briefly in plain language before the code.
- Give direct solutions, not hints. Say exactly where each step happens (app, menu, terminal) and what success looks like.
- PowerShell commands only. Say which words are placeholders and when an error or NOTICE is expected.
- Build one small part at a time, run it, and show the real output before calling it done.
- After each part: show the file tree marked [NEW] / [UPDATED], ask 2 check questions, and give the git commands
  for the user to run. Commit messages look like `Module 1.2: add star schema and date dimension`.
- Don't start the next part until the user says "go".
- Never print or commit the database password. `.env` and data files stay off GitHub.
- Ask before changing or deleting anything in the database.
- The user runs the full 5-year download in a separate terminal.
- Update the Status section here after each part.
