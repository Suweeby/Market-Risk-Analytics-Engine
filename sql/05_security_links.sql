-- =====================================================================
-- 05_security_links.sql : which symbols are really the same share?
-- Run as riskdesk_user:
--   psql -U riskdesk_user -d riskdesk -h localhost -f sql/05_security_links.sql
-- Creates one view and changes no data. Safe to re-run.
--
-- A renamed company gets a new instrument_id: ZOMATO became ETERNAL.
-- This view gives both the same security_id, so their prices can be joined
-- into one history.
--
-- How they are matched: an Indian share's ISIN is INE + 4 characters for the
-- company + 2 for the type of share + 2 serial + 1 check digit. A split changes
-- only the last three, so the first 9 identify the share. Two exceptions use the
-- full ISIN: funds (INF...), where one fund house shares the first 9, and DVR
-- shares, which differ from the same company's ordinary shares only in the serial.
-- =====================================================================
\set ON_ERROR_STOP on

CREATE OR REPLACE VIEW v_security AS
WITH stocks AS (
    SELECT instrument_id, symbol, isin,
           CASE WHEN isin LIKE 'INE%' AND symbol NOT LIKE '%DVR' THEN left(isin, 9)
                ELSE coalesce(isin, symbol) END AS link_key,
           (SELECT min(trade_date) FROM fact_eq_daily f WHERE f.instrument_id = d.instrument_id) AS first_day,
           (SELECT max(trade_date) FROM fact_eq_daily f WHERE f.instrument_id = d.instrument_id) AS last_day
    FROM dim_instrument d
    WHERE instrument_type = 'EQ'
)
SELECT min(instrument_id) OVER same_share                       AS security_id,     -- shared by all its symbols
       instrument_id,
       symbol,
       first_value(symbol) OVER (PARTITION BY link_key
                                 ORDER BY last_day DESC NULLS LAST, instrument_id DESC) AS current_symbol,
       CASE WHEN isin LIKE 'INF%' THEN 'Fund' ELSE 'Stock' END  AS kind,            -- Fund = ETF
       count(*) OVER same_share                                 AS symbols_used,    -- 1 = never renamed
       first_day,
       last_day
FROM stocks
WINDOW same_share AS (PARTITION BY link_key);
