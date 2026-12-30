-- =====================================================================
-- 16_backtest.sql : did the next day lose more than the VaR said?
-- Run as riskdesk_user:
--   psql -U riskdesk_user -d riskdesk -h localhost -f sql/16_backtest.sql
-- Needs v_portfolio_pnl (13) and daily_var (14).
-- Creates one view and changes no data. Safe to re-run.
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
