-- =====================================================================
-- 12_portfolio.sql : what the simulated Rs 10 crore portfolio holds
-- Run as riskdesk_user, then fill the table:
--   psql -U riskdesk_user -d riskdesk -h localhost -f sql/12_portfolio.sql
--   python -m src.risk.portfolio --load
-- Creates one empty table. Safe to re-run: an existing table is kept.
--
-- value and exposure are different things:
--   value      what the position is worth. All values add up to Rs 10 crore.
--              A future is worth 0 on the day you enter it, because nothing is
--              paid for it (the margin is a deposit and stays in cash).
--   exposure   the rupees that rise and fall with the price. The day's profit is
--              exposure x that day's move, for every kind of position:
--                share, gold   v_daily_return.simple_return
--                future        v_nifty_future.daily_return
--                put           v_nifty_put.daily_move
--              It is negative for a future we sold: that one gains when NIFTY falls.
-- =====================================================================
\set ON_ERROR_STOP on

-- One row per position. Filled by src/risk/portfolio.py from src/risk/portfolio.csv.
CREATE TABLE IF NOT EXISTS portfolio_position (
    holding        TEXT           PRIMARY KEY,      -- a share's current symbol, NIFTY FUT, NIFTY PUT or CASH
    kind           TEXT           NOT NULL CHECK (kind IN ('share', 'gold', 'future', 'put', 'cash')),
    sector         TEXT           NOT NULL,
    as_of          DATE           NOT NULL REFERENCES dim_date(trade_date),     -- bought at this day's prices
    instrument_id  INTEGER        REFERENCES dim_instrument(instrument_id),     -- the exact share or contract
    quantity       BIGINT,                          -- shares or units (lots x lot size); negative = sold
    price          NUMERIC(12,2),
    value          NUMERIC(16,2)  NOT NULL,
    exposure       NUMERIC(16,2)  NOT NULL,

    -- Only cash has no instrument, quantity or price.
    CONSTRAINT chk_cash_fields
        CHECK (num_nonnulls(instrument_id, quantity, price) = CASE kind WHEN 'cash' THEN 0 ELSE 3 END)
);
