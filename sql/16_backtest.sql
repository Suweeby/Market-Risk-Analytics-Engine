-- =====================================================================
-- 16_backtest.sql : did the next day lose more than the VaR said?
-- Run as riskdesk_user, then fill the table (about 15 seconds):
--   psql -U riskdesk_user -d riskdesk -h localhost -f sql/16_backtest.sql
--   python -m src.backtest.report --load
-- Needs v_portfolio_pnl (13) and daily_var (14).
-- Creates one view and one empty table. Safe to re-run: an existing table is kept.
--
-- A VaR worked out at Friday's close is about Monday. So this puts each saved VaR
-- beside the profit of the NEXT trading day. A day that lost more than the VaR is
-- called an exception. A 95% VaR should have one on about 5 days in 100: many more
-- means it is too low, many fewer means it is too high.
--
-- The newest VaR has no row yet, because its next day hasn't happened. If a next day
-- has no profit, the row stays, and its profit and both answers are empty. A row that
-- quietly disappeared would make the VaR look better than it is.
-- =====================================================================
\set ON_ERROR_STOP on

-- One row per day and method. It takes about 15 seconds, nearly all of it the replay.
CREATE OR REPLACE VIEW v_backtest AS
WITH days AS (
    -- From the calendar, not from the profits: a day without a profit must not be skipped.
    SELECT trade_date                                AS as_of,
           lead(trade_date) OVER (ORDER BY trade_date) AS next_day
    FROM dim_date
    WHERE is_trading_day
),
results AS MATERIALIZED (       -- replay once, not once per method
    SELECT trade_date, pnl FROM v_portfolio_pnl
)
SELECT d.next_day            AS trade_date,     -- the day being judged
       v.as_of,                                 -- the close the VaR was worked out at
       v.method,
       v.is_main,
       r.pnl,                                   -- rupees; negative = loss
       v.var_95,
       v.var_99,
       v.es_975,
       r.pnl < -v.var_95     AS past_var_95,    -- TRUE = an exception
       r.pnl < -v.var_99     AS past_var_99
FROM daily_var v
JOIN days d USING (as_of)
LEFT JOIN results r ON r.trade_date = d.next_day
WHERE d.next_day IS NOT NULL;


-- The verdict on each method, one row per method, for Power BI. The columns that end in _95 are about
-- the 95% VaR, those in _99 about the 99% VaR. A p-value is how often plain luck would give a result this
-- strange, or stranger, if the VaR is right. Below 0.05 it is hard to believe in luck.
CREATE TABLE IF NOT EXISTS backtest_result (
    method               TEXT          PRIMARY KEY,
    is_main              BOOLEAN       NOT NULL,    -- TRUE for the VaR to report
    first_day            DATE          NOT NULL,    -- the days that were judged
    last_day             DATE          NOT NULL,
    days                 INTEGER       NOT NULL,

    exceptions_95        INTEGER       NOT NULL,    -- 5% of the days is right
    exceptions_99        INTEGER       NOT NULL,    -- 1% of the days is right
    kupiec_p_95          NUMERIC(7,6)  NOT NULL,    -- is the number of exceptions right?
    kupiec_p_99          NUMERIC(7,6)  NOT NULL,
    number_95            TEXT          NOT NULL,    -- pass, too high or too low
    number_99            TEXT          NOT NULL,

    christoffersen_p_95  NUMERIC(7,6)  NOT NULL,    -- does one exception make another one the next day more likely?
    christoffersen_p_99  NUMERIC(7,6)  NOT NULL,
    grouping_95          TEXT          NOT NULL,    -- pass, grouped or spread out
    grouping_99          TEXT          NOT NULL,
    both_p_95            NUMERIC(7,6)  NOT NULL,    -- the two questions together
    both_p_99            NUMERIC(7,6)  NOT NULL,

    odd_years            INTEGER       NOT NULL,    -- years whose exceptions past the 95% VaR luck can't explain
    passed_all           BOOLEAN       NOT NULL,    -- every test above, at 95% and 99%, and no odd year
    light_exceptions     INTEGER,                   -- past the 99% VaR in the last 250 days; empty with fewer days
    light                TEXT,                      -- Basel: green (0 to 4), yellow (5 to 9) or red
    es_ratio             NUMERIC(10,4) NOT NULL     -- loss / ES on the worst 2.5% of days; 1 is right. Not a test.
);

-- Never two main methods.
CREATE UNIQUE INDEX IF NOT EXISTS uq_backtest_result_main ON backtest_result (is_main) WHERE is_main;
