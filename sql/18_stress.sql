-- =====================================================================
-- 18_stress.sql : what would a disaster cost, what moves the portfolio,
--                 and why did it gain or lose?
-- Run as riskdesk_user, then fill the tables (about a minute):
--   psql -U riskdesk_user -d riskdesk -h localhost -f sql/18_stress.sql
--   python -m src.stress.save --load
-- Creates three empty tables. Safe to re-run: existing tables are kept.
--
-- All rows are about TODAY's portfolio, like the replay (13), and one row is about one position.
-- So every result can be added up per share, per sector or for the whole portfolio: join
-- portfolio_position on holding. Filling the tables replaces everything in them.
-- In all three: rupees, and negative = loss.
-- =====================================================================
\set ON_ERROR_STOP on

-- Real crashes and made-up shocks: what each position would gain or lose.
CREATE TABLE IF NOT EXISTS stress_result (
    test           TEXT           NOT NULL,     -- 'NIFTY falls 10%' or '2020-03-23 Covid lockdown'
    test_no        SMALLINT       NOT NULL,     -- the order to show the tests in
    crash_day      DATE,                        -- the day it really happened; empty for a made-up shock
    as_of          DATE           NOT NULL REFERENCES dim_date(trade_date),     -- the day of the portfolio's prices
    nifty_move     NUMERIC(12,8)  NOT NULL,     -- -0.10 = NIFTY falls 10%
    put_estimated  BOOLEAN        NOT NULL,     -- TRUE: no put like ours traded on that crash day, or NSE's price list was too short
    holding        TEXT           NOT NULL,
    pnl            NUMERIC(16,2)  NOT NULL,
    PRIMARY KEY (test, holding)
);

-- The Greeks: what each position gains when one thing changes a little and the rest stays the same.
CREATE TABLE IF NOT EXISTS greek_exposure (
    holding        TEXT           PRIMARY KEY,
    as_of          DATE           NOT NULL REFERENCES dim_date(trade_date),
    beta           NUMERIC(10,6),               -- its average move when NIFTY moves 1%; empty for the put, which has no fixed one
    delta          NUMERIC(16,2)  NOT NULL,     -- NIFTY rises 1%
    gamma          NUMERIC(16,2)  NOT NULL,     -- how much the delta grows when NIFTY rises 1%
    vega           NUMERIC(16,2)  NOT NULL,     -- volatility rises by a tenth
    theta          NUMERIC(16,2)  NOT NULL      -- one calendar day passes
);

-- Every past day's profit, split by cause. The causes of one day and position add up to v_position_pnl.
CREATE TABLE IF NOT EXISTS pnl_attribution (
    trade_date     DATE           NOT NULL REFERENCES dim_date(trade_date),
    holding        TEXT           NOT NULL,
    cause          TEXT           NOT NULL CHECK (cause IN (
                       'nifty',                 -- NIFTY moved
                       'own',                   -- a share's or gold's own move
                       'time',                  -- the put: days passed
                       'volatility',            -- the put: the market got more or less nervous
                       'rest')),                -- the put: not explained, mostly wrong closing prices
    pnl            NUMERIC(16,2)  NOT NULL,
    PRIMARY KEY (trade_date, holding, cause)
);
