-- =====================================================================
-- 11_nifty_put.sql : what would a NIFTY put have gained or lost each day?
-- Run as riskdesk_user:
--   psql -U riskdesk_user -d riskdesk -h localhost -f sql/11_nifty_put.sql
-- Needs v_nifty_future (06). Creates one view and changes no data. Safe to re-run.
--
-- A put is insurance: it gains when NIFTY falls. The portfolio holds one that
-- starts paying about 5% below the market and has one to two months left.
-- No single contract looks like that for five years, so at every close we pick
-- the one that does, and compare THAT SAME contract with its price a day later.
--
-- Which put: next month's expiry (the month after the future we hold), and the
-- strike nearest to 95% of the future's price. Only strikes that are a multiple
-- of 100 and traded that day: in-between strikes trade little, and NSE's price
-- for them is sometimes wrong (strike 23350 on 5 Mar 2026: 38.15, with 173.65
-- and 185.80 on either side).
--
-- Only real NSE prices are used, no option formula. daily_move is measured
-- against the future's price, because Rs 100 meant more when NIFTY was at
-- 17,000 than at 25,000. Rupee profit = units held x future's price x daily_move.
-- =====================================================================
\set ON_ERROR_STOP on

CREATE OR REPLACE VIEW v_nifty_put AS
WITH market AS (
    SELECT trade_date,
           settle_price                                    AS future_price,
           (contract_month + interval '1 month')::date     AS put_month,
           lead(trade_date) OVER (ORDER BY trade_date)     AS next_day
    FROM v_nifty_future
),
puts AS MATERIALIZED (
    -- Monthly puts only. NIFTY futures are never weekly, so the monthly put is the one that expires
    -- on the same date as a future listed that day. "The last expiry of the month" is not enough: in
    -- March 2025 NSE listed a weekly put for 30 April, after the monthly one on 24 April.
    -- Month and strike identify a put, so it stays the same contract even when NSE moves its expiry date.
    SELECT f.trade_date, f.instrument_id, f.settle_price, f.volume, d.expiry_date, d.strike_price,
           date_trunc('month', d.expiry_date)::date        AS put_month
    FROM fact_fno_daily f
    JOIN dim_instrument d USING (instrument_id)
    WHERE d.symbol = 'NIFTY' AND d.instrument_type = 'OPTIDX' AND d.option_type = 'PE'
      AND d.expiry_date <= f.trade_date + 75      -- enough to reach next month's expiry
      AND (f.trade_date, d.expiry_date) IN (
          SELECT f.trade_date, d.expiry_date
          FROM fact_fno_daily f JOIN dim_instrument d USING (instrument_id)
          WHERE d.symbol = 'NIFTY' AND d.instrument_type = 'FUTIDX')
),
chosen AS (
    -- DISTINCT ON keeps the first row of each day: the strike nearest to 95%.
    SELECT DISTINCT ON (m.trade_date)
           m.trade_date, m.next_day, m.future_price, p.put_month, p.instrument_id,
           p.expiry_date, p.strike_price, p.settle_price
    FROM market m
    JOIN puts p USING (trade_date, put_month)
    WHERE p.volume > 0 AND p.settle_price IS NOT NULL AND p.strike_price % 100 = 0
    ORDER BY m.trade_date, abs(p.strike_price - 0.95 * m.future_price), p.strike_price
),
followed AS (
    -- The same contract at the next close, whatever is chosen on that day.
    SELECT c.*, n.settle_price AS next_price
    FROM chosen c
    LEFT JOIN puts n ON n.trade_date = c.next_day AND n.put_month = c.put_month AND n.strike_price = c.strike_price
)
SELECT m.trade_date,
       -- the put chosen at this day's close
       f.instrument_id,
       f.expiry_date,
       f.strike_price,
       m.future_price,
       f.settle_price,
       -- the put chosen the day before, and what it did today
       lag(f.strike_price) OVER by_day                     AS held_strike,
       lag(f.settle_price) OVER by_day                     AS held_before,
       lag(f.next_price)   OVER by_day                     AS held_now,
       round(lag((f.next_price - f.settle_price) / f.future_price) OVER by_day, 8) AS daily_move
FROM market m
LEFT JOIN followed f USING (trade_date)     -- a day without a usable put stays visible, with empty columns
WINDOW by_day AS (ORDER BY m.trade_date);
