-- =====================================================================
-- 06_nifty_future.sql : one continuous NIFTY future out of ~60 monthly ones
-- Run as riskdesk_user:
--   psql -U riskdesk_user -d riskdesk -h localhost -f sql/06_nifty_future.sql
-- Creates one view and changes no data. Safe to re-run.
--
-- A NIFTY future lives about 3 months, so a 5-year history has to be stitched
-- together. Next month's future usually costs a little more than this month's.
-- Gluing the prices together would turn that gap into a profit nobody made.
--
-- Rule: hold the nearest contract that does not expire today. That means we
-- switch at the close one trading day before expiry, when the next contract
-- usually has more open positions than the expiring one (on 56 of 60 switches).
--
-- Every return compares a contract with ITSELF the day before, never with the
-- contract it replaced. That is what removes the fake jump.
-- =====================================================================
\set ON_ERROR_STOP on

CREATE OR REPLACE VIEW v_nifty_future AS
WITH contracts AS (
    -- NSE sometimes moves an expiry date (25 to 30 Sep 2025), which gives one contract
    -- two instrument_ids. There is one NIFTY future per month, so the month identifies it.
    SELECT f.trade_date, f.settle_price, f.volume, f.open_interest, d.expiry_date,
           date_trunc('month', d.expiry_date)::date AS contract_month,
           lag(f.settle_price) OVER (PARTITION BY date_trunc('month', d.expiry_date)
                                     ORDER BY f.trade_date) AS prev_settle
    FROM fact_fno_daily f
    JOIN dim_instrument d USING (instrument_id)
    WHERE d.symbol = 'NIFTY' AND d.instrument_type = 'FUTIDX'
),
held AS (
    -- DISTINCT ON keeps the first row of each day: the nearest expiry still allowed.
    SELECT DISTINCT ON (trade_date) *
    FROM contracts
    WHERE expiry_date > trade_date
    ORDER BY trade_date, expiry_date
)
SELECT trade_date,
       contract_month,
       expiry_date,
       contract_month <> lag(contract_month) OVER by_day        AS is_new_contract,   -- first day after a switch
       settle_price,
       prev_settle,                                             -- the same contract, one day earlier
       round(settle_price / prev_settle - 1, 8)                 AS daily_return,
       round(ln(settle_price / prev_settle), 8)                 AS log_return,
       -- For charts and drawdowns: ends at today's real price and moves by daily_return
       -- each day. Older values are therefore not prices anyone traded at.
       round(last_value(settle_price) OVER (by_day ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING)
             * exp(coalesce(sum(ln(settle_price / prev_settle)) OVER by_day, 0)
                   - coalesce(sum(ln(settle_price / prev_settle)) OVER (), 0)), 2) AS continuous_price,
       volume,
       open_interest
FROM held
WINDOW by_day AS (ORDER BY trade_date);
