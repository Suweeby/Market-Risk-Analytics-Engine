-- =====================================================================
-- 17_backtest_checks.sql : can the Module 4 results be trusted?
-- Run as riskdesk_user, after 15_risk_checks.sql (takes about half a minute):
--   psql -U riskdesk_user -d riskdesk -h localhost -f sql/17_backtest_checks.sql
-- Read-only. Run it after every "src.backtest.report --load".
--
-- Every saved result is worked out a second time here, without the Python code.
--
-- PASS   nothing found
-- FAIL   a real problem: don't trust the results until it is fixed
-- KNOWN  a warning about the main VaR. The results are right.
-- =====================================================================
\set ON_ERROR_STOP on
\pset pager off
\pset footer off
SET default_transaction_read_only = on;

\echo
\echo '=== Module 4 checks (about half a minute) ==='
WITH
judged AS MATERIALIZED (SELECT * FROM v_backtest),
saved  AS MATERIALIZED (SELECT * FROM backtest_result),

-- ---------- the view ----------
-- Find each VaR's next trading day and its profit again.
next_days AS MATERIALIZED (
    SELECT v.as_of, n.trade_date, p.pnl
    FROM (SELECT DISTINCT as_of FROM daily_var) v
    CROSS JOIN LATERAL (SELECT min(trade_date) AS trade_date FROM dim_date WHERE is_trading_day AND trade_date > v.as_of) n
    LEFT JOIN (SELECT * FROM v_portfolio_pnl) p USING (trade_date)
    WHERE n.trade_date IS NOT NULL
),
matched AS (
    SELECT (SELECT count(DISTINCT trade_date) FROM judged WHERE pnl IS NULL)                                 AS no_profit,
           (SELECT count(*)
            FROM (SELECT * FROM daily_var JOIN next_days USING (as_of)) v
            FULL JOIN judged j ON (j.as_of, j.method) = (v.as_of, v.method)
            WHERE (j.trade_date, j.is_main, j.pnl, j.es_975) IS DISTINCT FROM (v.trade_date, v.is_main, v.pnl, v.es_975)
               OR (j.past_var_95, j.past_var_99) IS DISTINCT FROM (v.pnl + v.var_95 < 0, v.pnl + v.var_99 < 0)) AS wrong_day
),

-- ---------- count again ----------
levels AS (
    SELECT j.method, j.trade_date, l.level, l.share, l.past,
           lag(l.past) OVER (PARTITION BY j.method, l.level ORDER BY j.trade_date) AS day_before
    FROM judged j
    CROSS JOIN LATERAL (VALUES (95, 0.05::float8, j.past_var_95), (99, 0.01, j.past_var_99)) AS l (level, share, past)
),
counted AS (
    SELECT method, level, share,
           count(*)::float8                                        AS days,
           count(*) FILTER (WHERE past)::float8                    AS bad,
           count(*) FILTER (WHERE day_before AND past)::float8     AS bad_bad,
           count(*) FILTER (WHERE day_before AND NOT past)::float8 AS bad_calm,
           count(*) FILTER (WHERE NOT day_before AND past)::float8 AS calm_bad,
           count(*) FILTER (WHERE NOT day_before AND NOT past)::float8 AS calm_calm
    FROM levels
    GROUP BY method, level, share
),

-- ---------- the two tests again ----------
-- Compare each count with the count to expect:  score = 2 x sum of  seen x ln(seen / expected).
-- For Christoffersen, "expected" is what the four kinds of day pairs would be if yesterday made no difference.
scores AS (
    SELECT c.method, c.level, c.days, c.share, c.bad,
           c.bad_bad / nullif(c.bad_bad + c.bad_calm, 0) > c.calm_bad / nullif(c.calm_bad + c.calm_calm, 0) AS more_after_bad,
           greatest(coalesce(2 * sum(x.seen * ln(x.seen / x.expected)) FILTER (WHERE x.test = 'number'   AND x.seen > 0), 0), 0) AS number_score,
           greatest(coalesce(2 * sum(x.seen * ln(x.seen / x.expected)) FILTER (WHERE x.test = 'grouping' AND x.seen > 0), 0), 0) AS grouping_score
    FROM counted c
    CROSS JOIN LATERAL (SELECT nullif(c.bad_bad + c.bad_calm + c.calm_bad + c.calm_calm, 0) AS pairs) p
    CROSS JOIN LATERAL (VALUES
        ('number',   c.bad,          c.days * c.share),
        ('number',   c.days - c.bad, c.days * (1 - c.share)),
        ('grouping', c.bad_bad,      (c.bad_bad + c.bad_calm)   * (c.bad_bad + c.calm_bad)   / p.pairs),
        ('grouping', c.bad_calm,     (c.bad_bad + c.bad_calm)   * (c.bad_calm + c.calm_calm) / p.pairs),
        ('grouping', c.calm_bad,     (c.calm_bad + c.calm_calm) * (c.bad_bad + c.calm_bad)   / p.pairs),
        ('grouping', c.calm_calm,    (c.calm_bad + c.calm_calm) * (c.bad_calm + c.calm_calm) / p.pairs)
    ) AS x (test, seen, expected)
    GROUP BY c.method, c.level, c.days, c.share, c.bad, more_after_bad
),
p_values AS (       -- the chi-square curve, for one question (erfc) and for two (exp)
    SELECT *, erfc(sqrt(number_score / 2)) AS kupiec_p, erfc(sqrt(grouping_score / 2)) AS christoffersen_p,
              exp(-(number_score + grouping_score) / 2) AS both_p
    FROM scores
),
tests_again AS (
    SELECT method, level, bad, kupiec_p, christoffersen_p, both_p,
           CASE WHEN kupiec_p >= 0.05 THEN 'pass' WHEN bad < days * share THEN 'too high' ELSE 'too low' END AS number,
           CASE WHEN christoffersen_p >= 0.05 THEN 'pass' WHEN more_after_bad THEN 'grouped' ELSE 'spread out' END AS grouping_result
    FROM p_values
),
tests_saved AS (
    SELECT s.method, l.*
    FROM saved s
    CROSS JOIN LATERAL (VALUES
        (95, s.exceptions_95, s.kupiec_p_95, s.number_95, s.christoffersen_p_95, s.grouping_95, s.both_p_95),
        (99, s.exceptions_99, s.kupiec_p_99, s.number_99, s.christoffersen_p_99, s.grouping_99, s.both_p_99)
    ) AS l (level, bad, kupiec_p, number, christoffersen_p, grouping_result, both_p)
),
tests AS (
    SELECT count(*) FILTER (WHERE s.bad <> a.bad)                                                            AS other_count,
           count(*) FILTER (WHERE abs(s.kupiec_p - a.kupiec_p) > 0.00001 OR s.number <> a.number)            AS other_kupiec,
           count(*) FILTER (WHERE abs(s.christoffersen_p - a.christoffersen_p) > 0.00001 OR abs(s.both_p - a.both_p) > 0.00001
                               OR s.grouping_result <> a.grouping_result)                                    AS other_grouping
    FROM tests_saved s JOIN tests_again a USING (method, level)
),

-- ---------- the other results again ----------
yearly AS (
    SELECT method, count(*) FILTER (WHERE erfc(sqrt(greatest(score, 0) / 2)) < 0.05) AS odd_years
    FROM (SELECT method, 2 * (CASE WHEN bad = 0    THEN 0 ELSE bad * ln(bad / (days * 0.05)) END
                            + CASE WHEN bad = days THEN 0 ELSE (days - bad) * ln((days - bad) / (days * 0.95)) END) AS score
          FROM (SELECT method, count(*)::float8 AS days, count(*) FILTER (WHERE past_var_95)::float8 AS bad
                FROM judged GROUP BY method, extract(year FROM trade_date)) y) z
    GROUP BY method
),
ranked AS (
    SELECT method, trade_date, is_main, past_var_99, -pnl / es_975                AS times_es,
           row_number() OVER (PARTITION BY method ORDER BY trade_date DESC)        AS days_back,
           row_number() OVER (PARTITION BY method ORDER BY pnl / es_975)           AS worst_no,
           count(*)     OVER (PARTITION BY method)                                 AS days
    FROM judged
),
others AS (
    SELECT r.method, bool_or(r.is_main) AS is_main, min(r.trade_date) AS first_day, max(r.trade_date) AS last_day, max(r.days) AS days,
           CASE WHEN max(r.days) >= 250 THEN count(*) FILTER (WHERE r.past_var_99 AND r.days_back <= 250) END AS light_exceptions,
           avg(r.times_es) FILTER (WHERE r.worst_no <= greatest(1, r.days * 25 / 1000))                       AS es_ratio
    FROM ranked r
    GROUP BY r.method
),
compared AS (
    SELECT count(*) FILTER (WHERE s.method IS NULL OR o.method IS NULL)                                      AS missing,
           count(*) FILTER (WHERE (s.is_main, s.first_day, s.last_day, s.days) IS DISTINCT FROM (o.is_main, o.first_day, o.last_day, o.days)
                              AND s.method IS NOT NULL AND o.method IS NOT NULL)                             AS other_days,
           count(*) FILTER (WHERE s.odd_years <> y.odd_years)                                                AS other_years,
           count(*) FILTER (WHERE s.method = o.method AND ((s.light_exceptions, s.light) IS DISTINCT FROM
               (o.light_exceptions, CASE WHEN o.light_exceptions >= 10 THEN 'red' WHEN o.light_exceptions >= 5 THEN 'yellow'
                                         WHEN o.light_exceptions >= 0 THEN 'green' END)))                    AS other_light,
           count(*) FILTER (WHERE abs(s.es_ratio - o.es_ratio) > 0.0001)                                     AS other_es
    FROM saved s
    FULL JOIN others o ON o.method = s.method
    LEFT JOIN yearly y ON y.method = s.method
),

-- ---------- the verdict ----------
failed AS (
    SELECT method, is_main, passed_all, light, light_exceptions,
           (number_95 <> 'pass')::int + (grouping_95 <> 'pass')::int + (both_p_95 < 0.05)::int
         + (number_99 <> 'pass')::int + (grouping_99 <> 'pass')::int + (both_p_99 < 0.05)::int + (odd_years > 0)::int AS tests_failed
    FROM saved
),
verdict AS (
    SELECT count(*) FILTER (WHERE passed_all <> (tests_failed = 0))                                          AS wrong_verdict,
           coalesce(sum(tests_failed) FILTER (WHERE is_main), 0)                                             AS main_failed,
           coalesce(sum(light_exceptions) FILTER (WHERE is_main AND light <> 'green'), 0)                    AS main_light,
           coalesce(bool_or(is_main AND light = 'red'), FALSE)                                               AS main_red
    FROM failed
)

SELECT check_no AS no, area, check_name AS check, found,
       CASE WHEN found = 0 THEN 'PASS' WHEN known THEN 'KNOWN' ELSE 'FAIL' END AS result,
       CASE WHEN found = 0 THEN '' ELSE note END AS what_it_means
FROM matched m, tests t, compared c, verdict v,
LATERAL (VALUES
    ( 1, 'days',    'Day without a profit to judge the VaR by',       m.no_profit,      FALSE, 'New prices: run  python -m src.risk.portfolio --load,  then daily_var --load'),
    ( 2, 'days',    'VaR not judged by the next trading day',         m.wrong_day,      FALSE, 'v_backtest uses the wrong day, profit or line'),
    ( 3, 'results', 'Method without a result, or without a VaR',      c.missing,        FALSE, 'Run  python -m src.backtest.report --load'),
    ( 4, 'results', 'Result is about other days or another main VaR', c.other_days,     FALSE, 'The VaR is newer: run  python -m src.backtest.report --load'),
    ( 5, 'results', 'Number of exceptions differs',                   t.other_count,    FALSE, 'The VaR is newer: run  python -m src.backtest.report --load'),
    ( 6, 'results', 'Kupiec test differs',                            t.other_kupiec,   FALSE, 'If a new --load does not help, src/backtest/stats.py is wrong'),
    ( 7, 'results', 'Christoffersen test differs',                    t.other_grouping, FALSE, 'If a new --load does not help, src/backtest/stats.py is wrong'),
    ( 8, 'results', 'Number of odd years differs',                    c.other_years,    FALSE, 'If a new --load does not help, src/backtest/report.py is wrong'),
    ( 9, 'results', 'Traffic light differs',                          c.other_light,    FALSE, 'If a new --load does not help, src/backtest/stats.py is wrong'),
    (10, 'results', 'ES ratio differs',                               c.other_es,       FALSE, 'If a new --load does not help, src/backtest/stats.py is wrong'),
    (11, 'results', '"Passed all" does not fit the tests',            v.wrong_verdict,  FALSE, 'If a new --load does not help, src/backtest/report.py is wrong'),
    (12, 'main VaR', 'Tests that the main VaR fails',                 v.main_failed,    FALSE, 'Compare the methods again: python -m src.backtest.report'),
    (13, 'main VaR', 'Losses past the 99% VaR in 250 days, if over 4', v.main_light,    NOT v.main_red, 'Yellow (5 to 9): the 99% VaR may be a bit low. Red (10 or more): it is too low')
) AS checks (check_no, area, check_name, found, known, note)
ORDER BY check_no;
