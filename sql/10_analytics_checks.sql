-- =====================================================================
-- 10_analytics_checks.sql : can the Module 2 numbers be trusted?
-- Run as riskdesk_user, after 03_validation.sql (takes about two minutes):
--   psql -U riskdesk_user -d riskdesk -h localhost -f sql/10_analytics_checks.sql
-- Read-only. Run it after every load and after every "src.ingest.actions --load".
--
-- PASS   nothing found
-- FAIL   a real problem: don't trust the numbers until it is fixed
-- KNOWN  expected, explained in the last column
-- =====================================================================
\set ON_ERROR_STOP on
\pset pager off
\pset footer off
SET default_transaction_read_only = on;
SET work_mem = '64MB';

\echo
\echo '=== Module 2 checks (about two minutes) ==='
WITH
trading_days AS (
    SELECT trade_date, row_number() OVER (ORDER BY trade_date) AS day_no FROM dim_date WHERE is_trading_day
),
newest AS (
    SELECT max(trade_date) AS trade_date, max(day_no) AS day_no FROM trading_days
),
-- Odd days a person has looked at. Add a line only after finding out what happened.
looked_at (symbol, trade_date) AS (VALUES
    ('TVTODAY',    DATE '2023-02-13'),      -- special dividend
    ('ASTERDM',    DATE '2024-04-23'),      -- special dividend of Rs 118
    ('HNGSNGBEES', DATE '2024-04-29'),      -- one odd opening trade
    ('KEEPLEARN',  DATE '2024-05-15'),      -- rights issue while it was away for a day
    -- Over 5 times higher after a break, but no consolidation:
    ('ACL',        DATE '2023-05-24'),      -- these four were relisted with a new ISIN, probably after
    ('SICALLOG',   DATE '2023-10-27'),      --   a capital reduction (old shares cancelled, not combined)
    ('SUMEETINDS', DATE '2025-07-03'),
    ('UEL',        DATE '2026-02-01'),
    ('CCCL',       DATE '2024-09-10'),      -- these two were away for over a year
    ('ARIHANT',    DATE '2026-04-20'),
    ('JAIBALAJI',  DATE '2023-11-07'),      -- the rest rose step by step outside series EQ,
    ('DOLPHIN',    DATE '2024-04-15'),      --   which this database doesn't hold
    ('E2E',        DATE '2024-07-16'),
    ('DIACABS',    DATE '2024-09-30'),
    ('THOMASCOTT', DATE '2024-10-07'),
    ('ELECTHERM',  DATE '2024-11-11'),
    ('SABTNL',     DATE '2025-01-13'),
    ('S&SPOWER',   DATE '2025-01-20'),
    ('BLUECHIP',   DATE '2025-05-05'),
    ('KAVDEFENCE', DATE '2025-09-09')
),
actions AS (
    SELECT s.security_id, a.ex_date, exp(sum(ln(a.factor))) AS factor, bool_or(a.factor IS NULL) AS not_adjusted
    FROM corporate_action a JOIN v_security s USING (symbol)
    GROUP BY s.security_id, a.ex_date
),

-- Every share on every day, with NSE's own numbers beside ours.
days AS MATERIALIZED (
    SELECT s.security_id, s.symbol, f.trade_date, t.day_no,
           lag(t.day_no) OVER (PARTITION BY s.security_id ORDER BY t.day_no) AS last_day_no,
           f.open_price, f.close_price, f.prev_close,
           r.adj_close, r.log_return,
           lag(r.adj_close) OVER (PARTITION BY s.security_id ORDER BY t.day_no) AS last_adj_close,
           exp(r.log_return::float8) - 1 AS daily_return,       -- float8: much faster than exact decimals
           r.vol_20d, r.vol_60d, r.vol_250d, r.peak_close, r.drawdown, r.worst_drawdown,
           a.ex_date, a.factor, coalesce(a.not_adjusted, FALSE) AS not_adjusted,
           l.symbol IS NOT NULL AS looked_at
    FROM fact_eq_daily f
    JOIN v_security s USING (instrument_id)
    JOIN trading_days t USING (trade_date)
    LEFT JOIN v_rolling_risk r ON r.security_id = s.security_id AND r.trade_date = f.trade_date
    LEFT JOIN actions a        ON a.security_id = s.security_id AND a.ex_date = f.trade_date
    LEFT JOIN looked_at l      ON l.symbol = s.symbol AND l.trade_date = f.trade_date
),
flags AS (
    SELECT symbol || ' ' || trade_date AS place,
           -- After adjusting, even a split day should be an ordinary day.
           factor IS NOT NULL AND NOT looked_at
               AND coalesce(daily_return, open_price / prev_close / factor - 1) NOT BETWEEN -0.25 AND 0.25 AS wrong_factor,
           ex_date IS NULL AND NOT looked_at AND day_no - last_day_no <= 20
               AND open_price < 0.79 * prev_close                                     AS unlisted_drop,
           -- A consolidation: 100 shares become one at 100 times the price, often after weeks away. Compared with
           -- our own last close, because NSE has already adjusted its previous close by then.
           NOT looked_at AND open_price / close_price * adj_close > 5 * last_adj_close    AS unlisted_rise,
           -- NSE publishes the previous close itself. Our returns never used it.
           ex_date IS NULL AND abs(daily_return - (close_price / prev_close - 1)) > 0.0001 AS not_like_nse,
           log_return IS NOT NULL
               AND (day_no IS DISTINCT FROM last_day_no + 1 OR not_adjusted)          AS false_return,
           drawdown NOT BETWEEN -1 AND 0 OR worst_drawdown > drawdown
               OR peak_close < adj_close OR least(vol_20d, vol_60d, vol_250d) < 0     AS impossible,
           day_no - last_day_no > 250                                                 AS long_away,
           log_return IS NULL                                                         AS no_return,
           abs(daily_return) > 0.21                                                   AS big_move
    FROM days
),
shares AS (
    SELECT count(*) FILTER (WHERE wrong_factor)  AS wrong_factor,  min(place) FILTER (WHERE wrong_factor)  AS wrong_factor_eg,
           count(*) FILTER (WHERE unlisted_drop) AS unlisted_drop, min(place) FILTER (WHERE unlisted_drop) AS unlisted_drop_eg,
           count(*) FILTER (WHERE unlisted_rise) AS unlisted_rise, min(place) FILTER (WHERE unlisted_rise) AS unlisted_rise_eg,
           count(*) FILTER (WHERE not_like_nse)  AS not_like_nse,  min(place) FILTER (WHERE not_like_nse)  AS not_like_nse_eg,
           count(*) FILTER (WHERE false_return)  AS false_return,  min(place) FILTER (WHERE false_return)  AS false_return_eg,
           count(*) FILTER (WHERE impossible)    AS impossible,    min(place) FILTER (WHERE impossible)    AS impossible_eg,
           count(*) FILTER (WHERE long_away)     AS long_away,
           count(*) FILTER (WHERE no_return)     AS no_return,
           count(*) FILTER (WHERE big_move)      AS big_move
    FROM flags
),
rows_kept AS (
    SELECT (SELECT count(*) FROM (SELECT 1 FROM days GROUP BY security_id, trade_date HAVING count(*) > 1) x) AS overlaps,
           (SELECT count(*) FILTER (WHERE adj_close IS NULL)                       -- lost
                 + abs(count(*) - (SELECT count(*) FROM fact_eq_daily)) FROM days) AS lost_or_doubled,
           (SELECT count(*) FROM days JOIN newest USING (trade_date)
             WHERE adj_close <> close_price)                                       AS newest_changed
),

-- The newest day once more, with a plain GROUP BY instead of rolling windows.
second_try AS (
    SELECT security_id,
           count(log_return)       FILTER (WHERE d.day_no > n.day_no - 20)  AS n_20,
           count(log_return)       FILTER (WHERE d.day_no > n.day_no - 60)  AS n_60,
           count(log_return)       FILTER (WHERE d.day_no > n.day_no - 250) AS n_250,
           stddev_samp(log_return) FILTER (WHERE d.day_no > n.day_no - 20)  * sqrt(250.0) AS sd_20,
           stddev_samp(log_return) FILTER (WHERE d.day_no > n.day_no - 60)  * sqrt(250.0) AS sd_60,
           stddev_samp(log_return) FILTER (WHERE d.day_no > n.day_no - 250) * sqrt(250.0) AS sd_250,
           max(adj_close) AS peak
    FROM days d CROSS JOIN newest n
    GROUP BY security_id
),
newest_risk AS (
    SELECT count(*) FILTER (WHERE (vol_20d  IS NULL) <> (n_20  < 18)  OR abs(vol_20d  - sd_20)  > 0.00001
                               OR (vol_60d  IS NULL) <> (n_60  < 54)  OR abs(vol_60d  - sd_60)  > 0.00001
                               OR (vol_250d IS NULL) <> (n_250 < 225) OR abs(vol_250d - sd_250) > 0.00001
                               OR abs(drawdown - (adj_close / peak - 1)) > 0.00001) AS differs,
           count(*) FILTER (WHERE vol_250d IS NULL)                                 AS too_new
    FROM days JOIN newest USING (trade_date) JOIN second_try USING (security_id)
),
nifty AS (
    SELECT count(*) FILTER (WHERE f.trade_date IS NULL)                                   AS missing_days,
           count(*) FILTER (WHERE abs(f.log_return - b.log_return) > 0.04)                AS far_from_fund
    FROM trading_days t
    LEFT JOIN v_nifty_future f USING (trade_date)
    LEFT JOIN (SELECT trade_date, log_return FROM days WHERE symbol = 'NIFTYBEES') b USING (trade_date)
),
unadjusted AS (
    SELECT count(*) AS n FROM corporate_action WHERE factor IS NULL
)

SELECT check_no AS no, area, check_name AS check, found,
       CASE WHEN found = 0 THEN 'PASS' WHEN known THEN 'KNOWN' ELSE 'FAIL' END AS result,
       CASE WHEN found = 0 THEN '' ELSE note || coalesce(', e.g. ' || example, '') END AS what_it_means
FROM rows_kept k, shares s, newest_risk r, nifty n, unadjusted u,
LATERAL (VALUES
    ( 1, 'links',   'Two names of one share trade on the same day',  k.overlaps,        FALSE, 'Two different shares were linked', NULL),
    ( 2, 'prices',  'A price is lost or counted twice',              k.lost_or_doubled, FALSE, 'A view drops or repeats rows', NULL),
    ( 3, 'prices',  'The newest price is not the real price',        k.newest_changed,  FALSE, 'An action from the future was applied', NULL),
    ( 4, 'prices',  'Split, bonus or demerger does not fit the price', s.wrong_factor,  FALSE, 'Wrong factor or date: correct it in action_fixes.csv', s.wrong_factor_eg),
    ( 5, 'prices',  'Opened over 21% lower, but nothing is listed',  s.unlisted_drop,   FALSE, 'NSE may have left out a split: see action_fixes.csv', s.unlisted_drop_eg),
    ( 6, 'returns', 'Return differs from NSE''s own previous close', s.not_like_nse,    FALSE, 'The return is wrong', s.not_like_nse_eg),
    ( 7, 'returns', 'Return across a gap or on a rights-issue day',  s.false_return,    FALSE, 'It should be empty', s.false_return_eg),
    ( 8, 'NIFTY',   'Trading day without a NIFTY future',            n.missing_days,    FALSE, 'A contract is missing', NULL),
    ( 9, 'NIFTY',   'Future and NIFTYBEES over 4% apart in a day',   n.far_from_fund,   FALSE, 'A wrong price, or a bad switch between contracts', NULL),
    (10, 'risk',    'Impossible volatility or drawdown',             s.impossible,      FALSE, 'The view is wrong', s.impossible_eg),
    (11, 'risk',    'Newest day differs from a second calculation',  r.differs,         FALSE, 'The rolling windows are wrong', NULL),
    (12, 'prices',  'Opened over 5 times higher, but nothing is listed', s.unlisted_rise, FALSE, 'NSE may have left out a consolidation: see action_fixes.csv', s.unlisted_rise_eg),
    (13, 'prices',  'Actions without a factor',                      u.n,               TRUE,  'Rights issues, mostly: that day has no return', NULL),
    (14, 'prices',  'Share back after over 250 trading days away',   s.long_away,       TRUE,  'A split in between can''t be seen: don''t use its drawdown', NULL),
    (15, 'returns', 'Days without a return',                         s.no_return,       TRUE,  'First day, gap or rights issue: leave them out', NULL),
    (16, 'returns', 'One-day moves over 21% after adjusting',        s.big_move,        TRUE,  'Real moves (03_validation.sql lists them) and special dividends', NULL),
    (17, 'risk',    'Shares without a 250-day volatility today',     r.too_new,         TRUE,  'Under 225 returns in the last year', NULL)
) AS checks (check_no, area, check_name, found, known, note, example)
ORDER BY check_no;
