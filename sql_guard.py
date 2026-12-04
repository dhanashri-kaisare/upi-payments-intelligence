"""Validation layer for LLM-generated SQL. Pure Python, no DB or network access.

Defence in depth (the database role and a READ ONLY transaction are the other layers):
  1. exactly one statement, SELECT / WITH only, no comments
  2. forbidden keywords and dangerous functions (INTO blocks SELECT ... INTO new_table)
  3. table allow-list: only analytics tables, CTE names, and known column names
  4. the query is wrapped so the row cap cannot be bypassed by a LIMIT hidden in a subquery
"""
from __future__ import annotations

import re

ALLOWED_TABLES = {"upi_monthly", "dim_month", "upi_remitter_banks"}
KNOWN_COLUMNS = {
    "month_start", "volume_mn", "avg_daily_volume_mn", "value_cr", "avg_daily_value_cr",
    "days_covered", "fy_label", "days_in_month", "has_data",
    "bank_name", "total_volume_mn", "approved_pct", "bd_pct", "td_pct",
    "debit_reversal_count_mn", "debit_reversal_success_pct",
    "udir_auto_update_sr_pct", "udir_refund_sr_pct",
}
MAX_ROWS = 50

FORBIDDEN_KEYWORDS = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|TRUNCATE|CREATE|GRANT|REVOKE|COPY|EXECUTE|CALL|"
    r"MERGE|INTO|VACUUM|ATTACH|DETACH|PRAGMA|SET|RESET|LOCK|REINDEX|COMMENT|DO|EXPORT|IMPORT|INSTALL|LOAD)\b",
    re.IGNORECASE,
)
FORBIDDEN_FUNCTIONS = re.compile(
    r"\b(pg_\w+|lo_\w+|dblink\w*|set_config|current_setting|read_\w+|glob|query_table|"
    r"information_schema|duckdb_\w+|sqlite_\w+)\b",
    re.IGNORECASE,
)


class SQLValidationError(ValueError):
    pass


def _strip_fences(sql: str) -> str:
    return re.sub(r"^```(?:sql)?\s*|\s*```$", "", sql.strip(), flags=re.IGNORECASE).strip()


def _table_refs(sql: str) -> set[str]:
    s = re.sub(r"\bEXTRACT\s*\(\s*\w+\s+FROM\b", "EXTRACT(x,", sql, flags=re.IGNORECASE)
    s = re.sub(r"\bDISTINCT\s+FROM\b", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\bpublic\.", "", s, flags=re.IGNORECASE)
    return {m.lower() for m in re.findall(r"\b(?:FROM|JOIN)\s+([A-Za-z_][\w.]*)", s, flags=re.IGNORECASE)}


def _cte_names(sql: str) -> set[str]:
    return {m.lower() for m in re.findall(r"(?:\bWITH|,)\s*(?:RECURSIVE\s+)?([A-Za-z_]\w*)\s+AS\s*\(", sql, flags=re.IGNORECASE)}


def validate_sql(sql: str, max_rows: int = MAX_ROWS) -> str:
    """Return a safe, row-capped version of `sql`, or raise SQLValidationError."""
    cleaned = _strip_fences(sql).rstrip(";").strip()
    if not cleaned:
        raise SQLValidationError("Empty query.")
    if "--" in cleaned or "/*" in cleaned:
        raise SQLValidationError("SQL comments are not allowed.")
    if ";" in cleaned:
        raise SQLValidationError("Multiple SQL statements are blocked.")
    if not re.match(r"^(SELECT|WITH)\b", cleaned, re.IGNORECASE):
        raise SQLValidationError("Only SELECT or WITH queries are permitted.")

    no_strings = re.sub(r"'(?:[^']|'')*'", "''", cleaned)  # ignore text inside literals
    if FORBIDDEN_KEYWORDS.search(no_strings):
        raise SQLValidationError("Destructive, DDL or session-changing SQL keyword detected.")
    if FORBIDDEN_FUNCTIONS.search(no_strings):
        raise SQLValidationError("Blocked function or system catalog access.")

    allowed = ALLOWED_TABLES | KNOWN_COLUMNS | _cte_names(no_strings)
    unknown = _table_refs(no_strings) - allowed
    if unknown:
        raise SQLValidationError(f"Table not allowed: {', '.join(sorted(unknown))}")
    if re.search(r"\bFROM\s+[\w.]+\s*,\s*[\w.]+", no_strings, re.IGNORECASE):
        raise SQLValidationError("Comma joins are not allowed; use explicit JOIN.")

    return f"SELECT * FROM (\n{cleaned}\n) AS guarded_query LIMIT {int(max_rows)}"
