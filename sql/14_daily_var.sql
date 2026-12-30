-- =====================================================================
-- 14_daily_var.sql : the VaR and ES of every day, by every method
-- Run as riskdesk_user, then fill the table (about a minute):
--   psql -U riskdesk_user -d riskdesk -h localhost -f sql/14_daily_var.sql
--   python -m src.risk.daily_var --load
-- Creates one empty table. Safe to re-run: an existing table is kept.
--
-- A row says: "at the close of as_of, this method expected the NEXT trading day to
-- lose no more than var_95, on 95 days out of 100". It uses only the days up to as_of,
-- so it can be compared with what really happened the day after (Module 4).
--
-- All rows are about TODAY's portfolio, like the replay (13). Filling the table
-- replaces everything in it. It is not a diary of numbers reported in the past.
-- =====================================================================
\set ON_ERROR_STOP on

CREATE TABLE IF NOT EXISTS daily_var (
    as_of    DATE           NOT NULL REFERENCES dim_date(trade_date),
    method   TEXT           NOT NULL,
    is_main  BOOLEAN        NOT NULL,       -- TRUE for the number to report. The others are there to compare.
    var_95   NUMERIC(16,2)  NOT NULL,       -- rupees; a loss is a positive number here
    var_99   NUMERIC(16,2)  NOT NULL,
    es_975   NUMERIC(16,2)  NOT NULL,       -- the average loss on the worst 2.5% of days
    PRIMARY KEY (as_of, method),
    CONSTRAINT chk_var_order CHECK (0 < var_95 AND var_95 <= var_99)
);

-- Never two main numbers on one day.
CREATE UNIQUE INDEX IF NOT EXISTS uq_daily_var_main ON daily_var (as_of) WHERE is_main;
