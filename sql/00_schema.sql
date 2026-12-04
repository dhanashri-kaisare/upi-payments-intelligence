-- Warehouse schema. Portable across PostgreSQL and DuckDB. Applied by etl.py (idempotent).
-- Only full-line "--" comments are allowed in this file (the loader splits on ';').

CREATE TABLE IF NOT EXISTS upi_monthly (
    month_start         DATE PRIMARY KEY,
    volume_mn           DOUBLE PRECISION NOT NULL CHECK (volume_mn > 0),
    avg_daily_volume_mn DOUBLE PRECISION NOT NULL CHECK (avg_daily_volume_mn > 0),
    value_cr            DOUBLE PRECISION NOT NULL CHECK (value_cr > 0),
    avg_daily_value_cr  DOUBLE PRECISION NOT NULL CHECK (avg_daily_value_cr > 0),
    days_covered        INTEGER NOT NULL,
    source_file         TEXT,
    loaded_at           TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS dim_month (
    month_start    DATE PRIMARY KEY,
    fy_label       TEXT NOT NULL,
    days_in_month  INTEGER NOT NULL,
    has_data       BOOLEAN NOT NULL
);

CREATE TABLE IF NOT EXISTS etl_audit (
    run_id          TEXT PRIMARY KEY,
    run_at          TIMESTAMP NOT NULL,
    source_files    TEXT,
    rows_in         INTEGER NOT NULL,
    rows_loaded     INTEGER NOT NULL,
    rows_rejected   INTEGER NOT NULL,
    months_expected INTEGER,
    months_missing  INTEGER,
    missing_months  TEXT,
    status          TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS etl_rejects (
    run_id      TEXT NOT NULL,
    source_file TEXT,
    source_row  INTEGER,
    raw_month   TEXT,
    reason      TEXT NOT NULL,
    raw_record  TEXT
);

-- Step 2: both ETLs share the audit tables; tag each row with the dataset it belongs to.
ALTER TABLE etl_audit ADD COLUMN IF NOT EXISTS dataset TEXT;

ALTER TABLE etl_rejects ADD COLUMN IF NOT EXISTS dataset TEXT;

UPDATE etl_audit SET dataset = 'upi_monthly' WHERE dataset IS NULL;

UPDATE etl_rejects SET dataset = 'upi_monthly' WHERE dataset IS NULL;

-- NPCI UPI Ecosystem Statistics, remitter-bank view: one row per bank per month.
-- All percentages are shares of that bank's own total volume, on a 0-100 scale.
-- Approved + BD (business decline) + TD (technical decline) should sum to ~100.
CREATE TABLE IF NOT EXISTS upi_remitter_banks (
    month_start                 DATE NOT NULL,
    bank_name                   TEXT NOT NULL,
    total_volume_mn             DOUBLE PRECISION NOT NULL CHECK (total_volume_mn > 0),
    approved_pct                DOUBLE PRECISION NOT NULL CHECK (approved_pct BETWEEN 0 AND 100),
    bd_pct                      DOUBLE PRECISION NOT NULL CHECK (bd_pct BETWEEN 0 AND 100),
    td_pct                      DOUBLE PRECISION NOT NULL CHECK (td_pct BETWEEN 0 AND 100),
    debit_reversal_count_mn     DOUBLE PRECISION CHECK (debit_reversal_count_mn >= 0),
    debit_reversal_success_pct  DOUBLE PRECISION CHECK (debit_reversal_success_pct BETWEEN 0 AND 100),
    udir_auto_update_sr_pct     DOUBLE PRECISION CHECK (udir_auto_update_sr_pct BETWEEN 0 AND 100),
    udir_refund_sr_pct          DOUBLE PRECISION CHECK (udir_refund_sr_pct BETWEEN 0 AND 100),
    source_file                 TEXT,
    loaded_at                   TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (month_start, bank_name)
);
