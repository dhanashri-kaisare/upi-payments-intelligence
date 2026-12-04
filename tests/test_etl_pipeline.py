"""ETL end-to-end on a fresh warehouse (runs on DuckDB, and PostgreSQL when TEST_POSTGRES_URL is set)."""
import pandas as pd

from etl import run_etl
from warehouse import Warehouse
from conftest import make_rows, write_raw


def table(url, sql):
    w = Warehouse(url)
    try:
        return w.query(sql)
    finally:
        w.close()


def test_load_audit_and_calendar(db_url, raw_dir):
    write_raw(raw_dir, make_rows(months=6, skip={2}))          # Mar-2024 missing
    s = run_etl(raw_dir, db_url)
    assert s["status"] == "SUCCESS_WITH_WARNINGS"
    assert (s["rows_in"], s["rows_loaded"], s["rows_rejected"]) == (5, 5, 0)
    assert s["missing_months"] == ["Mar-2024"]

    assert len(table(db_url, "SELECT * FROM upi_monthly")) == 5
    dim = table(db_url, "SELECT * FROM dim_month ORDER BY month_start")
    assert len(dim) == 6 and dim["has_data"].tolist() == [True, True, False, True, True, True]
    audit = table(db_url, "SELECT * FROM etl_audit").iloc[0]
    assert audit["months_missing"] == 1 and audit["missing_months"] == "Mar-2024"


def test_rerun_is_idempotent(db_url, raw_dir):
    write_raw(raw_dir, make_rows(months=6))
    run_etl(raw_dir, db_url)
    first = table(db_url, "SELECT month_start, volume_mn, value_cr, days_covered FROM upi_monthly ORDER BY 1")
    run_etl(raw_dir, db_url)
    second = table(db_url, "SELECT month_start, volume_mn, value_cr, days_covered FROM upi_monthly ORDER BY 1")
    pd.testing.assert_frame_equal(first, second)
    assert len(table(db_url, "SELECT * FROM dim_month")) == 6
    assert len(table(db_url, "SELECT * FROM etl_audit")) == 2     # audit is append-only by design


def test_bad_rows_are_quarantined_not_loaded(db_url, raw_dir):
    rows = make_rows(months=4)
    rows[1][0] = "Smarch-2024"
    rows[2][1] = -1
    write_raw(raw_dir, rows)
    s = run_etl(raw_dir, db_url)
    assert (s["rows_in"], s["rows_loaded"], s["rows_rejected"]) == (4, 2, 2)
    rej = table(db_url, "SELECT reason, source_row FROM etl_rejects ORDER BY source_row")
    assert rej["reason"].tolist() == ["unparseable_month", "non_positive_value"]
    assert len(table(db_url, "SELECT * FROM upi_monthly")) == 2


def test_audit_reconciles_with_tables(db_url, raw_dir):
    rows = make_rows(months=5)
    rows[0][0] = "bad"
    write_raw(raw_dir, rows + [rows[3]])                      # one bad month + one identical duplicate
    run_etl(raw_dir, db_url)
    a = table(db_url, "SELECT * FROM etl_audit").iloc[0]
    assert a["rows_in"] == a["rows_loaded"] + a["rows_rejected"]
    assert a["rows_loaded"] == len(table(db_url, "SELECT * FROM upi_monthly"))
    assert a["rows_rejected"] == len(table(db_url, "SELECT * FROM etl_rejects"))


def test_raw_dir_is_source_of_truth_removed_months_are_dropped(db_url, raw_dir):
    path = write_raw(raw_dir, make_rows(months=6))
    run_etl(raw_dir, db_url)
    write_raw(raw_dir, make_rows(months=4), name=path.name)   # file now has fewer months
    run_etl(raw_dir, db_url)
    assert len(table(db_url, "SELECT * FROM upi_monthly")) == 4


def test_failed_run_never_wipes_existing_data(db_url, raw_dir):
    write_raw(raw_dir, make_rows(months=4))
    run_etl(raw_dir, db_url)
    empty = raw_dir.parent / "empty"
    empty.mkdir()
    s = run_etl(empty, db_url)
    assert s["status"] == "FAILED"
    assert len(table(db_url, "SELECT * FROM upi_monthly")) == 4
    assert table(db_url, "SELECT status FROM etl_audit ORDER BY run_at DESC").iloc[0, 0] == "FAILED"


def test_v1_text_table_is_migrated_not_destroyed(db_url, raw_dir):
    """The v1 loader created upi_monthly with month_start as TEXT and no primary key."""
    w = Warehouse(db_url)
    with w.transaction() as tx:
        tx.execute("CREATE TABLE upi_monthly (month_start TEXT, volume_mn DOUBLE PRECISION)")
        tx.execute("INSERT INTO upi_monthly VALUES ('2023-06-01', 9335.06)")
    w.close()
    write_raw(raw_dir, make_rows(months=3))
    s = run_etl(raw_dir, db_url)
    assert s["migrated_v1_table"] is True
    assert len(table(db_url, "SELECT * FROM upi_monthly_v1_backup")) == 1
    assert len(table(db_url, "SELECT * FROM upi_monthly")) == 3
