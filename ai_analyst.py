"""Guarded Text-to-SQL over the UPI warehouse.

Layers: prompt with schema only -> sql_guard.validate_sql (single SELECT, allow-listed
tables, row cap) -> READ ONLY transaction + statement_timeout -> (production) a database
role that only has SELECT on the analytics tables (sql/01_readonly_role.sql).
"""
from __future__ import annotations

import os
import warnings

import pandas as pd

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:  # python-dotenv is optional
    pass

from sql_guard import SQLValidationError, validate_sql  # noqa: F401  (re-exported)
from warehouse import Warehouse

MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")

SCHEMA_PROMPT = """
You are a PostgreSQL expert. Convert the user's question into ONE valid PostgreSQL SELECT query.

Tables you may use (nothing else exists; the bank table may hold only some months):

upi_monthly  -- one row per month that has source data
- month_start (DATE, first day of month, '2023-06-01' to '2026-11-01')
- volume_mn (DOUBLE PRECISION, total UPI transactions in the month, in millions)
- avg_daily_volume_mn (DOUBLE PRECISION, average daily transactions in millions)
- value_cr (DOUBLE PRECISION, total transaction value in INR crores)
- avg_daily_value_cr (DOUBLE PRECISION, average daily value in INR crores)
- days_covered (INTEGER, days of data in that month; below the calendar days means a partial month)

dim_month  -- gap-free month calendar from the first to the last month
- month_start (DATE), fy_label (TEXT, e.g. 'FY 2025-26'), days_in_month (INTEGER),
  has_data (BOOLEAN, FALSE when the month is missing from upi_monthly)

upi_remitter_banks  -- bank-wise remitter statistics, one row per bank per month (NPCI Ecosystem Statistics)
- month_start (DATE), bank_name (TEXT)
- total_volume_mn (DOUBLE PRECISION, the bank's total UPI debit volume in millions)
- approved_pct, bd_pct, td_pct (DOUBLE PRECISION, shares of that bank's own volume, 0-100;
  approved + bd + td = 100. bd = business decline, td = TECHNICAL decline)
- debit_reversal_count_mn, debit_reversal_success_pct, udir_auto_update_sr_pct, udir_refund_sr_pct
  (may be NULL)
National bank-level rates must be VOLUME-WEIGHTED: SUM(total_volume_mn * td_pct) / SUM(total_volume_mn).

Known data limits: April and May of 2024 and 2025 are not in upi_monthly (has_data = FALSE).
The latest month may be partial (days_covered < days_in_month).

RULES:
1. Return ONLY raw SQL. No markdown fences, no explanations, no comments.
2. Dates: full year 2025 -> WHERE month_start >= '2025-01-01' AND month_start <= '2025-12-01'.
   Group by year -> EXTRACT(YEAR FROM month_start). One month -> month_start = '2026-11-01'.
3. Average ticket size in INR = ROUND(((value_cr * 10.0) / NULLIF(volume_mn, 0))::numeric, 2).
4. Growth between two specific months: use conditional aggregation, e.g.
   SELECT ROUND((100.0 * (MAX(CASE WHEN month_start = '2026-11-01' THEN volume_mn END) - MAX(CASE WHEN month_start = '2023-06-01' THEN volume_mn END)) / NULLIF(MAX(CASE WHEN month_start = '2023-06-01' THEN volume_mn END), 0))::numeric, 2) AS growth_pct FROM upi_monthly;
5. For month-over-month or year-over-year comparisons use LAG over dim_month LEFT JOIN upi_monthly
   so gaps give NULL instead of comparing the wrong months.
6. ROUND(expr, 2) needs ::numeric on double precision expressions.
7. Only SELECT or WITH ... SELECT. At most 50 rows.
"""

_wh: Warehouse | None = None
_client = None


def _warehouse() -> Warehouse:
    global _wh
    if _wh is None:
        url = os.getenv("READONLY_DATABASE_URL")
        if not url:
            warnings.warn(
                "READONLY_DATABASE_URL not set: Text-to-SQL is using the main DATABASE_URL. "
                "Create the restricted role in sql/01_readonly_role.sql for production.",
                stacklevel=2,
            )
        _wh = Warehouse(url)
    return _wh


def _llm():
    global _client
    if _client is None:
        from groq import Groq
        _client = Groq(api_key=os.environ["GROQ_API_KEY"])
    return _client


def generate_sql(question: str) -> str:
    resp = _llm().chat.completions.create(
        model=MODEL,
        messages=[{"role": "system", "content": SCHEMA_PROMPT},
                  {"role": "user", "content": question}],
        temperature=0,
    )
    return resp.choices[0].message.content


def ask_upi_data(question: str) -> tuple[str, pd.DataFrame]:
    safe_sql = validate_sql(generate_sql(question))
    return safe_sql, _warehouse().query_readonly(safe_sql, timeout_ms=3000)


if __name__ == "__main__":
    q = input("Ask UPI question: ")
    sql, df = ask_upi_data(q)
    print("\nSQL:", sql)
    print(df)
