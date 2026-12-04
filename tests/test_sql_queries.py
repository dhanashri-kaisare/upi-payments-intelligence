"""The analytical SQL must be correct on a gap-free calendar, on every backend."""
import re
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from etl import run_etl
from warehouse import Warehouse
from conftest import make_rows, write_raw

SQL_FILE = Path(__file__).resolve().parents[1] / "sql" / "10_growth_trends.sql"


def load_queries() -> dict[str, str]:
    text = SQL_FILE.read_text()
    out = {}
    for m in re.finditer(r"-- name: (\w+)\n(.*?)(?=\n-- name:|\Z)", text, re.S):
        body = "\n".join(l for l in m.group(2).splitlines() if not l.strip().startswith("--"))
        out[m.group(1)] = body.strip().rstrip(";")
    return out


QUERIES = load_queries()


@pytest.fixture
def gap_db(db_url, raw_dir):
    """24 months (2023-04 .. 2025-03) with Apr-2024 and May-2024 missing."""
    write_raw(raw_dir, make_rows(start="2023-04-01", months=24, skip={12, 13}))
    run_etl(raw_dir, db_url)
    return db_url


def run(url, name):
    w = Warehouse(url)
    try:
        return w.query(QUERIES[name])
    finally:
        w.close()


def test_all_expected_queries_exist():
    assert set(QUERIES) == {"growth_trends", "top_months", "fy_summary", "data_gaps"}


def test_mom_is_null_after_a_gap_not_a_wrong_comparison(gap_db):
    g = run(gap_db, "growth_trends")
    g["month_start"] = pd.to_datetime(g["month_start"])
    by = g.set_index("month_start")
    assert pd.isna(by.loc["2024-04-01", "mom_vol_growth_pct"])      # missing month itself
    assert pd.isna(by.loc["2024-06-01", "mom_vol_growth_pct"])      # prior month (May) missing
    assert pd.notna(by.loc["2024-07-01", "mom_vol_growth_pct"])     # Jun -> Jul is adjacent


def test_yoy_uses_twelve_calendar_months_not_twelve_rows(gap_db):
    g = run(gap_db, "growth_trends")
    g["month_start"] = pd.to_datetime(g["month_start"])
    by = g.set_index("month_start")
    src = pd.DataFrame(make_rows(start="2023-04-01", months=24, skip={12, 13}),
                       columns=["m", "vol", "a", "b", "c"])
    src["m"] = pd.to_datetime(src["m"], format="%B-%Y")
    vol = src.set_index("m")["vol"]
    expected = (vol["2025-01-01"] / vol["2024-01-01"] - 1) * 100
    assert by.loc["2025-01-01", "yoy_vol_growth_pct"] == pytest.approx(expected, abs=0.011)
    assert pd.isna(by.loc["2024-04-01", "yoy_vol_growth_pct"])     # the missing month itself


def test_rolling_average_only_when_three_real_months_exist(gap_db):
    g = run(gap_db, "growth_trends")
    g["month_start"] = pd.to_datetime(g["month_start"])
    by = g.set_index("month_start")["rolling_3m_avg_vol"]
    assert pd.isna(by["2024-05-01"]) and pd.isna(by["2024-06-01"]) and pd.isna(by["2024-07-01"])
    assert pd.notna(by["2024-08-01"])                               # Jun, Jul, Aug all present
    assert pd.isna(by["2023-04-01"]) and pd.isna(by["2023-05-01"])  # window not yet full


def test_growth_output_covers_every_calendar_month(gap_db):
    assert len(run(gap_db, "growth_trends")) == 24


def test_data_gaps_lists_exactly_the_missing_months(gap_db):
    gaps = run(gap_db, "data_gaps")
    assert pd.to_datetime(gaps["month_start"]).dt.strftime("%Y-%m").tolist() == ["2024-04", "2024-05"]


def test_fy_summary_flags_incomplete_years(gap_db):
    fy = run(gap_db, "fy_summary").set_index("financial_year")
    assert bool(fy.loc["FY 2023-24", "fy_complete"]) is True        # Apr-2023 .. Mar-2024, all present
    assert bool(fy.loc["FY 2024-25", "fy_complete"]) is False       # Apr/May-2024 missing
    assert int(fy.loc["FY 2024-25", "months_with_data"]) == 10


def test_ranking_is_dense_and_ordered(gap_db):
    r = run(gap_db, "top_months")
    assert r["daily_volume_rank"].is_monotonic_increasing and r["daily_volume_rank"].iloc[0] == 1


def test_partial_month_flag_and_daily_growth_neutralises_it(db_url, raw_dir):
    # Feb-2024 has 29 days but only 28 covered; same underlying daily rate as January.
    rows = make_rows(months=2, growth=0.0, days_override={1: 28})
    rows[1][1] = rows[0][2] * 28                                    # total = daily rate * 28
    rows[1][3] = rows[0][4] * 28
    rows[1][2], rows[1][4] = rows[0][2], rows[0][4]
    write_raw(raw_dir, rows)
    run_etl(raw_dir, db_url)
    g = run(db_url, "growth_trends")
    last = g.iloc[-1]
    assert bool(last["is_partial_month"]) is True
    assert last["mom_vol_growth_pct"] < -5                          # raw total looks like a drop...
    assert abs(last["mom_daily_vol_growth_pct"]) < 0.01             # ...daily average shows none
