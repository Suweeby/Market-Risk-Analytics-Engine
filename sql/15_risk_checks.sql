-- =====================================================================
-- 15_risk_checks.sql : can the Module 3 numbers be trusted?
-- Run as riskdesk_user, after 10_analytics_checks.sql (takes about a minute):
--   psql -U riskdesk_user -d riskdesk -h localhost -f sql/15_risk_checks.sql
-- Read-only. Run it after every "src.risk.portfolio --load" and "src.risk.daily_var --load".
--
-- PASS   nothing found
-- FAIL   a real problem: don't trust the VaR until it is fixed
-- KNOWN  expected, a limit of the model
-- =====================================================================
\set ON_ERROR_STOP on
\pset pager off
\pset footer off
SET default_transaction_read_only = on;
SET work_mem = '64MB';

\echo
\echo '=== Module 3 checks (about a minute) ==='
WITH RECURSIVE
days AS MATERIALIZED (
    SELECT trade_date, lag(trade_date) OVER (ORDER BY trade_date) AS day_before FROM dim_date WHERE is_trading_day
),
held AS MATERIALIZED (
    SELECT p.*, f.settle_price, f.lot_size, e.close_price
    FROM portfolio_position p
    LEFT JOIN fact_fno_daily f ON f.trade_date = p.as_of AND f.instrument_id = p.instrument_id
    LEFT JOIN fact_eq_daily  e ON e.trade_date = p.as_of AND e.instrument_id = p.instrument_id
),
market AS MATERIALIZED (SELECT trade_date, settle_price AS future_price FROM v_nifty_future),
usual  AS MATERIALIZED (SELECT * FROM v_nifty_put),
nearby AS MATERIALIZED (SELECT * FROM v_similar_put),
pnl    AS MATERIALIZED (SELECT * FROM v_position_pnl),
totals AS MATERIALIZED (SELECT * FROM v_portfolio_pnl),

-- ---------- the put ----------
-- Look every price up again in NSE's data: is it one contract, the day before and today?
usual_again AS (
    SELECT u.trade_date, u.held_strike, u.held_before, u.held_now, u.daily_move, y.strike_price,
           m.future_price, b.settle_price AS before_again, n.settle_price AS now_again
    FROM days d
    JOIN usual u USING (trade_date)
    JOIN usual y  ON y.trade_date = d.day_before
    JOIN market m ON m.trade_date = d.day_before
    LEFT JOIN fact_fno_daily b ON b.trade_date = d.day_before AND b.instrument_id = y.instrument_id
    LEFT JOIN LATERAL (
        -- The month identifies the contract, because NSE sometimes moves an expiry date. The monthly put
        -- expires with a future.
        SELECT f.settle_price
        FROM dim_instrument i
        JOIN fact_fno_daily f ON f.trade_date = u.trade_date AND f.instrument_id = i.instrument_id
        WHERE i.symbol = 'NIFTY' AND i.instrument_type = 'OPTIDX' AND i.option_type = 'PE' AND i.strike_price = y.strike_price
          AND date_trunc('month', i.expiry_date) = date_trunc('month', y.expiry_date)
          AND EXISTS (SELECT 1 FROM dim_instrument x JOIN fact_fno_daily g USING (instrument_id)
                      WHERE x.symbol = 'NIFTY' AND x.instrument_type = 'FUTIDX' AND x.expiry_date = i.expiry_date
                        AND g.trade_date = u.trade_date)
    ) n ON TRUE
),
nearby_again AS MATERIALIZED (
    SELECT s.trade_date, s.held_before, s.held_now, s.daily_move, m.future_price, b.volume,
           b.settle_price AS before_again, n.settle_price AS now_again
    FROM nearby s
    JOIN days d USING (trade_date)
    JOIN market m ON m.trade_date = d.day_before
    LEFT JOIN dim_instrument i ON i.symbol = 'NIFTY' AND i.instrument_type = 'OPTIDX' AND i.option_type = 'PE'
                              AND i.expiry_date = s.expiry_date AND i.strike_price = s.strike_price
    LEFT JOIN fact_fno_daily b ON b.trade_date = d.day_before AND b.instrument_id = i.instrument_id
    LEFT JOIN fact_fno_daily n ON n.trade_date = s.trade_date AND n.instrument_id = i.instrument_id
    WHERE s.is_similar
),
put AS (
    SELECT (SELECT count(*) FROM usual u
             WHERE NOT EXISTS (SELECT 1 FROM dim_instrument i JOIN fact_fno_daily f USING (instrument_id)
                               WHERE i.symbol = 'NIFTY' AND i.instrument_type = 'FUTIDX'
                                 AND i.expiry_date = u.expiry_date AND f.trade_date = u.trade_date))         AS not_monthly,
           (SELECT count(*) FROM usual_again
             WHERE (held_strike, held_before, held_now) IS DISTINCT FROM (strike_price, before_again, now_again)
                OR coalesce(abs(daily_move - (now_again - before_again) / future_price) > 0.0000001, TRUE))  AS usual_differs,
           (SELECT count(*) FROM nearby_again
             WHERE (held_before, held_now) IS DISTINCT FROM (before_again, now_again)
                OR coalesce(abs(daily_move - (now_again - before_again) / future_price) > 0.0000001, TRUE))  AS nearby_differs,
           (SELECT count(*) FROM nearby WHERE NOT is_similar AND trade_date <= (SELECT max(as_of) FROM held)
                                          AND trade_date > (SELECT min(trade_date) FROM days))               AS no_similar,
           (SELECT count(*) FROM nearby_again WHERE volume < 100)                                            AS thin,
           (SELECT count(*) FROM pnl JOIN held h USING (holding)
             WHERE pnl.kind = 'put' AND pnl.pnl < -h.value)                                                  AS costlier
),

-- ---------- the portfolio ----------
portfolio AS (
    SELECT (SELECT coalesce(sum(value), 0) <> 100000000 FROM held)::int                                      AS not_10_crore,
           (SELECT count(*) FROM held WHERE kind IN ('future', 'put')
                                        AND coalesce(quantity % lot_size <> 0, TRUE))                        AS part_lots,
           (SELECT count(*) FROM held WHERE kind <> 'cash'
                                        AND price IS DISTINCT FROM coalesce(settle_price, close_price))      AS other_price,
           (SELECT count(*) FROM held WHERE as_of <> (SELECT max(trade_date) FROM days))                     AS old_prices
),

-- ---------- the replay ----------
replay AS (
    SELECT (SELECT count(*) FROM pnl WHERE pnl IS NULL)                                                      AS no_move,
           (SELECT count(*) FROM days d
             LEFT JOIN totals t USING (trade_date)
             LEFT JOIN (SELECT trade_date, sum(pnl) AS pnl, count(*) AS positions FROM pnl GROUP BY trade_date) p USING (trade_date)
             WHERE d.day_before IS NOT NULL AND d.trade_date <= (SELECT max(as_of) FROM held)
               AND (t.pnl IS DISTINCT FROM p.pnl
                    OR t.pnl IS DISTINCT FROM t.shares_pnl + t.gold_pnl + t.future_pnl + t.put_pnl
                    OR p.positions <> (SELECT count(*) FROM held WHERE kind <> 'cash')))                     AS wrong_total
),

-- ---------- the saved VaR ----------
-- The main VaR of the newest day once more, without Python: follow the size of the days with EWMA,
-- rescale every past day to today's size, and read the VaR off the list.
numbered AS MATERIALIZED (
    SELECT row_number() OVER (ORDER BY trade_date) AS day_no, trade_date, pnl::float8 AS pnl FROM totals
),
size AS (
    SELECT 1::bigint AS day_no, (SELECT avg(pnl * pnl) FROM numbered WHERE day_no <= 75) AS variance
    UNION ALL
    SELECT s.day_no + 1, 0.94 * s.variance + 0.06 * n.pnl * n.pnl FROM size s JOIN numbered n USING (day_no)
),
rescaled AS (
    SELECT n.trade_date, x.scale, n.pnl * x.scale AS pnl,
           row_number() OVER (ORDER BY n.pnl * x.scale) AS worst_no
    FROM numbered n JOIN size s USING (day_no),
    LATERAL (SELECT sqrt((SELECT variance FROM size ORDER BY day_no DESC LIMIT 1) / s.variance) AS scale) x
),
again AS (
    SELECT -percentile_cont(0.05) WITHIN GROUP (ORDER BY pnl)                        AS var_95,
           -percentile_cont(0.01) WITHIN GROUP (ORDER BY pnl)                        AS var_99,
           -avg(pnl) FILTER (WHERE worst_no <= (SELECT count(*) * 25 / 1000 FROM numbered)) AS es_975,
           count(*) > 250                                                            AS enough      -- fewer days have no VaR
    FROM rescaled
),
-- Its parts once more. The slope of a holding against the total is the share of the total's moves that it causes.
parts_again AS (
    SELECT p.holding,
           regr_slope(p.pnl * r.scale, r.pnl) * (SELECT var_95 FROM again)                                    AS part_var_95,
           -avg(p.pnl * r.scale) FILTER (WHERE r.worst_no <= (SELECT count(*) * 25 / 1000 FROM numbered))     AS part_es_975
    FROM pnl p JOIN rescaled r USING (trade_date)
    GROUP BY p.holding
),
-- The VaR of each holding alone: the same rule, but with the holding's own sizes. EWMA is written as one sum here,
-- in which a day counts 0.94 times as much with every day that passes.
own_size AS (
    SELECT holding, day_no, pnl, power(0.94::float8, day_no - 1)
           * (avg(pnl * pnl) FILTER (WHERE day_no <= 75) OVER (PARTITION BY holding)
              + 0.06 * coalesce(sum(pnl * pnl / power(0.94::float8, day_no)) OVER (PARTITION BY holding ORDER BY day_no
                                                                                  ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING), 0)) AS variance
    FROM (SELECT p.holding, n.day_no, p.pnl::float8 AS pnl FROM pnl p JOIN numbered n USING (trade_date)) AS one
),
own_again AS (
    SELECT holding, -percentile_cont(0.05) WITHIN GROUP (ORDER BY pnl / sqrt(variance))
                    * sqrt(max(0.94 * variance + 0.06 * pnl * pnl) FILTER (WHERE day_no = (SELECT max(day_no) FROM numbered)))     AS own_var_95
    FROM own_size
    GROUP BY holding
),
saved AS (
    SELECT CASE WHEN enough THEN (SELECT count(*) FROM numbered n
                                   LEFT JOIN (SELECT as_of, count(*) AS methods, count(*) FILTER (WHERE is_main) AS main
                                              FROM daily_var GROUP BY as_of) v ON v.as_of = n.trade_date
                                   WHERE n.day_no > 250 AND (v.methods, v.main) IS DISTINCT FROM (8::bigint, 1::bigint))
                              + (SELECT count(DISTINCT as_of) FROM daily_var WHERE as_of > (SELECT max(trade_date) FROM numbered))
                ELSE 0 END                                                                                   AS incomplete,
           CASE WHEN enough THEN (SELECT count(*) FROM (SELECT max(trade_date) AS as_of FROM numbered) n
                                   LEFT JOIN daily_var v ON v.as_of = n.as_of AND v.is_main
                                   WHERE coalesce(greatest(abs(v.var_95 - a.var_95), abs(v.var_99 - a.var_99),
                                                           abs(v.es_975 - a.es_975)) > 1, TRUE))
                ELSE 0 END                                                                                   AS differs,
           CASE WHEN enough THEN (SELECT count(*) FROM (parts_again JOIN own_again USING (holding)) g
                                   FULL JOIN var_driver d USING (holding)
                                   WHERE coalesce(greatest(abs(d.own_var_95 - g.own_var_95), abs(d.part_var_95 - g.part_var_95),
                                                           abs(d.part_es_975 - g.part_es_975)) > 1, TRUE)
                                      OR d.as_of <> (SELECT max(trade_date) FROM numbered))
                ELSE 0 END                                                                                   AS parts_differ
    FROM again a
)

SELECT check_no AS no, area, check_name AS check, found,
       CASE WHEN found = 0 THEN 'PASS' WHEN known THEN 'KNOWN' ELSE 'FAIL' END AS result,
       CASE WHEN found = 0 THEN '' ELSE note END AS what_it_means
FROM put u, portfolio p, replay r, saved v,
LATERAL (VALUES
    ( 1, 'put',       'Usual put does not expire with a NIFTY future',    u.not_monthly,    FALSE, 'A weekly put was chosen, or none'),
    ( 2, 'put',       'Usual put''s move is not one contract''s move',    u.usual_differs,  FALSE, 'Two different puts were compared'),
    ( 3, 'put',       'Similar put''s move is not one contract''s move',  u.nearby_differs, FALSE, 'Two different puts were compared'),
    ( 4, 'portfolio', 'Values do not add up to Rs 10 crore',              p.not_10_crore,   FALSE, 'Run  python -m src.risk.portfolio --load'),
    ( 5, 'portfolio', 'Future or put is not in whole lots',               p.part_lots,      FALSE, 'NSE changed the lot size: run  python -m src.risk.portfolio --load'),
    ( 6, 'portfolio', 'Price is not NSE''s price that day',               p.other_price,    FALSE, 'Prices were reloaded: run  python -m src.risk.portfolio --load'),
    ( 7, 'portfolio', 'Not priced on the newest day',                     p.old_prices,     FALSE, 'Run  python -m src.risk.portfolio --load,  then daily_var --load'),
    ( 8, 'replay',    'Position without a move on some day',              r.no_move,        FALSE, 'The day''s total is empty: hold something that traded every day'),
    ( 9, 'replay',    'Holdings do not add up to the day''s total',       r.wrong_total,    FALSE, 'The view drops or repeats a position'),
    (10, 'VaR',       'Day without all 8 methods and one main number',    v.incomplete,     FALSE, 'Run  python -m src.risk.daily_var --load'),
    (11, 'VaR',       'Main VaR differs from a second calculation',       v.differs,        FALSE, 'Portfolio or prices changed: run  python -m src.risk.daily_var --load'),
    (12, 'VaR',       'Holding''s part differs from a second calculation', v.parts_differ,  FALSE, 'Portfolio or prices changed: run  python -m src.risk.daily_var --load'),
    (13, 'put',       'Days without a put like the one held',             u.no_similar,     TRUE,  'The usual put is replayed instead'),
    (14, 'put',       'Similar puts that traded under 100 lots',          u.thin,           TRUE,  'Their prices are less reliable'),
    (15, 'put',       'Replayed put lost more than ours is worth',        u.costlier,       TRUE,  'It was dearer than ours. Nearly always on days when the market rose')
) AS checks (check_no, area, check_name, found, known, note)
ORDER BY check_no;
