-- =====================================================================
-- 03_validation.sql : is the loaded data complete and believable?
-- Run as riskdesk_user (takes about a minute):
--   psql -U riskdesk_user -d riskdesk -h localhost -f sql/03_validation.sql
-- Read-only: it never changes the database, so run it after every load.
--
-- PASS   nothing found
-- FAIL   a real problem: don't trust the numbers until it is fixed
-- KNOWN  a quirk of NSE's data, explained in the last column
-- =====================================================================
\set ON_ERROR_STOP on
\pset pager off
\pset footer off
SET default_transaction_read_only = on;
SET work_mem = '64MB';

\echo
\echo '=== 1. All checks ==='
WITH
-- Number the trading days 1, 2, 3... so "the day before" ignores weekends and holidays.
trading_days AS (
    SELECT trade_date,
           row_number() OVER (ORDER BY trade_date)               AS day_no,
           trade_date - lag(trade_date) OVER (ORDER BY trade_date) AS days_since_last
    FROM dim_date
    WHERE is_trading_day
),

-- ---------- is every day there? ----------
rows_per_day AS (
    SELECT trade_date, 'CM' AS segment, count(*) AS n FROM fact_eq_daily  GROUP BY trade_date
    UNION ALL
    SELECT trade_date, 'FO',            count(*)      FROM fact_fno_daily GROUP BY trade_date
),
completeness AS (
    SELECT
        (SELECT count(*) FROM rows_per_day r FULL JOIN etl_load_log l USING (trade_date, segment)
          WHERE r.n IS DISTINCT FROM l.rows_loaded)                          AS log_mismatch,
        (SELECT count(*) FROM (SELECT trade_date FROM etl_load_log
                               GROUP BY trade_date HAVING count(*) <> 2) x)  AS one_segment_days,
        (SELECT count(*) FROM dim_date d
          WHERE d.is_trading_day <> EXISTS (SELECT 1 FROM etl_load_log l
                                            WHERE l.trade_date = d.trade_date)) AS wrong_day_flags,
        (SELECT count(*) FROM trading_days WHERE days_since_last > 5)        AS long_breaks,
        (SELECT count(*) FROM (SELECT n, lag(n) OVER (PARTITION BY segment ORDER BY trade_date) AS n_before
                               FROM rows_per_day) x
          WHERE n < 0.8 * n_before)                                          AS thin_days,
        (SELECT count(*) FROM dim_date
          WHERE NOT is_weekend AND NOT is_trading_day
            AND trade_date BETWEEN (SELECT min(trade_date) FROM trading_days)
                               AND (SELECT max(trade_date) FROM trading_days)) AS weekday_holidays
),

-- ---------- stocks ----------
stock_days AS (
    SELECT f.*, t.day_no,
           lag(f.close_price) OVER w AS last_close,
           lag(t.day_no)      OVER w AS last_day_no
    FROM fact_eq_daily f JOIN trading_days t USING (trade_date)
    WINDOW w AS (PARTITION BY f.instrument_id ORDER BY f.trade_date)
),
stocks AS (
    SELECT
        count(*) FILTER (WHERE high_price < low_price
                            OR open_price  NOT BETWEEN low_price AND high_price
                            OR close_price NOT BETWEEN low_price AND high_price) AS impossible,
        count(*) FILTER (WHERE least(open_price, high_price, low_price, close_price) <= 0
                            OR volume < 0 OR turnover < 0)                        AS not_positive,
        count(*) FILTER (WHERE volume > 0 AND turnover / volume
                               NOT BETWEEN low_price * 0.999 AND high_price * 1.001) AS bad_average,
        -- A split makes NSE's previous close and ours differ, so those days are left out.
        count(*) FILTER (WHERE day_no = last_day_no + 1 AND prev_close <> last_close
                           AND open_price >= 0.79 * last_close)                   AS broken_chain,
        count(*) FILTER (WHERE day_no > last_day_no + 1)                          AS returns,
        count(*) FILTER (WHERE day_no = last_day_no + 1
                           AND open_price < 0.79 * last_close)                    AS corporate_actions,
        count(*) FILTER (WHERE day_no = last_day_no + 1 AND open_price >= 0.79 * last_close
                           AND close_price NOT BETWEEN 0.79 * last_close AND 1.21 * last_close) AS big_moves
    FROM stock_days
),

-- ---------- futures and options ----------
fno_days AS (
    SELECT f.*, d.symbol, d.expiry_date, d.option_type,
           d.instrument_type IN ('FUTIDX', 'FUTSTK') AS is_future,
           -- What an option would pay if it expired today: its minimum sensible price.
           CASE d.option_type WHEN 'CE' THEN greatest(f.underlying_price - d.strike_price, 0)
                              WHEN 'PE' THEN greatest(d.strike_price - f.underlying_price, 0) END AS intrinsic
    FROM fact_fno_daily f JOIN dim_instrument d USING (instrument_id)
),
fno AS (
    SELECT
        count(*) FILTER (WHERE high_price < low_price
                            OR open_price NOT BETWEEN low_price AND high_price)   AS impossible,
        count(*) FILTER (WHERE least(open_price, high_price, low_price, close_price, settle_price) <= 0
                            OR volume < 0 OR turnover < 0 OR open_interest < 0)   AS not_positive,
        count(*) FILTER (WHERE trade_date > expiry_date)                          AS after_expiry,
        count(*) FILTER (WHERE trade_date >= '2024-07-08'
                           AND (lot_size IS NULL OR underlying_price IS NULL))    AS missing_new_fields,
        -- 10% of room: privately agreed trades can sit a little outside the quoted range,
        -- while a wrong lot size (say 75 instead of 65) is further out than that.
        count(*) FILTER (WHERE is_future AND volume > 0 AND turnover / (volume * lot_size)
                               NOT BETWEEN low_price * 0.9 AND high_price * 1.1)  AS bad_average,
        count(*) FILTER (WHERE NOT is_future AND volume > 1000
                           AND expiry_date - trade_date BETWEEN 1 AND 35
                           AND close_price < intrinsic - 0.03 * underlying_price) AS option_too_cheap,
        count(*) FILTER (WHERE close_price NOT BETWEEN low_price AND high_price)  AS close_outside,
        count(*) FILTER (WHERE volume > 0 AND high_price IS NULL)                 AS traded_no_high,
        count(*) FILTER (WHERE settle_price IS NULL)                              AS no_settle,
        count(*) FILTER (WHERE NOT is_future AND volume = 0 AND trade_date < expiry_date
                           AND abs(close_price - settle_price) > 0.05 * settle_price) AS stale_close
    FROM fno_days
),
nifty_futures AS (
    SELECT count(*) AS wrong_days
    FROM trading_days t
    LEFT JOIN (SELECT trade_date, count(*) AS n FROM fno_days
               WHERE symbol = 'NIFTY' AND is_future GROUP BY trade_date) f USING (trade_date)
    WHERE f.n IS DISTINCT FROM 3
),
futures_vs_stock AS (
    SELECT count(*) FILTER (WHERE e.close_price IS NULL)                              AS no_stock_price,
           count(*) FILTER (WHERE abs(f.settle_price / e.close_price - 1) > 0.25)     AS far_from_stock
    FROM fact_fno_daily f
    JOIN dim_instrument d ON d.instrument_id = f.instrument_id AND d.instrument_type = 'FUTSTK'
    LEFT JOIN dim_instrument s ON s.symbol = d.symbol AND s.instrument_type = 'EQ'
    LEFT JOIN fact_eq_daily  e ON e.instrument_id = s.instrument_id AND e.trade_date = f.trade_date
),
contract_lives AS (
    SELECT count(*) FILTER (WHERE last_no - first_no + 1 > days_seen)  AS with_gaps,
           count(*) FILTER (WHERE last_seen < expiry_date
                              AND expiry_date <= (SELECT max(trade_date) FROM trading_days)) AS ended_early
    FROM (SELECT instrument_id, min(day_no) AS first_no, max(day_no) AS last_no,
                 count(*) AS days_seen, max(trade_date) AS last_seen
          FROM fact_fno_daily JOIN trading_days USING (trade_date) GROUP BY instrument_id) x
    JOIN dim_instrument USING (instrument_id)
)

SELECT check_no AS no, area, check_name AS check, found,
       CASE WHEN found = 0 THEN 'PASS' WHEN known THEN 'KNOWN' ELSE 'FAIL' END AS result,
       CASE WHEN found = 0 THEN '' ELSE note END AS what_it_means
FROM completeness c, stocks s, fno f, nifty_futures n, futures_vs_stock v, contract_lives l,
LATERAL (VALUES
    ( 1, 'days',    'Row count differs from the load log',            c.log_mismatch,      FALSE, 'A day is partly loaded or was edited'),
    ( 2, 'days',    'Only one of CM / FO loaded',                     c.one_segment_days,  FALSE, 'Download and load the other file'),
    ( 3, 'days',    'dim_date trading-day flag is wrong',             c.wrong_day_flags,   FALSE, 'Flag and load log disagree'),
    ( 4, 'days',    'More than 5 calendar days without trading',      c.long_breaks,       FALSE, 'Files are probably missing'),
    ( 5, 'days',    'Rows fell more than 20% from the day before',    c.thin_days,         FALSE, 'A file may be incomplete'),
    ( 6, 'stocks',  'Open or close outside the low-high range',       s.impossible,        FALSE, 'Impossible price'),
    ( 7, 'stocks',  'Zero or negative price, volume or turnover',     s.not_positive,      FALSE, 'Impossible value'),
    ( 8, 'stocks',  'Average price paid outside the low-high range',  s.bad_average,       FALSE, 'Volume or turnover is in the wrong unit'),
    ( 9, 'stocks',  'Previous close is not the last close we have',   s.broken_chain,      FALSE, 'A day is missing or wrong'),
    (10, 'F&O',     'Open outside the low-high range',                f.impossible,        FALSE, 'Impossible price'),
    (11, 'F&O',     'Zero or negative price, volume or turnover',     f.not_positive,      FALSE, 'Impossible value'),
    (12, 'F&O',     'Contract trades after its expiry',               f.after_expiry,      FALSE, 'Wrong expiry date'),
    (13, 'F&O',     'No lot size or index level since 8 Jul 2024',    f.missing_new_fields, FALSE, 'The new format always has both'),
    (14, 'F&O',     'Futures average price far outside the range',   f.bad_average,       FALSE, 'Wrong lot size or turnover unit'),
    (15, 'F&O',     'Busy option far below its minimum value',        f.option_too_cheap,  FALSE, 'Wrong strike, type or price'),
    (16, 'F&O',     'Days without exactly 3 NIFTY futures',           n.wrong_days,        FALSE, 'A contract is missing'),
    (17, 'F&O',     'Stock future without a stock price that day',    v.no_stock_price,    FALSE, 'Symbols do not match'),
    (18, 'F&O',     'Stock future over 25% away from its stock',      v.far_from_stock,    FALSE, 'One of the two prices is wrong'),
    (19, 'days',    'Weekdays without trading',                       c.weekday_holidays,  TRUE,  'Market holidays'),
    (20, 'stocks',  'Stock returns after days away',                  s.returns,           TRUE,  'It left the EQ series or was suspended: no daily return across the gap'),
    (21, 'stocks',  'Opened over 21% below the last close',           s.corporate_actions, TRUE,  'Split, bonus or demerger: use v_adjusted_price'),
    (22, 'stocks',  'Other one-day moves over 21%',                   s.big_moves,         TRUE,  'Real moves, listed below: keep them'),
    (23, 'F&O',     'Close outside the low-high range',               f.close_outside,     TRUE,  'NSE calculates the close of thinly traded futures'),
    (24, 'F&O',     'Traded, but no open, high or low',               f.traded_no_high,    TRUE,  'NSE left them blank for a few lots'),
    (25, 'F&O',     'No settlement price',                            f.no_settle,         TRUE,  'Options only: use close_price'),
    (26, 'F&O',     'Untraded option: close over 5% from settlement', f.stale_close,       TRUE,  'The close is an old trade: value options with settle_price'),
    (27, 'F&O',     'Contract missing on some days of its life',      l.with_gaps,         TRUE,  'NSE drops options nobody holds and relists them'),
    (28, 'F&O',     'Contract ends before its expiry date',           l.ended_early,       TRUE,  'Expiry moved, stock left F&O, or option dropped')
) AS checks (check_no, area, check_name, found, known, note)
ORDER BY check_no;

\echo
\echo '=== 2. Check 22 in detail: real one-day moves over 21% ==='
WITH trading_days AS (
    SELECT trade_date, row_number() OVER (ORDER BY trade_date) AS day_no FROM dim_date WHERE is_trading_day
),
stock_days AS (
    SELECT f.*, t.day_no,
           lag(f.close_price) OVER w AS last_close,
           lag(t.day_no)      OVER w AS last_day_no
    FROM fact_eq_daily f JOIN trading_days t USING (trade_date)
    WINDOW w AS (PARTITION BY f.instrument_id ORDER BY f.trade_date)
)
SELECT trade_date, symbol, last_close, open_price, close_price,
       round(100 * (close_price / last_close - 1), 1) AS move_pct,
       round(turnover / 10000000)                     AS turnover_crore
FROM stock_days JOIN dim_instrument USING (instrument_id)
WHERE day_no = last_day_no + 1 AND open_price >= 0.79 * last_close
  AND close_price NOT BETWEEN 0.79 * last_close AND 1.21 * last_close
ORDER BY trade_date, symbol;
