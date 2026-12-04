"""Data contract + invariants on the REAL committed NPCI files (DuckDB)."""
import pandas as pd
import pytest

from warehouse import Warehouse


@pytest.fixture(scope="module")
def wh(real_wh_url):
    w = Warehouse(real_wh_url)
    yield w
    w.close()


def test_schema_contract(wh):
    cols = wh.query("SELECT column_name, data_type FROM information_schema.columns "
                    "WHERE table_name = 'upi_monthly'").set_index("column_name")["data_type"]
    assert cols["month_start"].upper() == "DATE"
    for c in ["volume_mn", "avg_daily_volume_mn", "value_cr", "avg_daily_value_cr"]:
        assert cols[c].upper() in {"DOUBLE", "DOUBLE PRECISION"}
    assert cols["days_covered"].upper() in {"INTEGER", "INT"}


def test_no_nulls_and_values_positive(wh):
    df = wh.query("SELECT * FROM upi_monthly")
    assert len(df) > 0
    assert df[["month_start", "volume_mn", "avg_daily_volume_mn", "value_cr",
               "avg_daily_value_cr", "days_covered"]].notna().all().all()
    assert (df[["volume_mn", "avg_daily_volume_mn", "value_cr", "avg_daily_value_cr"]] > 0).all().all()


def test_month_start_is_unique_and_first_of_month(wh):
    df = wh.query("SELECT month_start FROM upi_monthly")
    m = pd.to_datetime(df["month_start"])
    assert m.is_unique and (m.dt.day == 1).all()


def test_total_equals_daily_average_times_days_covered(wh):
    df = wh.query("SELECT * FROM upi_monthly")
    assert (df["volume_mn"] / df["avg_daily_volume_mn"] - df["days_covered"]).abs().max() < 0.05
    assert (df["value_cr"] / df["avg_daily_value_cr"] - df["days_covered"]).abs().max() < 0.05


def test_days_covered_never_exceeds_the_calendar_month(wh):
    df = wh.query("SELECT u.days_covered, d.days_in_month FROM upi_monthly u "
                  "JOIN dim_month d ON d.month_start = u.month_start")
    assert (df["days_covered"] <= df["days_in_month"]).all() and (df["days_covered"] >= 1).all()


def test_calendar_is_gap_free_and_flags_match_the_fact_table(wh):
    dim = wh.query("SELECT * FROM dim_month ORDER BY month_start")
    m = pd.to_datetime(dim["month_start"])
    assert (m.diff().dropna().dt.days.between(28, 31)).all()
    assert len(m) == len(pd.date_range(m.min(), m.max(), freq="MS"))
    n_fact = wh.query("SELECT COUNT(*) AS n FROM upi_monthly")["n"].iloc[0]
    assert int(dim["has_data"].sum()) == n_fact


def test_audit_reconciles_rows(wh):
    a = wh.query("SELECT * FROM etl_audit").iloc[-1]
    assert a["rows_in"] == a["rows_loaded"] + a["rows_rejected"]
    assert a["rows_loaded"] == wh.query("SELECT COUNT(*) AS n FROM upi_monthly")["n"].iloc[0]


def test_real_data_has_no_rejected_rows(wh):
    assert wh.query("SELECT COUNT(*) AS n FROM etl_rejects")["n"].iloc[0] == 0


@pytest.mark.xfail(reason="Apr/May 2024 and Apr/May 2025 are missing from the source files "
                          "(only page 1 of NPCI's table was exported). Add page 2 of each "
                          "financial year to data/raw/ and this test will pass.", strict=False)
def test_no_missing_months(wh):
    gaps = wh.query("SELECT COUNT(*) AS n FROM dim_month WHERE NOT has_data")["n"].iloc[0]
    assert gaps == 0
