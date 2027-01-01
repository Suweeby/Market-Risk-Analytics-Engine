-- =====================================================================
-- 14_daily_var.sql : the VaR and ES of every day, by every method,
--                    and which holdings cause the newest one
-- Run as riskdesk_user, then fill both tables (about a minute):
--   psql -U riskdesk_user -d riskdesk -h localhost -f sql/14_daily_var.sql
--   python -m src.risk.daily_var --load
-- Creates two empty tables. Safe to re-run: existing tables are kept.
--
-- A row of daily_var says: "at the close of as_of, this method expected the NEXT trading day to
-- lose no more than var_95, on 95 days out of 100". It uses only the days up to as_of,
-- so it can be compared with what really happened the day after (Module 4).
--
-- All rows are about TODAY's portfolio, like the replay (13). Filling the tables
-- replaces everything in them. It is not a diary of numbers reported in the past.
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

-- The newest main VaR and ES, shared out over the holdings. The parts add up to them; the own VaRs don't,
-- because the holdings don't all have their bad days together. Cash has no risk, so it has no row.
CREATE TABLE IF NOT EXISTS var_driver (
    holding      TEXT           PRIMARY KEY,
    as_of        DATE           NOT NULL REFERENCES dim_date(trade_date),
    own_var_95   NUMERIC(16,2)  NOT NULL,   -- the VaR of this holding alone
    part_var_95  NUMERIC(16,2)  NOT NULL,   -- its part of the main 95% VaR. Negative = it takes risk away, like a hedge.
    part_es_975  NUMERIC(16,2)  NOT NULL    -- its part of the main 97.5% ES
);
