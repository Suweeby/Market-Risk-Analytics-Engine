-- =====================================================================
-- 09_rolling_risk.sql : how wild has each share been lately, and how far
--                       is it below its best price?
-- Run as riskdesk_user:
--   psql -U riskdesk_user -d riskdesk -h localhost -f sql/09_rolling_risk.sql
-- Needs v_nifty_future (06) and v_daily_return (08). Creates one view and
-- changes no data. Safe to re-run.
--
-- Volatility: the usual size of a daily move (standard deviation of the log
--   returns) over the last 20, 60 or 250 trading days, about a month, a quarter
--   and a year. Shown per year: 0.25 means 25%. To go back to one day, divide
--   by sqrt(250). NSE has about 250 trading days a year.
--   It is NULL when under 90% of those days have a return (18, 54 or 225), so a
--   share that was away for months doesn't get a number based on a few days.
-- Drawdown: today's price against the highest close so far. -0.30 means 30%
--   below it. "So far" starts in December 2021, where our data starts.
--   Dividends and rights issues are not adjusted, so they count as falls.
--
-- To compare a share with the market, use the fund NIFTYBEES, not NIFTY FUT. A
-- future also pays the price gap at every monthly switch, about 5.5% a year, so
-- its drawdown is deeper than the market's fall. That is a real cost of holding it.
-- =====================================================================
\set ON_ERROR_STOP on

CREATE OR REPLACE VIEW v_rolling_risk AS
WITH trading_days AS (
    -- Numbering the market's days lets a window mean "the last 20 trading days",
    -- even for a share that missed some of them.
    SELECT trade_date, row_number() OVER (ORDER BY trade_date) AS day_number
    FROM dim_date
    WHERE is_trading_day
),
moves AS (
    SELECT security_id, current_symbol, trade_date, adj_close, log_return
    FROM v_daily_return
    UNION ALL
    -- The NIFTY future, because the portfolio will hold it. No share has security_id 0.
    SELECT 0, 'NIFTY FUT', trade_date, continuous_price, log_return
    FROM v_nifty_future
),
measured AS (
    SELECT m.*,
           count(log_return)       OVER last_20  AS days_20,
           count(log_return)       OVER last_60  AS days_60,
           count(log_return)       OVER last_250 AS days_250,
           stddev_samp(log_return) OVER last_20  AS sd_20,
           stddev_samp(log_return) OVER last_60  AS sd_60,
           stddev_samp(log_return) OVER last_250 AS sd_250,
           max(adj_close)          OVER one_share AS peak_close      -- the highest close up to that day
    FROM moves m
    JOIN trading_days t USING (trade_date)
    WINDOW one_share AS (PARTITION BY security_id, current_symbol ORDER BY day_number),
           last_20   AS (one_share RANGE BETWEEN  19 PRECEDING AND CURRENT ROW),
           last_60   AS (one_share RANGE BETWEEN  59 PRECEDING AND CURRENT ROW),
           last_250  AS (one_share RANGE BETWEEN 249 PRECEDING AND CURRENT ROW)
)
SELECT security_id,
       current_symbol,
       trade_date,
       adj_close,
       log_return,
       CASE WHEN days_20  >= 18  THEN round(sd_20  * sqrt(250.0), 6) END AS vol_20d,
       CASE WHEN days_60  >= 54  THEN round(sd_60  * sqrt(250.0), 6) END AS vol_60d,
       CASE WHEN days_250 >= 225 THEN round(sd_250 * sqrt(250.0), 6) END AS vol_250d,
       peak_close,
       round(adj_close / peak_close - 1, 6)                              AS drawdown,
       round(min(adj_close / peak_close - 1) OVER (PARTITION BY security_id, current_symbol
                                                   ORDER BY trade_date), 6) AS worst_drawdown  -- up to that day
FROM measured;
