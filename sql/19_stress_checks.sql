-- =====================================================================
-- 19_stress_checks.sql : can the Module 5 results be trusted?
-- Run as riskdesk_user, after 17_backtest_checks.sql (takes about half a minute):
--   psql -U riskdesk_user -d riskdesk -h localhost -f sql/19_stress_checks.sql
-- Read-only. Run it after every "src.stress.save --load".
--
-- The Greeks and the made-up shocks are worked out a second time here, without the Python code.
-- Two things can't be: crashes from before December 2021, because their prices are not in the
-- database, and the put's split into NIFTY, time and volatility. For the split, checks 9 and 11
-- look at what must be true if it is right.
--
-- PASS   nothing found
-- FAIL   a real problem: don't trust the results until it is fixed
-- KNOWN  a limit of the method. The results are as good as the prices allow.
-- =====================================================================
\set ON_ERROR_STOP on
\pset pager off
\pset footer off
SET default_transaction_read_only = on;

\echo
\echo '=== Module 5 checks (about half a minute) ==='
WITH
-- The shocks of src/stress/shocks.py. Change one there, and it must change here too.
shocks (test, nifty, stretch, sector, sector_move) AS (VALUES
    ('NIFTY falls 5%',                     -0.05::float8, 1.0::float8, NULL,    NULL::float8),
    ('NIFTY falls 10%',                    -0.10,         1.0,         NULL,    NULL),
    ('NIFTY falls 15%',                    -0.15,         1.0,         NULL,    NULL),
    ('NIFTY falls 20%',                    -0.20,         1.0,         NULL,    NULL),
    ('Volatility up 40%',                   0,            1.4,         NULL,    NULL),
    ('NIFTY falls 10%, volatility up 40%', -0.10,         1.4,         NULL,    NULL),
    ('Banks fall 15%',                      NULL,         1.0,         'Banks', -0.15),
    ('Gold falls 10%',                      NULL,         1.0,         'Gold',  -0.10)
),
held     AS MATERIALIZED (SELECT holding, kind, sector, as_of, exposure::float8 AS exposure FROM portfolio_position WHERE kind <> 'cash'),
stress   AS MATERIALIZED (SELECT * FROM stress_result),
causes   AS MATERIALIZED (SELECT * FROM pnl_attribution),
nifty    AS MATERIALIZED (SELECT trade_date, daily_return::float8 AS move FROM v_nifty_future WHERE daily_return IS NOT NULL),
replayed AS MATERIALIZED (SELECT trade_date, holding, daily_move::float8 AS move, pnl::float8 AS pnl, is_similar FROM v_position_pnl),

-- ---------- beta, and how far NIFTY falls when one sector falls ----------
betas AS MATERIALIZED (
    SELECT holding, CASE h.kind WHEN 'future' THEN 1 ELSE regr_slope(r.move, n.move) END AS beta
    FROM replayed r JOIN nifty n USING (trade_date) JOIN held h USING (holding)
    WHERE h.kind <> 'put'
    GROUP BY holding, h.kind
),
baskets AS (        -- each day's move of our shares in the sector, and of our other shares
    SELECT s.test, r.trade_date, n.move AS nifty,
           sum(h.exposure * r.move) FILTER (WHERE h.sector =  s.sector) / sum(h.exposure) FILTER (WHERE h.sector =  s.sector) AS inside,
           sum(h.exposure * r.move) FILTER (WHERE h.sector <> s.sector) / sum(h.exposure) FILTER (WHERE h.sector <> s.sector) AS outside
    FROM shocks s
    JOIN held h ON h.kind = 'share'
    JOIN replayed r USING (holding)
    JOIN nifty n USING (trade_date)
    WHERE s.sector IS NOT NULL
    GROUP BY s.test, r.trade_date, n.move
),
sector_shares AS (  -- the line through two baskets, written out. Gold has no share in it: 0.
    SELECT test, coalesce((covar_pop(nifty, inside) * var_pop(outside) - covar_pop(nifty, outside) * covar_pop(inside, outside))
                          / nullif(var_pop(inside) * var_pop(outside) - covar_pop(inside, outside) ^ 2, 0), 0) AS share
    FROM baskets
    GROUP BY test
),

-- ---------- the put's price after a change, from NSE's price list ----------
our_put AS MATERIALIZED (
    SELECT p.as_of, p.quantity AS units, d.expiry_date, d.expiry_date - p.as_of AS days_left, d.strike_price::float8 AS strike, f.settle_price::float8 AS future
    FROM portfolio_position p
    JOIN dim_instrument d USING (instrument_id)
    JOIN dim_instrument i ON i.symbol = 'NIFTY' AND i.instrument_type = 'FUTIDX' AND i.expiry_date = d.expiry_date
    JOIN fact_fno_daily f ON f.instrument_id = i.instrument_id AND f.trade_date = p.as_of
    WHERE p.kind = 'put'
),
trusted AS MATERIALIZED (           -- each strike whose price can be trusted (TRUSTED_PRICE in src/stress/greeks.py), the lowest one is number 1
    SELECT d.strike_price::float8 AS strike, f.settle_price::float8 AS price, row_number() OVER (ORDER BY d.strike_price) AS no
    FROM our_put o
    JOIN dim_instrument d ON d.symbol = 'NIFTY' AND d.instrument_type = 'OPTIDX' AND d.option_type = 'PE' AND d.expiry_date = o.expiry_date
    JOIN fact_fno_daily f ON f.instrument_id = d.instrument_id AND f.trade_date = o.as_of
    WHERE d.strike_price = o.strike
       OR d.strike_price % 100 = 0 AND f.volume >= 100 AND f.settle_price = f.close_price AND f.settle_price > 0
),
price_list AS MATERIALIZED (        -- each strike with the next one, to draw a line between them
    SELECT strike, price, lead(strike) OVER (ORDER BY strike) AS next_strike, lead(price) OVER (ORDER BY strike) AS next_price
    FROM (SELECT strike, price FROM trusted
          UNION ALL         -- one more strike, 2% of NIFTY below the lowest: the line through the two lowest, drawn further down
          SELECT a.strike - 0.02 * o.future, exp(ln(a.price) - (ln(b.price) - ln(a.price)) / (b.strike - a.strike) * 0.02 * o.future)
          FROM trusted a JOIN trusted b ON (a.no, b.no) = (1, 2) CROSS JOIN our_put o) longer
),
changes AS (
    SELECT test AS change, coalesce(nifty, sector_move * share) AS move, stretch FROM shocks LEFT JOIN sector_shares USING (test)
    UNION ALL
    SELECT v.* FROM our_put o CROSS JOIN LATERAL (VALUES ('now', 0::float8, 1::float8), ('falls', -0.01, 1), ('rises', 0.01, 1), ('volatile', 0, 1.1),
                                                         ('one day', 0, sqrt((o.days_left - 1)::float8 / o.days_left))) AS v
),
prices AS MATERIALIZED (
    SELECT c.change, c.move, l.strike IS NULL AS off_list,
           coalesce(l.price * (l.next_price / l.price) ^ ((c.same_strike - l.strike) / (l.next_strike - l.strike)) * c.stretch * (1 + c.move),
                    c.strike - c.future * (1 + c.move)) AS price
    FROM (SELECT changes.*, o.strike, o.future, o.future * (1 + (o.strike / (o.future * (1 + move)) - 1) / stretch) AS same_strike
          FROM changes CROSS JOIN our_put o) c
    LEFT JOIN price_list l ON c.same_strike >= l.strike AND c.same_strike < l.next_strike
),
put_gains AS (SELECT p.change, p.move, p.off_list, o.units * (p.price - n.price) AS gain FROM prices p CROSS JOIN our_put o JOIN prices n ON n.change = 'now'),

-- ---------- the shocks and the crashes ----------
shocks_again AS (
    SELECT s.test, h.holding, g.move, g.off_list,
           CASE WHEN h.kind = 'put' THEN g.gain
                WHEN h.kind = 'future' OR s.sector IS NULL THEN h.exposure * b.beta * g.move
                WHEN h.sector = s.sector THEN h.exposure * s.sector_move
                ELSE 0 END AS pnl
    FROM shocks s
    JOIN put_gains g ON g.change = s.test
    CROSS JOIN held h
    LEFT JOIN betas b USING (holding)
),
tests AS (
    SELECT (SELECT count(*) FROM (SELECT test, holding FROM (SELECT DISTINCT test FROM stress) t CROSS JOIN held) h
            FULL JOIN stress s USING (test, holding) WHERE h.holding IS NULL OR s.holding IS NULL)           AS wrong_positions,
           (SELECT count(*) FROM shocks FULL JOIN (SELECT DISTINCT test FROM stress WHERE crash_day IS NULL) t USING (test)
            WHERE shocks.nifty IS NULL AND shocks.sector IS NULL OR t.test IS NULL)
         + (SELECT (count(*) = 0)::int FROM stress WHERE crash_day IS NOT NULL)                              AS wrong_tests,
           (SELECT count(*) FROM (SELECT as_of FROM stress UNION ALL SELECT as_of FROM greek_exposure) r
            WHERE r.as_of IS DISTINCT FROM (SELECT max(as_of) FROM held))                                    AS old_portfolio,
           (SELECT count(*) FROM shocks_again a JOIN stress s USING (test, holding)
            WHERE abs(s.pnl - a.pnl) > 1 OR abs(s.nifty_move - a.move) > 0.0000001 OR s.put_estimated <> a.off_list) AS other_shock,
           -- Without a put like ours, crashes.py and the replay each use another put, so only then the put's rupees may differ.
           -- But they must agree that there was none. Check 13 counts these days.
           (SELECT count(*) FROM stress s JOIN held h USING (holding) LEFT JOIN replayed r ON (r.trade_date, r.holding) = (s.crash_day, s.holding)
            WHERE s.crash_day IS NOT NULL AND (abs(s.pnl - r.pnl) > 1 AND NOT (h.kind = 'put' AND s.put_estimated)
               OR h.kind = 'put' AND s.put_estimated = r.is_similar
               OR h.kind = 'future' AND abs(s.pnl - h.exposure * s.nifty_move) > 1))                         AS other_crash,
           (SELECT count(DISTINCT test) FROM stress WHERE put_estimated)                                     AS estimates
),

-- ---------- the Greeks ----------
greeks_again AS (
    SELECT h.holding, b.beta,
           CASE h.kind WHEN 'put' THEN (p.rises - p.falls) / 2 ELSE h.exposure * b.beta / 100 END AS delta,
           CASE h.kind WHEN 'put' THEN p.rises + p.falls ELSE 0 END                               AS gamma,
           CASE h.kind WHEN 'put' THEN p.volatile ELSE 0 END                                      AS vega,
           CASE h.kind WHEN 'put' THEN p.one_day ELSE 0 END                                       AS theta
    FROM held h
    LEFT JOIN betas b USING (holding)
    CROSS JOIN (SELECT max(gain) FILTER (WHERE change = 'falls')    AS falls,    max(gain) FILTER (WHERE change = 'rises')   AS rises,
                       max(gain) FILTER (WHERE change = 'volatile') AS volatile, max(gain) FILTER (WHERE change = 'one day') AS one_day
                FROM put_gains) p
),
greeks AS (
    SELECT count(*) FILTER (WHERE a.holding IS NULL OR g.holding IS NULL)                                    AS wrong_positions,
           count(*) FILTER (WHERE a.holding = g.holding AND (abs(coalesce(g.beta, 0) - coalesce(a.beta, 0)) > 0.00001 OR (g.beta IS NULL) <> (a.beta IS NULL)
               OR greatest(abs(g.delta - a.delta), abs(g.gamma - a.gamma), abs(g.vega - a.vega), abs(g.theta - a.theta)) > 1)) AS other_greek
    FROM greeks_again a FULL JOIN greek_exposure g USING (holding)
),

-- ---------- the causes of every day ----------
expected AS (
    SELECT r.trade_date, r.holding, c.cause,
           CASE WHEN c.cause = 'nifty' AND h.kind <> 'put' THEN h.exposure * b.beta * n.move END AS from_nifty
    FROM replayed r
    JOIN held h USING (holding)
    LEFT JOIN betas b USING (holding)
    LEFT JOIN nifty n USING (trade_date)
    CROSS JOIN LATERAL unnest(CASE h.kind WHEN 'put' THEN ARRAY['nifty', 'time', 'volatility', 'rest'] WHEN 'future' THEN ARRAY['nifty']
                                          ELSE ARRAY['nifty', 'own'] END) AS c (cause)
),
compared AS (
    SELECT count(*) FILTER (WHERE e.holding IS NULL OR c.holding IS NULL)                                    AS wrong_rows,
           count(*) FILTER (WHERE abs(c.pnl - e.from_nifty) > 1)                                             AS other_nifty
    FROM expected e FULL JOIN causes c USING (trade_date, holding, cause)
),
added_up AS (
    SELECT count(*) FILTER (WHERE abs(c.pnl - r.pnl) > 1) AS other_total
    FROM (SELECT trade_date, holding, sum(pnl) AS pnl FROM causes GROUP BY trade_date, holding) c JOIN replayed r USING (trade_date, holding)
),
unexplained AS MATERIALIZED (       -- with the number of lots that the replayed put traded, on the slower of the two days
    SELECT c.trade_date, least(now.volume, before.volume) AS lots
    FROM (SELECT * FROM causes WHERE cause = 'rest' AND abs(pnl) > 100000) c
    JOIN (SELECT trade_date, lag(trade_date) OVER (ORDER BY trade_date) AS day_before, lag(instrument_id) OVER (ORDER BY trade_date) AS usual_put
          FROM v_nifty_put) u USING (trade_date)
    JOIN v_similar_put s USING (trade_date)
    LEFT JOIN dim_instrument d ON d.symbol = 'NIFTY' AND d.instrument_type = 'OPTIDX' AND d.option_type = 'PE'
                              AND d.expiry_date = s.expiry_date AND d.strike_price = s.strike_price
    LEFT JOIN fact_fno_daily now    ON now.instrument_id    = coalesce(d.instrument_id, u.usual_put) AND now.trade_date    = c.trade_date
    LEFT JOIN fact_fno_daily before ON before.instrument_id = coalesce(d.instrument_id, u.usual_put) AND before.trade_date = u.day_before
),
leftovers AS (SELECT count(*) AS days, count(*) FILTER (WHERE lots >= 100) AS busy_days FROM unexplained)

SELECT check_no AS no, area, check_name AS check, found,
       CASE WHEN found = 0 THEN 'PASS' WHEN known THEN 'KNOWN' ELSE 'FAIL' END AS result,
       CASE WHEN found = 0 THEN '' ELSE note END AS what_it_means
FROM tests t, greeks g, compared c, added_up a, leftovers l,
LATERAL (VALUES
    ( 1, 'tests',  'Position missing in a test, or no longer held',  t.wrong_positions, FALSE, 'Run  python -m src.stress.save --load'),
    ( 2, 'tests',  'Test missing, or not known to this file',        t.wrong_tests,     FALSE, 'Run  python -m src.stress.save --load.  A new shock must be added to the top of this file'),
    ( 3, 'tests',  'Result is about an older portfolio',             t.old_portfolio,   FALSE, 'The portfolio is newer: run  python -m src.stress.save --load'),
    ( 4, 'tests',  'Made-up shock gives another result',             t.other_shock,     FALSE, 'If a new --load does not help, src/stress/shocks.py is wrong'),
    ( 5, 'tests',  'Crash gives another result than the replay',     t.other_crash,     FALSE, 'If a new --load does not help, src/stress/crashes.py is wrong'),
    ( 6, 'Greeks', 'Position without Greeks, or no longer held',     g.wrong_positions, FALSE, 'Run  python -m src.stress.save --load'),
    ( 7, 'Greeks', 'Beta or Greek differs',                          g.other_greek,     FALSE, 'If a new --load does not help, src/stress/greeks.py is wrong'),
    ( 8, 'causes', 'Cause missing on a day, or one too many',        c.wrong_rows,      FALSE, 'Run  python -m src.stress.save --load'),
    ( 9, 'causes', 'Causes do not add up to the day''s profit',      a.other_total,     FALSE, 'The prices are newer: run  python -m src.stress.save --load'),
    (10, 'causes', 'NIFTY''s part differs',                          c.other_nifty,     FALSE, 'If a new --load does not help, src/stress/attribution.py is wrong'),
    (11, 'causes', 'Over 1 lakh not explained, with a put that traded', l.busy_days,    FALSE, 'The put traded 100 lots or more, so its price should be right. Look at that day in src.stress.attribution'),
    (12, 'causes', 'Days with over 1 lakh not explained',            l.days,            TRUE,  'The replayed put hardly traded, so its closing price was wrong'),
    (13, 'tests',  'Tests in which the put is an estimate',          t.estimates,       TRUE,  'No put like ours traded on that crash day, or NSE''s price list was too short')
) AS checks (check_no, area, check_name, found, known, note)
ORDER BY check_no;
