"""UPI ETL v2: NPCI monthly statistics -> validated, idempotent warehouse load.

    python etl.py                       # DATABASE_URL, else duckdb:///data/upi.duckdb
    python etl.py --db-url duckdb:///:memory:

What it guarantees
  * Bad rows are never dropped silently: each one lands in `etl_rejects` with a reason.
  * Every run is logged in `etl_audit` (rows in / loaded / rejected, missing months, status).
  * Re-running on the same files leaves `upi_monthly` and `dim_month` unchanged (idempotent).
    The raw directory is the source of truth: months no longer present are removed.
  * Missing months are detected (not guessed) and reported; nothing is interpolated.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from warehouse import Warehouse, resolve_url

ROOT = Path(__file__).resolve().parent
RAW_DIR = ROOT / "data" / "raw"
CLEAN_CSV = ROOT / "data" / "clean" / "upi_monthly_clean.csv"
SCHEMA_SQL = ROOT / "sql" / "00_schema.sql"

COLUMN_MAP = {
    "month": "month_raw",
    "volume_in_mn": "volume_mn",
    "avg_daily_volume_in_mn": "avg_daily_volume_mn",
    "value_in_cr": "value_cr",
    "avg_daily_value_in_cr": "avg_daily_value_cr",
}
NUMERIC = ["volume_mn", "avg_daily_volume_mn", "value_cr", "avg_daily_value_cr"]
MONTH_FORMATS = (
    "%B-%Y", "%b-%Y", "%B %Y", "%b %Y", "%b-%y", "%B-%y",
    "%Y-%m", "%Y-%m-%d", "%Y-%m-%d %H:%M:%S",
)
# volume / avg_daily_volume should be a whole number of days; allow rounding noise.
DAYS_TOLERANCE = 0.05


# ----------------------------------------------------------------------------- extract
def clean_col(name: object) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(name).strip().lower()).strip("_")


def parse_month(value: object) -> pd.Timestamp:
    """Parse NPCI month labels in several formats; returns first-of-month or NaT."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return pd.NaT
    if isinstance(value, (pd.Timestamp, datetime)):
        return pd.Timestamp(value).replace(day=1).normalize()
    text = str(value).strip()
    for fmt in MONTH_FORMATS:
        try:
            return pd.Timestamp(datetime.strptime(text, fmt)).replace(day=1)
        except ValueError:
            continue
    return pd.NaT


def _read_one(path: Path) -> pd.DataFrame:
    if path.suffix.lower() in {".xlsx", ".xls"}:
        return pd.read_excel(path, dtype=object)
    return pd.read_csv(path, dtype=object)


def extract(raw_dir: Path) -> tuple[list[Path], pd.DataFrame, list[dict]]:
    """Read every upi_monthly* file. A file with missing columns is rejected row by row."""
    files = sorted(
        p for p in Path(raw_dir).glob("upi_monthly*")
        if p.suffix.lower() in {".xlsx", ".xls", ".csv"}
    )
    frames: list[pd.DataFrame] = []
    schema_rejects: list[dict] = []
    for path in files:
        df = _read_one(path)
        df.columns = [clean_col(c) for c in df.columns]
        missing = [c for c in COLUMN_MAP if c not in df.columns]
        if missing:
            for i, rec in enumerate(df.to_dict("records")):
                schema_rejects.append({
                    "source_file": path.name, "source_row": i + 2, "raw_month": None,
                    "reason": "schema_missing_columns: " + ",".join(missing),
                    "raw_record": json.dumps({k: str(v) for k, v in rec.items()}),
                })
            continue
        df = df[list(COLUMN_MAP)].rename(columns=COLUMN_MAP)
        df.insert(0, "source_file", path.name)
        df.insert(1, "source_row", range(2, len(df) + 2))  # 1 = header row
        df = df.dropna(how="all", subset=list(COLUMN_MAP.values()))
        frames.append(df)
    cols = ["source_file", "source_row", *COLUMN_MAP.values()]
    raw = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=cols)
    return files, raw, schema_rejects


# --------------------------------------------------------------------------- validate
def validate(raw: pd.DataFrame) -> tuple[pd.DataFrame, list[dict]]:
    """Apply data-quality rules. Returns (clean rows, reject records)."""
    rejects: list[dict] = []
    if raw.empty:
        return pd.DataFrame(), rejects

    work = raw.copy()
    work["month_start"] = pd.to_datetime(work["month_raw"].map(parse_month))
    for col in NUMERIC:
        work[col] = pd.to_numeric(
            work[col].astype(str).str.replace(r"[,\s]", "", regex=True), errors="coerce"
        )

    def reject(frame: pd.DataFrame, mask: pd.Series, reason: str) -> pd.DataFrame:
        for idx in frame.index[mask]:
            r = raw.loc[idx]
            rejects.append({
                "source_file": r["source_file"], "source_row": int(r["source_row"]),
                "raw_month": None if pd.isna(r["month_raw"]) else str(r["month_raw"]),
                "reason": reason,
                "raw_record": json.dumps({c: str(r[c]) for c in ["month_raw", *NUMERIC]}),
            })
        return frame[~mask]

    work = reject(work, work["month_start"].isna(), "unparseable_month")
    work = reject(work, work[NUMERIC].isna().any(axis=1), "null_or_non_numeric")
    work = reject(work, (work[NUMERIC] <= 0).any(axis=1), "non_positive_value")

    # Reconciliation: totals / daily averages must imply the same whole number of days,
    # and that number cannot exceed the calendar days in the month.
    days_vol = work["volume_mn"] / work["avg_daily_volume_mn"]
    days_val = work["value_cr"] / work["avg_daily_value_cr"]
    dim = work["month_start"].dt.days_in_month
    bad_days = (
        ((days_vol - days_vol.round()).abs() > DAYS_TOLERANCE)
        | ((days_val - days_val.round()).abs() > DAYS_TOLERANCE)
        | (days_vol.round() < 1)
        | (days_vol.round() > dim)
    )
    work = reject(work, bad_days, "daily_avg_inconsistent")
    days_vol = work["volume_mn"] / work["avg_daily_volume_mn"]
    days_val = work["value_cr"] / work["avg_daily_value_cr"]
    work = reject(work, days_vol.round() != days_val.round(), "volume_value_days_mismatch")

    # Duplicates: identical copies -> keep first; conflicting values -> reject all copies.
    rounded = work[NUMERIC].round(6)
    rounded["month_start"] = work["month_start"]
    distinct = rounded.groupby("month_start")[NUMERIC].nunique().max(axis=1)
    conflicting = distinct[distinct > 1].index
    work = reject(work, work["month_start"].isin(conflicting), "duplicate_month_conflicting")
    work = reject(work, work.duplicated("month_start", keep="first"), "duplicate_month_identical")

    if work.empty:
        return pd.DataFrame(), rejects
    clean = work.assign(
        days_covered=(work["volume_mn"] / work["avg_daily_volume_mn"]).round().astype(int)
    )[["month_start", *NUMERIC, "days_covered", "source_file"]]
    return clean.sort_values("month_start").reset_index(drop=True), rejects


# ------------------------------------------------------------------- calendar / gaps
def fy_label(ts: pd.Timestamp) -> str:
    start = ts.year if ts.month >= 4 else ts.year - 1
    return f"FY {start}-{str(start + 1)[-2:]}"


def build_dim_month(clean: pd.DataFrame) -> pd.DataFrame:
    """Gap-free month calendar from first to last month with data."""
    idx = pd.date_range(clean["month_start"].min(), clean["month_start"].max(), freq="MS")
    dim = pd.DataFrame({"month_start": idx})
    dim["fy_label"] = dim["month_start"].map(fy_label)
    dim["days_in_month"] = dim["month_start"].dt.days_in_month
    dim["has_data"] = dim["month_start"].isin(clean["month_start"])
    return dim


# ---------------------------------------------------------------------------- load
def _schema_statements() -> list[str]:
    lines = [ln for ln in SCHEMA_SQL.read_text().splitlines() if not ln.strip().startswith("--")]
    return [s.strip() for s in "\n".join(lines).split(";") if s.strip()]


def ensure_schema(tx) -> bool:
    """Create tables. Migrates the v1 table (month_start stored as TEXT) to a backup."""
    cur = tx.df(
        "SELECT data_type FROM information_schema.columns "
        "WHERE table_name = 'upi_monthly' AND column_name = 'month_start'"
    )
    migrated = False
    if len(cur) and str(cur.iloc[0, 0]).lower() != "date":
        tx.execute("DROP TABLE IF EXISTS upi_monthly_v1_backup")
        tx.execute("ALTER TABLE upi_monthly RENAME TO upi_monthly_v1_backup")
        migrated = True
    for stmt in _schema_statements():
        tx.execute(stmt)
    return migrated


UPSERT_SQL = """
INSERT INTO upi_monthly
    (month_start, volume_mn, avg_daily_volume_mn, value_cr, avg_daily_value_cr,
     days_covered, source_file, loaded_at)
SELECT CAST(month_start AS DATE), volume_mn, avg_daily_volume_mn, value_cr,
       avg_daily_value_cr, days_covered, source_file, CURRENT_TIMESTAMP
FROM upi_monthly_stage
ON CONFLICT (month_start) DO UPDATE SET
    volume_mn = EXCLUDED.volume_mn,
    avg_daily_volume_mn = EXCLUDED.avg_daily_volume_mn,
    value_cr = EXCLUDED.value_cr,
    avg_daily_value_cr = EXCLUDED.avg_daily_value_cr,
    days_covered = EXCLUDED.days_covered,
    source_file = EXCLUDED.source_file,
    loaded_at = EXCLUDED.loaded_at
"""


def run_etl(raw_dir: Path = RAW_DIR, db_url: str | None = None, write_csv: bool = False) -> dict:
    run_id = uuid.uuid4().hex[:12]
    run_at = datetime.now(timezone.utc).replace(tzinfo=None)

    files, raw, schema_rejects = extract(raw_dir)
    clean, rejects = validate(raw)
    all_rejects = schema_rejects + rejects
    rows_in = len(raw) + len(schema_rejects)

    dim = build_dim_month(clean) if not clean.empty else pd.DataFrame()
    missing = [] if dim.empty else [
        d.strftime("%b-%Y") for d in dim.loc[~dim["has_data"], "month_start"]
    ]
    if clean.empty:
        status = "FAILED"
    elif all_rejects or missing:
        status = "SUCCESS_WITH_WARNINGS"
    else:
        status = "SUCCESS"

    audit = pd.DataFrame([{
        "run_id": run_id, "run_at": run_at, "dataset": "upi_monthly",
        "source_files": ", ".join(p.name for p in files),
        "rows_in": rows_in, "rows_loaded": len(clean), "rows_rejected": len(all_rejects),
        "months_expected": None if dim.empty else len(dim),
        "months_missing": None if dim.empty else len(missing),
        "missing_months": ", ".join(missing), "status": status,
    }])
    reject_df = pd.DataFrame(all_rejects)
    if not reject_df.empty:
        reject_df.insert(0, "run_id", run_id)
        reject_df["dataset"] = "upi_monthly"

    wh = Warehouse(resolve_url(db_url))
    try:
        with wh.transaction() as tx:
            migrated = ensure_schema(tx)
            if not clean.empty:
                stage = clean.copy()
                stage["month_start"] = stage["month_start"].dt.date
                tx.write_df("upi_monthly_stage", stage)
                tx.execute(
                    "DELETE FROM upi_monthly WHERE month_start NOT IN "
                    "(SELECT CAST(month_start AS DATE) FROM upi_monthly_stage)"
                )
                tx.execute(UPSERT_SQL)
                tx.execute("DROP TABLE upi_monthly_stage")
                tx.execute("DELETE FROM dim_month")
                dim_out = dim.copy()
                dim_out["month_start"] = dim_out["month_start"].dt.date
                tx.append_df("dim_month", dim_out)
            tx.append_df("etl_rejects", reject_df)
            tx.append_df("etl_audit", audit)
    finally:
        wh.close()

    if write_csv and not clean.empty:
        CLEAN_CSV.parent.mkdir(parents=True, exist_ok=True)
        clean.assign(month_start=clean["month_start"].dt.strftime("%Y-%m-%d")).to_csv(
            CLEAN_CSV, index=False)

    return {
        "run_id": run_id, "status": status, "files": [p.name for p in files],
        "rows_in": rows_in, "rows_loaded": len(clean), "rows_rejected": len(all_rejects),
        "reject_reasons": reject_df["reason"].value_counts().to_dict() if not reject_df.empty else {},
        "months_expected": None if dim.empty else len(dim),
        "missing_months": missing, "migrated_v1_table": migrated if not clean.empty else False,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="UPI ETL v2")
    ap.add_argument("--raw-dir", default=str(RAW_DIR))
    ap.add_argument("--db-url", default=None, help="default: $DATABASE_URL or local DuckDB file")
    ap.add_argument("--no-csv", action="store_true", help="do not write data/clean CSV")
    args = ap.parse_args(argv)

    s = run_etl(Path(args.raw_dir), args.db_url, write_csv=not args.no_csv)
    print(f"ETL run {s['run_id']}: {s['status']}")
    print(f"  files read     : {len(s['files'])}")
    print(f"  rows in/loaded/rejected: {s['rows_in']} / {s['rows_loaded']} / {s['rows_rejected']}")
    for reason, n in s["reject_reasons"].items():
        print(f"    - {reason}: {n}")
    if s["months_expected"]:
        print(f"  calendar months: {s['months_expected']}  (missing: {len(s['missing_months'])})")
    if s["missing_months"]:
        print("  WARNING missing months: " + ", ".join(s["missing_months"]))
    if s["migrated_v1_table"]:
        print("  NOTE: old v1 table renamed to upi_monthly_v1_backup")
    code = 1 if s["status"] == "FAILED" else 0

    # Step 2: bank-wise dataset (skipped silently when no remitter-bank file is present)
    from etl_banks import print_summary, run_bank_etl
    b = run_bank_etl(Path(args.raw_dir), args.db_url)
    print_summary(b)
    return 1 if (code or b["status"] == "FAILED") else 0


if __name__ == "__main__":
    sys.exit(main())
