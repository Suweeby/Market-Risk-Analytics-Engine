-- =====================================================================
-- 07_adjusted_prices.sql : share prices without the jumps from splits,
--                          bonuses and demergers
-- Run as riskdesk_user, then fill the table:
--   psql -U riskdesk_user -d riskdesk -h localhost -f sql/07_adjusted_prices.sql
--   python -m src.ingest.actions --load
-- Needs v_security (05). Never changes the original prices. Safe to re-run.
--
-- Reliance closed at 2,655.70, gave 1 free share per share held, and closed at
-- 1,334.35 the next day. Nobody lost half their money. Multiplying every older
-- price by the factor 0.5 makes the two days comparable.
--
-- NOT adjusted: dividends and rights issues. Those drops stay in the prices.
-- =====================================================================
\set ON_ERROR_STOP on

-- One row per action. Filled by src/ingest/actions.py from NSE's daily reports.
CREATE TABLE IF NOT EXISTS corporate_action (
    symbol    TEXT           NOT NULL,      -- the symbol used on that day
    ex_date   DATE           NOT NULL,      -- first day at the new price
    kind      TEXT           NOT NULL CHECK (kind IN ('split', 'bonus', 'demerger', 'rights')),
    factor    NUMERIC(14,10) CHECK (factor > 0),    -- multiply older prices by this; NULL = not adjusted
    source    TEXT           NOT NULL,      -- NSE's own words, or why it was corrected
    PRIMARY KEY (symbol, ex_date, kind)
);

CREATE OR REPLACE VIEW v_adjusted_price AS
WITH actions AS (
    -- SQL can add up a column but not multiply one. Adding logarithms does the same job:
    -- exp(ln(0.5) + ln(0.2)) = 0.5 * 0.2. Here: a split and a bonus on the same day.
    SELECT s.security_id, a.ex_date, sum(ln(a.factor)) AS log_factor
    FROM corporate_action a
    JOIN v_security s USING (symbol)
    WHERE a.factor IS NOT NULL
    GROUP BY s.security_id, a.ex_date
),
periods AS (
    -- From one action to the next the factor is constant. It includes that next action and
    -- every later one, because a price from 2022 must be adjusted for all of them.
    SELECT security_id,
           coalesce(lag(ex_date) OVER (PARTITION BY security_id ORDER BY ex_date), '-infinity') AS from_day,
           ex_date                                                                              AS until_day,
           exp(sum(log_factor) OVER (PARTITION BY security_id ORDER BY ex_date DESC))           AS factor
    FROM actions
)
SELECT s.security_id,
       s.current_symbol,
       f.instrument_id,
       f.trade_date,
       f.close_price,                                                  -- as NSE published it
       round(coalesce(p.factor, 1), 10)                  AS adj_factor, -- 1 = no action since that day
       round(f.open_price  * coalesce(p.factor, 1), 6)   AS adj_open,
       round(f.high_price  * coalesce(p.factor, 1), 6)   AS adj_high,
       round(f.low_price   * coalesce(p.factor, 1), 6)   AS adj_low,
       round(f.close_price * coalesce(p.factor, 1), 6)   AS adj_close
FROM fact_eq_daily f
JOIN v_security s USING (instrument_id)
LEFT JOIN periods p ON p.security_id = s.security_id
                   AND f.trade_date >= p.from_day
                   AND f.trade_date <  p.until_day;
