"""ETL for NPCI UPI Ecosystem Statistics, Remitter-Bank view -> `upi_remitter_banks`.

    python etl_banks.py            (also runs automatically at the end of `python etl.py`)

Input: any data/raw/*remitter* .xlsx/.xls/.csv, one file per month. NPCI's file does not
contain the month as a column, so it is read from the file name (Oct-2026, October_2026,
2026-10) or, failing that, from a title row above the table. A file whose month cannot be
determined is rejected and logged, never guessed.

Same guarantees as etl.py: every rejected row is quarantined in etl_rejects with a reason,
every run is logged in etl_audit (dataset = 'upi_remitter_banks'), and re-runs are
idempotent. The raw directory is the source of truth.
"""
from __future__ import annotations

import json
import re
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from etl import RAW_DIR, clean_col, ensure_schema
from warehouse import Warehouse, resolve_url

DATASET = "upi_remitter_banks"

COLUMN_MAP = {
    "upi_remitter_banks": "bank_name",
    "total_volume_in_mn": "total_volume_mn",
    "approved": "approved_pct",
    "bd": "bd_pct",
    "td": "td_pct",
    "total_debit_reversal_count_in_mn": "debit_reversal_count_mn",
    "debit_reversal_success": "debit_reversal_success_pct",
    "udir_auto_update_sr": "udir_auto_update_sr_pct",
    "udir_refund_sr": "udir_refund_sr_pct",
}
REQUIRED = ["bank_name", "total_volume_mn", "approved_pct", "bd_pct", "td_pct"]
PCT_COLS = ["approved_pct", "bd_pct", "td_pct", "debit_reversal_success_pct",
            "udir_auto_update_sr_pct", "udir_refund_sr_pct"]
NUM_COLS = ["total_volume_mn", "debit_reversal_count_mn", *PCT_COLS]
OUT_COLS = ["month_start", "bank_name", *NUM_COLS, "source_file"]

SUM_TOLERANCE_PP = 0.5      # |approved + bd + td - 100| must not exceed this
RANGE_TOLERANCE_PP = 0.01   # allowed overshoot of 0 / 100 from rounding
SUMMARY_ROW = re.compile(r"^\s*(grand\s+)?total\b", re.IGNORECASE)

_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
_NAME_RE = re.compile(
    r"(?<![a-z])(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*[\s\-_,.']*(\d{4})(?!\d)",
    re.IGNORECASE)
_ISO_RE = re.compile(r"(?<!\d)(\d{4})[-_/.](\d{2})(?!\d)")


# --------------------------------------------------------------------------- helpers
def detect_month(text: str) -> pd.Timestamp:
    """First month-year found in `text` (file name or title row), else NaT."""
    for m in _ISO_RE.finditer(text):
        year, month = int(m.group(1)), int(m.group(2))
        if 2000 <= year <= 2100 and 1 <= month <= 12:   # "2026-27" is a financial year, not a month
            return pd.Timestamp(year=year, month=month, day=1)
    m = _NAME_RE.search(text)
    if m:
        return pd.Timestamp(year=int(m.group(2)), month=_MONTHS[m.group(1)[:3].lower()], day=1)
    return pd.NaT


def normalise_name(value: object) -> str:
    return re.sub(r"\s+", " ", str(value)).strip()


def _to_number(series: pd.Series) -> pd.Series:
    """'92.5%', '1,234.5', ' 7 ', '-', '' -> float (blank markers become NaN)."""
    s = series.astype(str).str.replace(r"[%,\s]", "", regex=True)
    s = s.replace(r"^(?:[-–—]+|nan|none|nil|na|n/a)$", "", regex=True)
    return pd.to_numeric(s, errors="coerce")


def _find_header(grid: pd.DataFrame) -> int | None:
    for i in range(min(len(grid), 15)):
        cells = {clean_col(v) for v in grid.iloc[i].tolist() if pd.notna(v)}
        if "upi_remitter_banks" in cells and any(c.startswith("total_volume") for c in cells):
            return i
    return None


def _read_grid(path: Path) -> pd.DataFrame:
    if path.suffix.lower() in {".xlsx", ".xls"}:
        return pd.read_excel(path, header=None, dtype=object)
    return pd.read_csv(path, header=None, dtype=object, skip_blank_lines=False,
                       on_bad_lines="skip", engine="python")


# --------------------------------------------------------------------------- extract
def extract(raw_dir: Path) -> tuple[list[Path], pd.DataFrame, list[dict]]:
    files = sorted(p for p in Path(raw_dir).iterdir()
                   if "remitter" in p.name.lower() and not p.name.startswith("~$") and p.suffix.lower() in {".xlsx", ".xls", ".csv"})
    frames: list[pd.DataFrame] = []
    file_rejects: list[dict] = []

    def reject_file(path, grid, first_row, reason):
        for i in range(first_row, len(grid)):
            vals = grid.iloc[i].tolist()
            if all(pd.isna(v) for v in vals):
                continue
            file_rejects.append({
                "source_file": path.name, "source_row": i + 1, "raw_month": None,
                "reason": reason,
                "raw_record": json.dumps([None if pd.isna(v) else str(v) for v in vals]),
            })

    for path in files:
        grid = _read_grid(path)
        h = _find_header(grid)
        if h is None:
            reject_file(path, grid, 0, "header_row_not_found")
            continue
        header = [clean_col(v) if pd.notna(v) else f"unnamed_{j}" for j, v in enumerate(grid.iloc[h])]
        body = grid.iloc[h + 1:].copy()
        body.columns = header
        missing = [c for c in COLUMN_MAP if c not in header]
        if missing:
            reject_file(path, grid, h + 1, "schema_missing_columns: " + ",".join(missing))
            continue

        preamble = " ".join(str(v) for v in grid.iloc[:h].to_numpy().ravel() if pd.notna(v))
        month = detect_month(path.stem)
        if pd.isna(month):
            month = detect_month(preamble)
        if pd.isna(month):
            reject_file(path, grid, h + 1, "month_not_detected (put e.g. 'oct-2026' in the file name)")
            continue

        body = body[list(COLUMN_MAP)].rename(columns=COLUMN_MAP)
        body.insert(0, "source_file", path.name)
        body.insert(1, "source_row", body.index + 1)          # 1-based row in the sheet
        body.insert(2, "month_start", month)
        body = body.dropna(how="all", subset=list(COLUMN_MAP.values()))
        frames.append(body)

    cols = ["source_file", "source_row", "month_start", *COLUMN_MAP.values()]
    raw = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=cols)
    return files, raw, file_rejects


# --------------------------------------------------------------------------- validate
def validate(raw: pd.DataFrame) -> tuple[pd.DataFrame, list[dict], list[str]]:
    """Returns (clean rows, reject records, files whose percentages were rescaled 0-1 -> 0-100)."""
    rejects: list[dict] = []
    if raw.empty:
        return pd.DataFrame(columns=OUT_COLS), rejects, []

    work = raw.copy()
    work["month_start"] = pd.to_datetime(work["month_start"])
    work["bank_name"] = work["bank_name"].map(lambda v: "" if pd.isna(v) else normalise_name(v))
    for c in NUM_COLS:
        work[c] = _to_number(work[c])

    def reject(frame: pd.DataFrame, mask: pd.Series, reason: str) -> pd.DataFrame:
        for idx in frame.index[mask]:
            r = raw.loc[idx]
            rejects.append({
                "source_file": r["source_file"], "source_row": int(r["source_row"]),
                "raw_month": pd.Timestamp(r["month_start"]).strftime("%Y-%m"),
                "reason": reason,
                "raw_record": json.dumps({c: (None if pd.isna(r[c]) else str(r[c]))
                                          for c in ["bank_name", *NUM_COLS]}),
            })
        return frame[~mask]

    work = reject(work, work["bank_name"].map(lambda v: bool(SUMMARY_ROW.match(v))), "summary_row_excluded")
    work = reject(work, work["bank_name"] == "", "missing_bank_name")
    work = reject(work, work[["total_volume_mn", "approved_pct", "bd_pct", "td_pct"]].isna().any(axis=1),
                  "null_or_non_numeric")

    # Some exports give fractions (0.925) instead of percentages (92.5): detect per file.
    scaled: list[str] = []
    totals = work["approved_pct"] + work["bd_pct"] + work["td_pct"]
    for fname, idx in work.groupby("source_file").groups.items():
        if 0.9 <= totals.loc[idx].median() <= 1.1:
            work.loc[idx, PCT_COLS] = work.loc[idx, PCT_COLS] * 100
            scaled.append(fname)

    work = reject(work, work["total_volume_mn"] <= 0, "non_positive_volume")
    in_range = work[PCT_COLS].apply(lambda c: c.isna() | c.between(-RANGE_TOLERANCE_PP, 100 + RANGE_TOLERANCE_PP))
    work = reject(work, ~in_range.all(axis=1), "pct_out_of_range")
    work = reject(work, work["debit_reversal_count_mn"] < 0, "negative_reversal_count")
    gap = (work["approved_pct"] + work["bd_pct"] + work["td_pct"] - 100).abs()
    work = reject(work, gap > SUM_TOLERANCE_PP, "outcome_sum_mismatch")

    work = work.assign(_key=work["bank_name"].str.lower())
    rounded = work[NUM_COLS].round(6).assign(month_start=work["month_start"], _key=work["_key"])
    distinct = rounded.groupby(["month_start", "_key"])[NUM_COLS].nunique(dropna=False).max(axis=1)
    conflicting = {k for k, v in distinct.items() if v > 1}
    in_conflict = pd.Series([(m, k) in conflicting for m, k in zip(work["month_start"], work["_key"])],
                            index=work.index, dtype=bool)
    work = reject(work, in_conflict, "duplicate_bank_conflicting")
    work = reject(work, work.duplicated(["month_start", "_key"], keep="first"), "duplicate_bank_identical")

    clean = work[OUT_COLS].sort_values(["month_start", "bank_name"]).reset_index(drop=True)
    return clean, rejects, scaled


# -------------------------------------------------------------------------- load
UPSERT_SQL = """
INSERT INTO upi_remitter_banks
    (month_start, bank_name, total_volume_mn, approved_pct, bd_pct, td_pct,
     debit_reversal_count_mn, debit_reversal_success_pct, udir_auto_update_sr_pct,
     udir_refund_sr_pct, source_file, loaded_at)
SELECT CAST(month_start AS DATE), bank_name, total_volume_mn, approved_pct, bd_pct, td_pct,
       debit_reversal_count_mn, debit_reversal_success_pct, udir_auto_update_sr_pct,
       udir_refund_sr_pct, source_file, CURRENT_TIMESTAMP
FROM upi_remitter_banks_stage
ON CONFLICT (month_start, bank_name) DO UPDATE SET
    total_volume_mn = EXCLUDED.total_volume_mn,
    approved_pct = EXCLUDED.approved_pct,
    bd_pct = EXCLUDED.bd_pct,
    td_pct = EXCLUDED.td_pct,
    debit_reversal_count_mn = EXCLUDED.debit_reversal_count_mn,
    debit_reversal_success_pct = EXCLUDED.debit_reversal_success_pct,
    udir_auto_update_sr_pct = EXCLUDED.udir_auto_update_sr_pct,
    udir_refund_sr_pct = EXCLUDED.udir_refund_sr_pct,
    source_file = EXCLUDED.source_file,
    loaded_at = EXCLUDED.loaded_at
"""
DELETE_STALE_SQL = """
DELETE FROM upi_remitter_banks WHERE NOT EXISTS (
    SELECT 1 FROM upi_remitter_banks_stage s
    WHERE CAST(s.month_start AS DATE) = upi_remitter_banks.month_start
      AND s.bank_name = upi_remitter_banks.bank_name)
"""


def run_bank_etl(raw_dir: Path = RAW_DIR, db_url: str | None = None) -> dict:
    files, raw, file_rejects = extract(raw_dir)
    if not files:
        return {"status": "SKIPPED", "files": []}

    run_id = uuid.uuid4().hex[:12]
    run_at = datetime.now(timezone.utc).replace(tzinfo=None)
    clean, rejects, scaled = validate(raw)
    all_rejects = file_rejects + rejects
    rows_in = len(raw) + len(file_rejects)
    real_problems = [r for r in all_rejects if r["reason"] != "summary_row_excluded"]

    if clean.empty:
        status = "FAILED"
    elif real_problems:
        status = "SUCCESS_WITH_WARNINGS"
    else:
        status = "SUCCESS"

    months = sorted(clean["month_start"].dt.strftime("%Y-%m").unique()) if not clean.empty else []
    audit = pd.DataFrame([{
        "run_id": run_id, "run_at": run_at, "dataset": DATASET,
        "source_files": ", ".join(p.name for p in files),
        "rows_in": rows_in, "rows_loaded": len(clean), "rows_rejected": len(all_rejects),
        "months_expected": 0, "months_missing": 0,
        "missing_months": "", "status": status,
    }])
    reject_df = pd.DataFrame(all_rejects)
    if not reject_df.empty:
        reject_df.insert(0, "run_id", run_id)
        reject_df["dataset"] = DATASET

    wh = Warehouse(resolve_url(db_url))
    try:
        with wh.transaction() as tx:
            ensure_schema(tx)
            if not clean.empty:
                stage = clean.copy()
                stage["month_start"] = stage["month_start"].dt.date
                tx.write_df("upi_remitter_banks_stage", stage)
                tx.execute(DELETE_STALE_SQL)
                tx.execute(UPSERT_SQL)
                tx.execute("DROP TABLE upi_remitter_banks_stage")
            tx.append_df("etl_rejects", reject_df)
            tx.append_df("etl_audit", audit)
    finally:
        wh.close()

    return {
        "run_id": run_id, "status": status, "files": [p.name for p in files], "months": months,
        "rows_in": rows_in, "rows_loaded": len(clean), "rows_rejected": len(all_rejects),
        "reject_reasons": reject_df["reason"].value_counts().to_dict() if not reject_df.empty else {},
        "pct_rescaled_files": scaled,
    }


def print_summary(s: dict) -> None:
    if s["status"] == "SKIPPED":
        print("Bank ETL: no *remitter* file in data/raw, skipped")
        return
    print(f"Bank ETL run {s['run_id']}: {s['status']}")
    print(f"  files / months : {len(s['files'])} / {', '.join(s['months']) or '-'}")
    print(f"  rows in/loaded/rejected: {s['rows_in']} / {s['rows_loaded']} / {s['rows_rejected']}")
    for reason, n in s["reject_reasons"].items():
        print(f"    - {reason}: {n}")
    for f in s["pct_rescaled_files"]:
        print(f"  NOTE: {f} had fractional percentages (0-1); rescaled to 0-100")


def main() -> int:
    s = run_bank_etl(RAW_DIR, None)
    print_summary(s)
    return 1 if s["status"] == "FAILED" else 0


if __name__ == "__main__":
    sys.exit(main())
