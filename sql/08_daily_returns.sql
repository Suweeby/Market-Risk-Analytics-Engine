-- =====================================================================
-- 08_daily_returns.sql : how much each share moved each day
-- Run as riskdesk_user:
--   psql -U riskdesk_user -d riskdesk -h localhost -f sql/08_daily_returns.sql
-- Needs v_adjusted_price (07). Creates one view and changes no data. Safe to re-run.
--
-- A return is only filled in when it is a true one-day move. Otherwise it is
-- NULL (never 0, which would mean "the price didn't move") and why_no_return
-- says why:
--   first day       nothing to compare with
--   gap             the share didn't trade in the EQ series on the trading day
--                   before, so the change covers several days
--   not adjusted    a rights issue, or a demerger we couldn't estimate
-- Dividends are not added back, so a return is slightly too low on dividend days.
-- =====================================================================
\set ON_ERROR_STOP on

CREATE OR REPLACE VIEW v_daily_return AS
WITH trading_days AS (
    -- The trading day before each trading day, so weekends and holidays are not gaps.
    SELECT trade_date, lag(trade_date) OVER (ORDER BY trade_date) AS day_before
    FROM dim_date
    WHERE is_trading_day
),
prices AS (
    -- current_symbol adds nothing to the grouping (one security has one), but naming it
    -- here lets Postgres filter by symbol first, instead of working out every share.
    SELECT security_id, current_symbol, trade_date, adj_close,
           lag(adj_close)  OVER one_share AS last_close,
           lag(trade_date) OVER one_share AS last_day
    FROM v_adjusted_price
    WINDOW one_share AS (PARTITION BY security_id, current_symbol ORDER BY trade_date)
),
not_adjusted AS (
    SELECT DISTINCT s.security_id, a.ex_date
    FROM corporate_action a
    JOIN v_security s USING (symbol)
    WHERE a.factor IS NULL
),
checked AS (
    SELECT p.*,
           CASE WHEN p.last_day IS NULL            THEN 'first day'
                WHEN p.last_day <> t.day_before    THEN 'gap'
                WHEN n.ex_date IS NOT NULL         THEN 'not adjusted' END AS why_no_return
    FROM prices p
    JOIN trading_days t USING (trade_date)
    LEFT JOIN not_adjusted n ON n.security_id = p.security_id AND n.ex_date = p.trade_date
)
SELECT security_id,
       current_symbol,
       trade_date,
       adj_close,
       CASE WHEN why_no_return IS NULL THEN round(adj_close / last_close - 1, 8)  END AS simple_return,
       CASE WHEN why_no_return IS NULL THEN round(ln(adj_close / last_close), 8)  END AS log_return,
       why_no_return
FROM checked;
