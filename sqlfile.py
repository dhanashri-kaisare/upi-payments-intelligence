"""Load named queries from a .sql file ("-- name: x" markers) for the app, tests and scripts."""
from __future__ import annotations

import re
from pathlib import Path

SQL_DIR = Path(__file__).resolve().parent / "sql"
# Queries that analyse "the month under review" start from this CTE body. Passing month=
# swaps it for a fixed month, so the dashboard can look at any loaded month.
LATEST_MONTH_SQL = "SELECT MAX(month_start) AS month_start FROM upi_remitter_banks"


def load_queries(path: str | Path, month: str | None = None) -> dict[str, str]:
    text = Path(path).read_text()
    out: dict[str, str] = {}
    for m in re.finditer(r"-- name: (\w+)\n(.*?)(?=\n-- name:|\Z)", text, re.S):
        body = "\n".join(l for l in m.group(2).splitlines() if not l.strip().startswith("--"))
        body = body.strip().rstrip(";")
        if month is not None and LATEST_MONTH_SQL in body:
            if not re.fullmatch(r"\d{4}-\d{2}-01", month):
                raise ValueError(f"month must be YYYY-MM-01, got {month!r}")
            body = body.replace(LATEST_MONTH_SQL, f"SELECT CAST('{month}' AS DATE) AS month_start")
        out[m.group(1)] = body
    return out
