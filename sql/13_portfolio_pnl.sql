-- =====================================================================
-- 13_portfolio_pnl.sql : what would today's portfolio have gained or lost
--                        on each past day?
-- Run as riskdesk_user:
--   psql -U riskdesk_user -d riskdesk -h localhost -f sql/13_portfolio_pnl.sql
-- Needs v_daily_return (08), v_nifty_put (11) and portfolio_position (12).
-- Creates two views and changes no data. Safe to re-run.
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
    SELECT current_symbol AS holding, trade_date, simple_return AS daily_move
    FROM v_daily_return
    WHERE current_symbol = ANY (ARRAY(SELECT holding FROM portfolio_position WHERE kind IN ('share', 'gold')))
    UNION ALL
    SELECT p.holding, f.trade_date, f.daily_return
    FROM portfolio_position p CROSS JOIN v_nifty_future f
    WHERE p.kind = 'future'
    UNION ALL
    SELECT p.holding, n.trade_date, n.daily_move
    FROM portfolio_position p CROSS JOIN v_nifty_put n
    WHERE p.kind = 'put'
)
SELECT d.trade_date,
       p.holding,
       p.kind,
       p.sector,
       p.exposure,
       m.daily_move,
       round(p.exposure * m.daily_move, 2) AS pnl       -- rupees; negative = loss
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
