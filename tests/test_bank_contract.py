"""Data contract for upi_remitter_banks.

Every test runs twice: on a synthetic NPCI-style file (always, so CI is meaningful) and on the real
file(s) in data/raw (skipped until a *remitter* file is committed).
"""
import pandas as pd
import pytest

from etl_banks import PCT_COLS, SUM_TOLERANCE_PP
from warehouse import Warehouse
from conftest import make_bank_rows, write_bank_file


@pytest.fixture(params=["synthetic", "real"])
def wh(request, tmp_path):
    if request.param == "real":
        url = request.getfixturevalue("real_full_url")
    else:
        from etl import run_etl
        from etl_banks import run_bank_etl
        raw = tmp_path / "raw"
        rows = make_bank_rows(30)
        rows[3][5] = 150                                    # messy rows must be quarantined, not loaded
        rows[7][3] = rows[7][3] - 5                         # in range, but approved+bd+td = 95
        write_bank_file(raw, rows, title_rows=2, total_row=True, fmt="string")
        url = f"duckdb:///{tmp_path / 'c.duckdb'}"
        run_bank_etl(raw, url)
    w = Warehouse(url)
    yield w
    w.close()


def banks(wh):
    return wh.query("SELECT * FROM upi_remitter_banks")


def test_approved_plus_bd_plus_td_is_about_100_for_every_bank(wh):
    df = banks(wh)
    assert len(df) > 0
    total = df["approved_pct"] + df["bd_pct"] + df["td_pct"]
    worst = (total - 100).abs().max()
    assert worst <= SUM_TOLERANCE_PP, (
        f"outcome shares sum to {total[(total - 100).abs().idxmax()]:.2f} for "
        f"{df.loc[(total - 100).abs().idxmax(), 'bank_name']}")


def test_percentages_are_on_a_0_to_100_scale(wh):
    df = banks(wh)
    for c in PCT_COLS:
        vals = df[c].dropna()
        assert vals.between(0, 100).all(), c
    assert df["approved_pct"].median() > 50          # a 0-1 fraction file would put the median below 1


def test_volumes_are_positive_and_reversal_counts_non_negative(wh):
    df = banks(wh)
    assert (df["total_volume_mn"] > 0).all()
    assert (df["debit_reversal_count_mn"].dropna() >= 0).all()


def test_reversals_cannot_exceed_total_volume(wh):
    df = banks(wh).dropna(subset=["debit_reversal_count_mn"])
    assert (df["debit_reversal_count_mn"] <= df["total_volume_mn"]).all()


def test_required_columns_have_no_nulls(wh):
    df = banks(wh)
    assert df[["month_start", "bank_name", "total_volume_mn", "approved_pct", "bd_pct", "td_pct"]].notna().all().all()
    assert (df["bank_name"].str.strip() != "").all()


def test_key_is_unique_and_names_are_clean(wh):
    df = banks(wh)
    assert not df.duplicated(["month_start", "bank_name"]).any()
    assert not df.assign(k=df["bank_name"].str.lower()).duplicated(["month_start", "k"]).any()
    assert (df["bank_name"] == df["bank_name"].str.replace(r"\s+", " ", regex=True).str.strip()).all()


def test_no_summary_row_leaked_into_the_bank_table(wh):
    assert not banks(wh)["bank_name"].str.match(r"(?i)^\s*(grand\s+)?total\b").any()


def test_month_start_is_first_of_month(wh):
    m = pd.to_datetime(banks(wh)["month_start"])
    assert (m.dt.day == 1).all()


def test_schema_types(wh):
    cols = wh.query("SELECT column_name, data_type FROM information_schema.columns "
                    "WHERE table_name = 'upi_remitter_banks'").set_index("column_name")["data_type"].str.upper()
    assert cols["month_start"] == "DATE"
    for c in ["total_volume_mn", *PCT_COLS]:
        assert cols[c] in {"DOUBLE", "DOUBLE PRECISION"}, c


def test_audit_reconciles_with_tables(wh):
    a = wh.query("SELECT * FROM etl_audit WHERE dataset = 'upi_remitter_banks' ORDER BY run_at").iloc[-1]
    assert a["rows_in"] == a["rows_loaded"] + a["rows_rejected"]
    assert a["rows_loaded"] == len(banks(wh))
    n_rej = wh.query("SELECT COUNT(*) n FROM etl_rejects WHERE dataset = 'upi_remitter_banks' "
                     f"AND run_id = '{a['run_id']}'")["n"].iloc[0]
    assert a["rows_rejected"] == n_rej


def test_few_rows_are_rejected_for_inconsistent_outcome_shares(wh):
    """A contract that fails loudly if NPCI changes what the percentages mean."""
    a = wh.query("SELECT * FROM etl_audit WHERE dataset = 'upi_remitter_banks' ORDER BY run_at").iloc[-1]
    bad = wh.query("SELECT COUNT(*) n FROM etl_rejects WHERE dataset = 'upi_remitter_banks' "
                   f"AND run_id = '{a['run_id']}' AND reason = 'outcome_sum_mismatch'")["n"].iloc[0]
    assert bad <= 0.05 * a["rows_in"], f"{bad} of {a['rows_in']} rows failed the Approved+BD+TD check"


def test_bank_volume_is_consistent_with_the_national_monthly_total(wh):
    """Loose unit/double-counting guard: successful bank volume vs national total within 0.5x-1.5x.
    Skipped where the national month is not loaded (the synthetic file has no monthly data)."""
    r = wh.query("""
        SELECT b.month_start, SUM(b.total_volume_mn * b.approved_pct / 100.0) / MAX(u.volume_mn) AS ratio
        FROM upi_remitter_banks b JOIN upi_monthly u ON u.month_start = b.month_start
        GROUP BY b.month_start""") if _has_table(wh, "upi_monthly") else pd.DataFrame()
    if r.empty:
        pytest.skip("no overlapping national month")
    assert r["ratio"].between(0.5, 1.5).all(), r.to_dict("records")


def _has_table(wh, name):
    return len(wh.query(f"SELECT 1 FROM information_schema.tables WHERE table_name = '{name}'")) > 0
