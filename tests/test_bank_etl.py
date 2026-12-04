"""Remitter-bank ETL: parsing, data-quality rules, idempotency, audit (DuckDB; PostgreSQL if configured)."""
import json

import pandas as pd
import pytest

from etl_banks import (NUM_COLS, SUM_TOLERANCE_PP, detect_month, extract, run_bank_etl, validate)
from warehouse import Warehouse
from conftest import make_bank_rows, write_bank_file


def table(url, sql):
    w = Warehouse(url)
    try:
        return w.query(sql)
    finally:
        w.close()


def load(raw_dir, **kw):
    """extract + validate on a directory containing one prepared file."""
    files, raw, file_rejects = extract(raw_dir)
    clean, rejects, scaled = validate(raw)
    return clean, rejects + file_rejects, scaled


def reasons(rejects):
    return sorted(r["reason"] for r in rejects)


# ------------------------------------------------------------------- month detection
@pytest.mark.parametrize("text,expected", [
    ("upi_remitter_banks_2026-10", "2026-10-01"),
    ("UPI-Remitter-Bank-wise-Oct-2026", "2026-10-01"),
    ("remitter_october_2026", "2026-10-01"),
    ("Remitter Banks Oct'2026 (1)", "2026-10-01"),
    ("remitter_2026_03", "2026-03-01"),
    ("UPI Remitter statistics for September 2026", "2026-09-01"),
])
def test_detect_month_formats(text, expected):
    assert detect_month(text) == pd.Timestamp(expected)


@pytest.mark.parametrize("text", ["remitter_banks", "remitter_2026-27", "remitter_2026-13", ""])
def test_detect_month_does_not_guess(text):
    assert pd.isna(detect_month(text))


# --------------------------------------------------------------------- file parsing
@pytest.mark.parametrize("fmt", ["plain", "string", "fraction"])
@pytest.mark.parametrize("ext", ["xlsx", "csv"])
def test_all_number_formats_and_file_types_load_identically(raw_dir, fmt, ext):
    rows = make_bank_rows(8)
    write_bank_file(raw_dir, rows, name=f"upi_remitter_banks_2026-10.{ext}", fmt=fmt, title_rows=3, total_row=True)
    clean, rej, scaled = load(raw_dir)
    assert len(clean) == 8 and reasons(rej) == ["summary_row_excluded"]
    assert clean["td_pct"].round(2).tolist() == [r[5] for r in rows]
    assert clean["total_volume_mn"].round(2).tolist() == [r[2] for r in rows]
    assert (scaled != []) == (fmt == "fraction")           # fractions detected and rescaled to 0-100


def test_month_comes_from_file_name_and_is_first_of_month(raw_dir):
    write_bank_file(raw_dir, make_bank_rows(3), name="upi_remitter_banks_2026-10.csv")
    clean, _, _ = load(raw_dir)
    assert set(clean["month_start"]) == {pd.Timestamp("2026-10-01")}


def test_month_falls_back_to_title_row(raw_dir):
    path = write_bank_file(raw_dir, make_bank_rows(3), name="remitter_banks.csv", title_rows=1)
    df = pd.read_csv(path, header=None, dtype=object)
    df.iloc[0, 0] = "UPI Remitter Bank-wise Statistics for October 2026"
    df.to_csv(path, header=False, index=False)
    clean, rej, _ = load(raw_dir)
    assert len(clean) == 3 and set(clean["month_start"]) == {pd.Timestamp("2026-10-01")}


def test_file_without_a_detectable_month_is_rejected_not_guessed(raw_dir):
    write_bank_file(raw_dir, make_bank_rows(3), name="remitter_banks.csv")
    clean, rej, _ = load(raw_dir)
    assert clean.empty and all(r["reason"].startswith("month_not_detected") for r in rej)


def test_missing_columns_reject_the_file(raw_dir):
    path = write_bank_file(raw_dir, make_bank_rows(3), name="upi_remitter_banks_2026-10.csv")
    df = pd.read_csv(path, header=None, dtype=object)
    df.iloc[0, 5] = "Technical Declines"                   # header drift: "TD%" renamed
    df.to_csv(path, header=False, index=False)
    clean, rej, _ = load(raw_dir)
    assert clean.empty and rej and all(r["reason"].startswith("schema_missing_columns: td") for r in rej)


def test_non_remitter_files_and_excel_lock_files_are_ignored(raw_dir):
    write_bank_file(raw_dir, make_bank_rows(3))
    (raw_dir / "~$upi_remitter_banks_2026-10.xlsx").write_bytes(b"lock")
    (raw_dir / "upi_monthly_2023-24.csv").write_text("Month\n")
    files, _, _ = extract(raw_dir)
    assert [f.name for f in files] == ["upi_remitter_banks_2026-10.xlsx"]


# ------------------------------------------------------------------ validation rules
def test_clean_data_passes_with_no_rejects(raw_dir):
    write_bank_file(raw_dir, make_bank_rows(10))
    clean, rej, scaled = load(raw_dir)
    assert len(clean) == 10 and rej == [] and scaled == []


@pytest.mark.parametrize("col,value,reason", [
    (2, None, "null_or_non_numeric"), (3, "n/a", "null_or_non_numeric"),
    (2, 0, "non_positive_volume"), (2, -5, "non_positive_volume"),
    (5, 101.5, "pct_out_of_range"), (4, -1.0, "pct_out_of_range"),
    (7, 120, "pct_out_of_range"), (9, -3, "pct_out_of_range"),
    (6, -1, "negative_reversal_count"),
])
def test_bad_values_are_quarantined_with_a_reason(raw_dir, col, value, reason):
    rows = make_bank_rows(5)
    rows[2][col] = value
    write_bank_file(raw_dir, rows)
    clean, rej, _ = load(raw_dir)
    assert len(clean) == 4 and reasons(rej) == [reason]


def test_outcomes_must_sum_to_100(raw_dir):
    rows = make_bank_rows(5)
    rows[1][3] = rows[1][3] - 5                            # approved + bd + td = 95
    write_bank_file(raw_dir, rows)
    clean, rej, _ = load(raw_dir)
    assert len(clean) == 4 and reasons(rej) == ["outcome_sum_mismatch"]


def test_rounding_noise_within_tolerance_is_accepted(raw_dir):
    rows = make_bank_rows(3)
    rows[0][3] = round(rows[0][3] + SUM_TOLERANCE_PP * 0.8, 2)
    write_bank_file(raw_dir, rows)
    clean, rej, _ = load(raw_dir)
    assert len(clean) == 3 and rej == []


def test_blank_optional_columns_are_loaded_as_null_not_rejected(raw_dir):
    rows = make_bank_rows(4)
    rows[1][6] = rows[1][7] = rows[1][8] = rows[1][9] = "-"
    write_bank_file(raw_dir, rows)
    clean, rej, _ = load(raw_dir)
    assert len(clean) == 4 and rej == []
    assert clean.loc[1, ["debit_reversal_count_mn", "udir_refund_sr_pct"]].isna().all()


def test_missing_bank_name_and_summary_variants(raw_dir):
    rows = make_bank_rows(5)
    rows[0][1] = None
    rows[1][1] = "Grand Total"
    rows[2][1] = "TOTAL"
    write_bank_file(raw_dir, rows)
    clean, rej, _ = load(raw_dir)
    assert len(clean) == 2 and reasons(rej) == ["missing_bank_name"] + ["summary_row_excluded"] * 2


def test_bank_names_are_whitespace_normalised(raw_dir):
    rows = make_bank_rows(2)
    rows[0][1] = "  Test   Bank  01 "
    write_bank_file(raw_dir, rows)
    clean, _, _ = load(raw_dir)
    assert clean["bank_name"].tolist()[0] == "Test Bank 01"


def test_identical_duplicate_keeps_one_and_conflicting_rejects_all(raw_dir):
    rows = make_bank_rows(4)
    conflict = list(rows[1]); conflict[2] = conflict[2] + 100
    write_bank_file(raw_dir, rows + [rows[0][:], conflict])
    clean, rej, _ = load(raw_dir)
    assert reasons(rej) == ["duplicate_bank_conflicting"] * 2 + ["duplicate_bank_identical"]
    assert clean["bank_name"].tolist() == ["Test Bank 01", "Test Bank 03", "Test Bank 04"]


def test_reject_records_keep_the_original_values_and_row_number(raw_dir):
    rows = make_bank_rows(4)
    rows[2][5] = 150
    write_bank_file(raw_dir, rows, title_rows=2)
    _, rej, _ = load(raw_dir)
    assert rej[0]["source_row"] == 6                        # 2 title rows + header + 3rd data row
    assert json.loads(rej[0]["raw_record"])["bank_name"] == "Test Bank 03"
    assert rej[0]["raw_month"] == "2026-10"


# --------------------------------------------------------------------- pipeline
def test_pipeline_loads_audits_and_reconciles(db_url, raw_dir):
    rows = make_bank_rows(8)
    rows[2][5] = 150
    write_bank_file(raw_dir, rows, total_row=True)
    s = run_bank_etl(raw_dir, db_url)
    assert s["status"] == "SUCCESS_WITH_WARNINGS"
    assert (s["rows_in"], s["rows_loaded"], s["rows_rejected"]) == (9, 7, 2)
    a = table(db_url, "SELECT * FROM etl_audit WHERE dataset = 'upi_remitter_banks'").iloc[0]
    assert a["rows_in"] == a["rows_loaded"] + a["rows_rejected"]
    assert a["rows_loaded"] == len(table(db_url, "SELECT * FROM upi_remitter_banks"))
    assert a["rows_rejected"] == len(table(db_url, "SELECT * FROM etl_rejects WHERE dataset = 'upi_remitter_banks'"))


def test_summary_rows_alone_do_not_raise_a_warning(db_url, raw_dir):
    write_bank_file(raw_dir, make_bank_rows(5), total_row=True)
    assert run_bank_etl(raw_dir, db_url)["status"] == "SUCCESS"


def test_rerun_is_idempotent(db_url, raw_dir):
    write_bank_file(raw_dir, make_bank_rows(8))
    q = ("SELECT month_start, bank_name, total_volume_mn, approved_pct, bd_pct, td_pct "
         "FROM upi_remitter_banks ORDER BY 1, 2")
    run_bank_etl(raw_dir, db_url)
    first = table(db_url, q)
    run_bank_etl(raw_dir, db_url)
    pd.testing.assert_frame_equal(first, table(db_url, q))
    assert len(table(db_url, "SELECT * FROM etl_audit WHERE dataset = 'upi_remitter_banks'")) == 2


def test_multiple_months_coexist_and_a_corrected_file_replaces_its_month(db_url, raw_dir):
    write_bank_file(raw_dir, make_bank_rows(6), name="upi_remitter_banks_2026-09.xlsx")
    write_bank_file(raw_dir, make_bank_rows(6, seed=1), name="upi_remitter_banks_2026-10.xlsx")
    run_bank_etl(raw_dir, db_url)
    assert table(db_url, "SELECT COUNT(*) n FROM upi_remitter_banks")["n"][0] == 12
    write_bank_file(raw_dir, make_bank_rows(4, seed=1), name="upi_remitter_banks_2026-10.xlsx")  # fewer banks
    run_bank_etl(raw_dir, db_url)
    by = table(db_url, "SELECT CAST(month_start AS VARCHAR) m, COUNT(*) n FROM upi_remitter_banks GROUP BY 1 ORDER BY 1")
    assert dict(zip(by["m"], by["n"])) == {"2026-09-01": 6, "2026-10-01": 4}


def test_failed_run_never_wipes_loaded_data(db_url, raw_dir):
    write_bank_file(raw_dir, make_bank_rows(5))
    run_bank_etl(raw_dir, db_url)
    for f in raw_dir.iterdir():
        f.unlink()
    write_bank_file(raw_dir, make_bank_rows(5), name="upi_remitter_banks_NOMONTH.csv")
    s = run_bank_etl(raw_dir, db_url)
    assert s["status"] == "FAILED"
    assert len(table(db_url, "SELECT * FROM upi_remitter_banks")) == 5


def test_no_bank_file_is_a_clean_skip(db_url, raw_dir):
    raw_dir.mkdir()
    assert run_bank_etl(raw_dir, db_url)["status"] == "SKIPPED"


def test_audit_tables_are_shared_with_the_monthly_etl(db_url, raw_dir):
    from etl import run_etl
    from conftest import make_rows, write_raw
    write_raw(raw_dir, make_rows(months=3))
    write_bank_file(raw_dir, make_bank_rows(4))
    run_etl(raw_dir, db_url)
    run_bank_etl(raw_dir, db_url)
    ds = table(db_url, "SELECT dataset, COUNT(*) n FROM etl_audit GROUP BY 1 ORDER BY 1")
    assert dict(zip(ds["dataset"], ds["n"])) == {"upi_monthly": 1, "upi_remitter_banks": 1}


def test_existing_step1_audit_rows_are_backfilled(db_url, raw_dir):
    """A Step 1 database has etl_audit without a dataset column; Step 2 must migrate it."""
    w = Warehouse(db_url)
    with w.transaction() as tx:
        tx.execute("CREATE TABLE etl_audit (run_id TEXT PRIMARY KEY, run_at TIMESTAMP NOT NULL, source_files TEXT, "
                   "rows_in INTEGER NOT NULL, rows_loaded INTEGER NOT NULL, rows_rejected INTEGER NOT NULL, "
                   "months_expected INTEGER, months_missing INTEGER, missing_months TEXT, status TEXT NOT NULL)")
        tx.execute("CREATE TABLE etl_rejects (run_id TEXT NOT NULL, source_file TEXT, source_row INTEGER, "
                   "raw_month TEXT, reason TEXT NOT NULL, raw_record TEXT)")
        tx.execute("INSERT INTO etl_audit VALUES ('old1', CURRENT_TIMESTAMP, 'f', 1, 1, 0, 1, 0, '', 'SUCCESS')")
    w.close()
    write_bank_file(raw_dir, make_bank_rows(3))
    run_bank_etl(raw_dir, db_url)
    ds = table(db_url, "SELECT run_id, dataset FROM etl_audit ORDER BY run_id")
    assert ds.set_index("run_id")["dataset"].get("old1") == "upi_monthly"
