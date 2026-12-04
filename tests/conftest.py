import os
import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from warehouse import Warehouse  # noqa: E402

TABLES = ["upi_monthly_stage", "upi_monthly", "upi_monthly_v1_backup",
          "dim_month", "etl_audit", "etl_rejects"]
REAL_RAW = ROOT / "data" / "raw"
HEADER = ["Month", "Volume (In Mn.)", "Avg. Daily Volume (In Mn.)",
          "Value (In Cr.)", "Avg. Daily Value (In Cr.)"]


def make_rows(start="2024-01-01", months=6, skip=(), base_vol=10000.0, growth=300.0, days_override=None):
    """Self-consistent NPCI-style rows: avg_daily * days == total. `skip` = month indexes to omit."""
    rows = []
    for i, ts in enumerate(pd.date_range(start, periods=months, freq="MS")):
        if i in skip:
            continue
        days = (days_override or {}).get(i, ts.days_in_month)
        vol = base_vol + growth * i
        val = vol * 120.0
        rows.append([ts.strftime("%B-%Y"), vol, vol / days, val, val / days])
    return rows


def write_raw(directory: Path, rows, name="upi_monthly_test.csv", header=HEADER):
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    pd.DataFrame(rows, columns=header).to_csv(path, index=False)
    return path


def _backends():
    return [
        pytest.param("duckdb", id="duckdb"),
        pytest.param("postgres", id="postgres", marks=pytest.mark.skipif(
            not os.getenv("TEST_POSTGRES_URL"), reason="TEST_POSTGRES_URL not set")),
    ]


@pytest.fixture(params=_backends())
def db_url(request, tmp_path):
    """Fresh, empty warehouse URL on each backend."""
    if request.param == "duckdb":
        yield f"duckdb:///{tmp_path / 'test.duckdb'}"
        return
    url = os.environ["TEST_POSTGRES_URL"]
    w = Warehouse(url)
    with w.transaction() as tx:
        for t in TABLES:
            tx.execute(f"DROP TABLE IF EXISTS {t}")
    w.close()
    yield url


@pytest.fixture
def raw_dir(tmp_path):
    return tmp_path / "raw"


@pytest.fixture(scope="session")
def real_wh_url(tmp_path_factory):
    """ETL on the committed real NPCI files into a DuckDB file (skips if files absent)."""
    from etl import run_etl
    if not list(REAL_RAW.glob("upi_monthly*")):
        pytest.skip("real raw files not present in data/raw")
    url = f"duckdb:///{tmp_path_factory.mktemp('real') / 'real.duckdb'}"
    run_etl(REAL_RAW, url)
    return url


# ------------------------------------------------------------------ remitter-bank fixtures
BANK_HEADER = ["Sr. No.", "UPI Remitter Banks", "Total Volume (In Mn.)", "Approved %", "BD %", "TD%",
               "Total Debit Reversal Count (In Mn.)", "Debit Reversal Success %",
               "UDIR Auto Update SR%", "UDIR Refund SR%"]


def make_bank_rows(n=12, td_overrides=None, vol_overrides=None, seed=0):
    """Synthetic, self-consistent bank rows (approved + bd + td == 100). Obviously fake names."""
    import random
    rng = random.Random(seed)
    rows = []
    for i in range(1, n + 1):
        vol = round(8000 / i ** 1.3 + 5, 2)
        td = round(0.3 + rng.random() * 0.4, 2)
        bd = round(2 + rng.random() * 2, 2)
        td = (td_overrides or {}).get(i, td)
        vol = (vol_overrides or {}).get(i, vol)
        rows.append([i, f"Test Bank {i:02d}", vol, round(100 - td - bd, 2), bd, td,
                     round(vol * 0.003, 3), round(90 + rng.random() * 9, 2),
                     round(85 + rng.random() * 14, 2), round(80 + rng.random() * 19, 2)])
    return rows


def write_bank_file(directory: Path, rows, name="upi_remitter_banks_2026-10.xlsx",
                    title_rows=0, total_row=False, fmt="plain"):
    """Write an NPCI-style remitter-bank file. fmt: plain | string ('92.5%', '1,234.5') | fraction (0.925)."""
    directory.mkdir(parents=True, exist_ok=True)
    body = [list(r) for r in rows]
    for r in body:
        if fmt == "string":
            r[2] = f"{r[2]:,.2f}"
            for j in (3, 4, 5, 7, 8, 9):
                r[j] = f"{r[j]}%"
        elif fmt == "fraction":
            for j in (3, 4, 5, 7, 8, 9):
                r[j] = round(r[j] / 100, 6)
    grid = [["UPI Remitter Bank-wise Statistics"] + [None] * 9 for _ in range(title_rows)]
    grid.append(BANK_HEADER)
    grid += body
    if total_row:
        grid.append([None, "Total", sum(float(str(r[2]).replace(",", "")) for r in body)] + [None] * 7)
    df = pd.DataFrame(grid)
    path = directory / name
    if name.endswith(".csv"):
        df.to_csv(path, header=False, index=False)
    else:
        df.to_excel(path, header=False, index=False)
    return path


@pytest.fixture(scope="session")
def real_full_url(tmp_path_factory):
    """Monthly + remitter-bank ETL on the real committed files (skips if no bank file yet)."""
    from etl import run_etl
    from etl_banks import run_bank_etl
    if not any("remitter" in p.name.lower() for p in REAL_RAW.glob("*")):
        pytest.skip("no *remitter* file in data/raw yet")
    url = f"duckdb:///{tmp_path_factory.mktemp('realfull') / 'full.duckdb'}"
    run_etl(REAL_RAW, url)
    run_bank_etl(REAL_RAW, url)
    return url
