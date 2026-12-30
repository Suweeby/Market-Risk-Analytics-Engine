-- =====================================================================
-- 13_portfolio_pnl.sql : what would today's portfolio have gained or lost
--                        on each past day?
-- Run as riskdesk_user:
--   psql -U riskdesk_user -d riskdesk -h localhost -f sql/13_portfolio_pnl.sql
-- Needs v_daily_return (08), v_nifty_put (11) and portfolio_position (12).
-- Creates three views and changes no data. Safe to re-run.
--
-- This is a replay, not a history of real trades. We take the positions we hold
-- TODAY and apply every past day's move to them: the NIFTY future fell 6.4% on
-- 4 Jun 2024, so what would that day do to this portfolio? Each day starts again
-- from the same Rs 10 crore, so the days must not be chained into a growth chart.
--
-- profit = exposure x that day's move, for every position.
--
-- A position without a move that day stays visible with an empty profit, and the
-- day's total is then empty too. A total that quietly skips a position would look
-- like a calm day.
-- =====================================================================
\set ON_ERROR_STOP on

-- One row per day: what a put like the one we hold did that day.
--
-- v_nifty_put always takes next month's put, which has one to two months left. The put we hold
-- may be much closer to its end. It is then cheaper and gains less when NIFTY falls, so replaying
-- the longer ones would make the portfolio look safer than it is.
--
-- "Like the one we hold" means, at the close before: days left within 8 of ours, and a strike
-- within 1% of ours, measured against the NIFTY future of the same expiry. Weekly puts count too,
-- because on about half the days no monthly put has the right number of days left. No future
-- expires with a weekly put, so its price is read off the line between the futures around it.
-- The nearest number of days wins, then the nearest strike.
--
-- On a day without such a put, the one from v_nifty_put is used and is_similar is FALSE.
CREATE OR REPLACE VIEW v_similar_put AS
WITH futures AS MATERIALIZED (
    SELECT f.trade_date, d.expiry_date, f.settle_price
    FROM dim_instrument d
    JOIN fact_fno_daily f USING (instrument_id)
    WHERE d.symbol = 'NIFTY' AND d.instrument_type = 'FUTIDX' AND f.settle_price IS NOT NULL
),
held AS MATERIALIZED (
    SELECT d.expiry_date - p.as_of          AS days_left,
           d.strike_price / f.settle_price  AS strike_share
    FROM portfolio_position p
    JOIN dim_instrument d USING (instrument_id)
    JOIN futures f ON f.trade_date = p.as_of AND f.expiry_date = d.expiry_date
    WHERE p.kind = 'put'
),
puts AS MATERIALIZED (
    -- lead() gives the same contract's next price. 20 days fewer, not 8: that price is needed too, and can be days later.
    SELECT f.trade_date, f.settle_price, f.volume, d.expiry_date, d.strike_price,
           d.expiry_date - f.trade_date                 AS days_left,
           lead(f.trade_date)   OVER by_contract        AS next_date,
           lead(f.settle_price) OVER by_contract        AS next_price
    FROM held h
    JOIN dim_instrument d ON d.symbol = 'NIFTY' AND d.instrument_type = 'OPTIDX' AND d.option_type = 'PE'
                         AND d.strike_price % 100 = 0
    JOIN fact_fno_daily f USING (instrument_id)
    WHERE f.settle_price IS NOT NULL
      AND d.expiry_date - f.trade_date BETWEEN h.days_left - 20 AND h.days_left + 8
    WINDOW by_contract AS (PARTITION BY f.instrument_id ORDER BY f.trade_date)
),
around AS (
    -- For every day and put expiry, the futures around it: [1] is the last one up to that date, or the first one after it.
    SELECT p.trade_date, p.expiry_date,
           (array_agg(f.expiry_date  ORDER BY f.expiry_date DESC) FILTER (WHERE f.expiry_date <= p.expiry_date))[1] AS date_before,
           (array_agg(f.settle_price ORDER BY f.expiry_date DESC) FILTER (WHERE f.expiry_date <= p.expiry_date))[1] AS price_before,
           (array_agg(f.expiry_date  ORDER BY f.expiry_date)      FILTER (WHERE f.expiry_date >  p.expiry_date))[1] AS date_after,
           (array_agg(f.settle_price ORDER BY f.expiry_date)      FILTER (WHERE f.expiry_date >  p.expiry_date))[1] AS price_after
    FROM (SELECT DISTINCT trade_date, expiry_date FROM puts) p
    JOIN futures f USING (trade_date)
    GROUP BY p.trade_date, p.expiry_date
),
forwards AS MATERIALIZED (
    -- With a future on one side only, the line can't be drawn: use that future's price.
    SELECT trade_date, expiry_date,
           coalesce(price_before + (price_after - price_before) * (expiry_date - date_before) / (date_after - date_before),
                    price_before, price_after)          AS forward_price
    FROM around
),
matches AS MATERIALIZED (
    SELECT p.*, abs(p.days_left - h.days_left)          AS days_off,
           abs(p.strike_price / w.forward_price - h.strike_share) AS strike_off
    FROM puts p
    JOIN forwards w USING (trade_date, expiry_date)
    CROSS JOIN held h
    WHERE p.volume > 0
      AND abs(p.days_left - h.days_left) <= 8
      AND abs(p.strike_price / w.forward_price - h.strike_share) <= 0.01
),
market AS (
    SELECT trade_date, settle_price AS future_price, lead(trade_date) OVER (ORDER BY trade_date) AS next_day
    FROM v_nifty_future
),
similar_put AS (
    -- DISTINCT ON keeps the first row of each day: the put that is most like ours.
    SELECT DISTINCT ON (m.next_day)
           m.next_day                                   AS trade_date,
           p.expiry_date, p.strike_price, p.days_left,
           p.settle_price                               AS held_before,
           p.next_price                                 AS held_now,
           round((p.next_price - p.settle_price) / m.future_price, 8) AS daily_move
    FROM market m
    JOIN matches p ON p.trade_date = m.trade_date AND p.next_date = m.next_day
    ORDER BY m.next_day, p.days_off, p.strike_off, p.expiry_date, p.strike_price
)
SELECT u.trade_date,
       s.trade_date IS NOT NULL             AS is_similar,
       s.expiry_date, s.strike_price, s.days_left, s.held_before, s.held_now,       -- empty when is_similar is FALSE
       coalesce(s.daily_move, u.daily_move) AS daily_move
FROM v_nifty_put u
LEFT JOIN similar_put s USING (trade_date);

-- One row per position per day. Cash is left out: it never moves.
CREATE OR REPLACE VIEW v_position_pnl AS
WITH days AS (
    -- The first day in the database has nothing to be compared with.
    SELECT trade_date
    FROM dim_date
    WHERE is_trading_day
      AND trade_date > (SELECT min(trade_date) FROM dim_date WHERE is_trading_day)
),
moves AS (
    -- ARRAY(...) hands Postgres the list of symbols first. With an ordinary join it can
    -- work out the returns of all 3,000 shares first, which is far slower.
    SELECT current_symbol AS holding, trade_date, simple_return AS daily_move, NULL::boolean AS is_similar
    FROM v_daily_return
    WHERE current_symbol = ANY (ARRAY(SELECT holding FROM portfolio_position WHERE kind IN ('share', 'gold')))
    UNION ALL
    SELECT p.holding, f.trade_date, f.daily_return, NULL
    FROM portfolio_position p CROSS JOIN v_nifty_future f
    WHERE p.kind = 'future'
    UNION ALL
    SELECT p.holding, n.trade_date, n.daily_move, n.is_similar
    FROM portfolio_position p CROSS JOIN v_similar_put n
    WHERE p.kind = 'put'
)
SELECT d.trade_date,
       p.holding,
       p.kind,
       p.sector,
       p.exposure,
       m.daily_move,
       round(p.exposure * m.daily_move, 2) AS pnl,      -- rupees; negative = loss
       m.is_similar                                     -- the put only: FALSE = no put like ours that day
FROM portfolio_position p
JOIN days d ON d.trade_date <= p.as_of
LEFT JOIN moves m ON m.holding = p.holding AND m.trade_date = d.trade_date
WHERE p.kind <> 'cash';

-- One row per day: the whole portfolio, and where the profit came from.
CREATE OR REPLACE VIEW v_portfolio_pnl AS
SELECT trade_date,
       CASE WHEN count(pnl) = count(*) THEN sum(pnl) END AS pnl,
       sum(pnl) FILTER (WHERE kind = 'share')            AS shares_pnl,
       sum(pnl) FILTER (WHERE kind = 'gold')             AS gold_pnl,
       sum(pnl) FILTER (WHERE kind = 'future')           AS future_pnl,
       sum(pnl) FILTER (WHERE kind = 'put')              AS put_pnl,
       count(*) - count(pnl)                             AS positions_without_move
FROM v_position_pnl
GROUP BY trade_date;
