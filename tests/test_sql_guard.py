import pytest

from sql_guard import SQLValidationError, validate_sql

SAFE = [
    "SELECT * FROM upi_monthly",
    "select month_start, volume_mn from upi_monthly where month_start >= '2025-01-01'",
    "WITH a AS (SELECT month_start FROM upi_monthly) SELECT * FROM a",
    "SELECT EXTRACT(YEAR FROM month_start) y, SUM(volume_mn) FROM upi_monthly GROUP BY 1",
    "SELECT d.month_start FROM dim_month d LEFT JOIN upi_monthly f ON f.month_start = d.month_start",
    "```sql\nSELECT 1 FROM upi_monthly\n```",
    "SELECT 'update me' AS note FROM upi_monthly",       # keyword inside a string literal
    "SELECT * FROM upi_monthly;",
]
BLOCKED = [
    "DROP TABLE upi_monthly",
    "UPDATE upi_monthly SET volume_mn = 0",
    "DELETE FROM upi_monthly",
    "SELECT 1; DROP TABLE upi_monthly",
    "SELECT * INTO backup FROM upi_monthly",
    "WITH x AS (DELETE FROM upi_monthly RETURNING *) SELECT * FROM x",
    "SELECT pg_sleep(30)",
    "SELECT * FROM pg_catalog.pg_tables",
    "SELECT * FROM information_schema.tables",
    "SELECT * FROM etl_audit",
    "SELECT * FROM upi_monthly_v1_backup",
    "SELECT * FROM upi_monthly, etl_audit",
    "SELECT * FROM upi_monthly -- sneaky",
    "SELECT * FROM upi_monthly /* sneaky */",
    "COPY upi_monthly TO '/tmp/x'",
    "SET statement_timeout = 0",
    "",
]


@pytest.mark.parametrize("sql", SAFE)
def test_safe_queries_pass_and_are_row_capped(sql):
    out = validate_sql(sql)
    assert out.startswith("SELECT * FROM (") and out.rstrip().endswith("LIMIT 50")


@pytest.mark.parametrize("sql", BLOCKED)
def test_dangerous_queries_are_blocked(sql):
    with pytest.raises(SQLValidationError):
        validate_sql(sql)


def test_a_limit_hidden_in_a_subquery_cannot_bypass_the_row_cap():
    out = validate_sql("SELECT * FROM (SELECT * FROM upi_monthly LIMIT 1000000) t")
    assert out.rstrip().endswith("LIMIT 50")
