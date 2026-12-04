"""sql/20_bank_failures.sql against independently computed (pandas) answers, on every backend."""
import numpy as np
import pandas as pd
import pytest

from etl import run_etl
from etl_banks import run_bank_etl
from sqlfile import SQL_DIR, load_queries
from warehouse import Warehouse
from conftest import make_bank_rows, write_bank_file, write_raw

Q = load_queries(SQL_DIR / "20_bank_failures.sql")
N = 12
# Oct: bank 1 (largest) and bank 12 (tiny) both have a very high TD%; bank 5 has a bad refund SR;
# bank 7 has no reversal data at all.
OCT_TD = {1: 3.0, 12: 3.0}


def oct_rows():
    rows = make_bank_rows(N, td_overrides=OCT_TD, vol_overrides={12: 5.0}, seed=1)
    rows[4][9] = 40.0
    rows[6][6] = rows[6][7] = rows[6][8] = rows[6][9] = "-"
    return rows


@pytest.fixture
def bank_db(db_url, raw_dir):
    """Sep + Oct bank files (+ Dec, leaving Nov missing) and matching national monthly totals."""
    sep, dec = make_bank_rows(N, seed=0), make_bank_rows(N, seed=2)
    write_bank_file(raw_dir, sep, name="upi_remitter_banks_2026-09.xlsx")
    write_bank_file(raw_dir, oct_rows(), name="upi_remitter_banks_2026-10.xlsx")
    write_bank_file(raw_dir, dec, name="upi_remitter_banks_2026-12.xlsx")

    def national(rows, month, days):
        vol = sum(r[2] * r[3] / 100 for r in rows)          # approved volume -> ratio exactly 1.0
        return [month, vol, vol / days, vol * 1200, vol * 1200 / days]
    write_raw(raw_dir, [national(sep, "September-2026", 30), national(oct_rows(), "October-2026", 31),
                        national(dec, "December-2026", 31)], name="upi_monthly_x.csv")
    run_etl(raw_dir, db_url)
    run_bank_etl(raw_dir, db_url)
    return db_url


def run(url, name, month=None):
    q = load_queries(SQL_DIR / "20_bank_failures.sql", month=month)[name]
    w = Warehouse(url)
    try:
        return w.query(q)
    finally:
        w.close()


def oct_frame():
    df = pd.DataFrame(oct_rows(), columns=["sr", "bank", "vol", "appr", "bd", "td", "rev", "drs", "auto", "refund"])
    for c in ["rev", "drs", "auto", "refund"]:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    return df


# Dec is the latest loaded month, so most queries need month="2026-10-01" to look at October.
OCT = "2026-10-01"


def test_expected_queries_exist():
    assert set(Q) == {"bank_ranking", "decline_breakdown", "udir_reliability",
                      "high_decline_flags", "bank_td_trend", "national_reconciliation"}


def test_default_month_is_the_latest_loaded_month(bank_db):
    r = run(bank_db, "bank_ranking")
    assert set(pd.to_datetime(r["month_start"]).dt.strftime("%Y-%m")) == {"2026-12"}


def test_month_override_selects_another_month(bank_db):
    r = run(bank_db, "bank_ranking", month="2026-09-01")
    assert set(pd.to_datetime(r["month_start"]).dt.strftime("%Y-%m")) == {"2026-09"}


def test_month_override_rejects_injection():
    with pytest.raises(ValueError):
        load_queries(SQL_DIR / "20_bank_failures.sql", month="2026-10-01'); DROP TABLE x;--")


def test_bank_ranking_order_share_and_concentration(bank_db):
    r = run(bank_db, "bank_ranking", month=OCT)
    df = oct_frame().sort_values("vol", ascending=False)
    assert r["bank_name"].tolist() == df["bank"].tolist()
    assert r["volume_rank"].tolist() == list(range(1, N + 1))
    share = 100 * df["vol"] / df["vol"].sum()
    np.testing.assert_allclose(r["volume_share_pct"].astype(float), share, atol=0.011)
    np.testing.assert_allclose(r["cumulative_share_pct"].astype(float), share.cumsum(), atol=0.02)
    assert float(r["cumulative_share_pct"].iloc[-1]) == pytest.approx(100.0, abs=0.01)


def test_decline_breakdown_uses_volume_weighted_national_rate(bank_db):
    r = run(bank_db, "decline_breakdown", month=OCT)
    df = oct_frame()
    nat_td = (df["vol"] * df["td"]).sum() / df["vol"].sum()
    assert float(r["national_td_pct"].iloc[0]) == pytest.approx(nat_td, abs=0.011)
    simple_avg = df["td"].mean()
    assert abs(nat_td - simple_avg) > 0.05                      # the weighting matters in this data
    top = r.iloc[0]
    assert top["bank_name"] in {"Test Bank 01", "Test Bank 12"} and float(top["td_pct"]) == 3.0
    b1 = r.set_index("bank_name").loc["Test Bank 01"]
    assert float(b1["technical_declines_mn"]) == pytest.approx(df.loc[0, "vol"] * 3.0 / 100, abs=0.011)
    assert float(b1["td_vs_national_pp"]) == pytest.approx(3.0 - nat_td, abs=0.011)


def test_td_share_of_declines_handles_zero_declines(db_url, raw_dir):
    rows = make_bank_rows(3)
    rows[0][4], rows[0][5], rows[0][3] = 0.0, 0.0, 100.0         # no declines at all
    write_bank_file(raw_dir, rows)
    run_bank_etl(raw_dir, db_url)
    r = run(db_url, "decline_breakdown").set_index("bank_name")
    assert pd.isna(r.loc["Test Bank 01", "td_share_of_declines_pct"])


def test_flags_match_an_independent_tukey_calculation(bank_db):
    r = run(bank_db, "high_decline_flags", month=OCT).set_index("bank_name")
    df = oct_frame().set_index("bank")
    q1, q3 = np.percentile(df["td"], [25, 75])
    thr = q3 + 1.5 * (q3 - q1)
    share = 100 * df["vol"] / df["vol"].sum()
    nat = (df["vol"] * df["td"]).sum() / df["vol"].sum()
    expected = {}
    for bank in df.index:
        if df.loc[bank, "td"] > thr:
            expected[bank] = "HIGH" if share[bank] >= 0.5 else "LOW_VOLUME_OUTLIER"
        else:
            expected[bank] = "ABOVE_NATIONAL" if df.loc[bank, "td"] > nat else "OK"
    assert r["decline_flag"].to_dict() == expected
    assert float(r["td_outlier_threshold_pct"].iloc[0]) == pytest.approx(thr, abs=0.011)


def test_material_outlier_is_high_and_tiny_outlier_is_downgraded(bank_db):
    r = run(bank_db, "high_decline_flags", month=OCT).set_index("bank_name")
    assert r.loc["Test Bank 01", "decline_flag"] == "HIGH"
    assert r.loc["Test Bank 12", "decline_flag"] == "LOW_VOLUME_OUTLIER"


def test_reliability_ranks_worst_refund_first_and_ignores_missing_data(bank_db):
    r = run(bank_db, "udir_reliability", month=OCT).set_index("bank_name")
    assert r.loc["Test Bank 05", "refund_sr_rank_worst_first"] == 1
    assert r.loc["Test Bank 05", "reliability_flag"] == "REVIEW"
    assert pd.isna(r.loc["Test Bank 07", "refund_sr_rank_worst_first"])       # no data -> unranked
    assert r.loc["Test Bank 07", "reliability_flag"] == "OK"                  # and never flagged
    # every flag must match an independent calculation (national = volume-weighted, gap = 5 pp)
    df = oct_frame().set_index("bank")
    def nat(col):
        d = df[df[col].notna()]
        return (d["vol"] * d[col]).sum() / d["vol"].sum()
    gap = 5.0
    below = ((df["drs"] < nat("drs") - gap) | (df["auto"] < nat("auto") - gap) | (df["refund"] < nat("refund") - gap)).fillna(False)
    expected = below.map({True: "REVIEW", False: "OK"}).to_dict()
    assert r["reliability_flag"].to_dict() == expected
    assert expected["Test Bank 05"] == "REVIEW"


def test_reversal_rate(bank_db):
    r = run(bank_db, "udir_reliability", month=OCT).set_index("bank_name")
    assert float(r.loc["Test Bank 01", "reversal_rate_pct"]) == pytest.approx(0.3, abs=0.001)


def test_td_trend_is_a_month_over_month_change_and_null_across_a_gap(bank_db):
    t = run(bank_db, "bank_td_trend")
    t["month_start"] = pd.to_datetime(t["month_start"]).dt.strftime("%Y-%m")
    b = t[t["bank_name"] == "Test Bank 01"].set_index("month_start")
    sep_td = make_bank_rows(N, seed=0)[0][5]
    assert pd.isna(b.loc["2026-09", "td_change_pp"])                          # first month
    assert float(b.loc["2026-10", "td_change_pp"]) == pytest.approx(3.0 - sep_td, abs=0.011)
    assert pd.isna(b.loc["2026-12", "td_change_pp"])                          # Nov missing -> not Oct->Dec


def test_reconciliation_ratio(bank_db):
    r = run(bank_db, "national_reconciliation")
    assert len(r) == 3 and np.allclose(r["ratio"].astype(float), 1.0, atol=0.001)


def test_reconciliation_has_null_ratio_when_national_month_absent(db_url, raw_dir):
    write_bank_file(raw_dir, make_bank_rows(4))
    run_bank_etl(raw_dir, db_url)
    w = Warehouse(db_url)
    with w.transaction() as tx:                       # bank data exists but upi_monthly table is empty
        tx.execute("CREATE TABLE IF NOT EXISTS upi_monthly (month_start DATE PRIMARY KEY, volume_mn DOUBLE PRECISION)")
    w.close()
    assert pd.isna(run(db_url, "national_reconciliation")["ratio"].iloc[0])
