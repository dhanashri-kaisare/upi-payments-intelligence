import os
import re
import pandas as pd
from sqlalchemy import create_engine, text
from dotenv import load_dotenv
from groq import Groq

load_dotenv()
engine = create_engine(os.environ["DATABASE_URL"])
client = Groq(api_key=os.environ["GROQ_API_KEY"])

SCHEMA_PROMPT = """
You are a PostgreSQL expert. Convert the user's question into a single valid PostgreSQL SELECT query.

Table: upi_monthly
Columns:
- month_start (DATE, always stored as the 1st of the month, e.g., '2023-06-01' to '2026-11-01')
- volume_mn (DOUBLE PRECISION, total monthly UPI transactions in millions)
- avg_daily_volume_mn (DOUBLE PRECISION, average daily transactions in millions)
- value_cr (DOUBLE PRECISION, total monthly transaction value in INR crores)
- avg_daily_value_cr (DOUBLE PRECISION, average daily transaction value in INR crores)

CRITICAL POSTGRESQL RULES:
1. Return ONLY raw SQL. Do NOT wrap in ```sql or markdown fences. No explanations.
2. NEVER use MySQL functions like YEAR() or MONTH(). Because month_start is stored as TEXT ('YYYY-MM-DD'), ALWAYS cast it as month_start::date when using EXTRACT, or compare strings directly:
   - For a full year (e.g., 2025): WHERE month_start >= '2025-01-01' AND month_start <= '2025-12-01'
   - Grouping by year: EXTRACT(YEAR FROM month_start::date)
   - For Q1 2026 (Jan to Mar 2026): WHERE month_start >= '2026-01-01' AND month_start <= '2026-03-01'
   - For a specific month (e.g., November 2026): WHERE month_start = '2026-11-01'
3. Average ticket size in INR = ROUND(((value_cr * 10.0) / NULLIF(volume_mn, 0))::numeric, 2).
4. For percentage growth between two specific months (e.g., June 2023 to November 2026), use conditional aggregation:
   SELECT ROUND((100.0 * (MAX(CASE WHEN month_start = '2026-11-01' THEN volume_mn END) - MAX(CASE WHEN month_start = '2023-06-01' THEN volume_mn END)) / NULLIF(MAX(CASE WHEN month_start = '2023-06-01' THEN volume_mn END), 0))::numeric, 2) AS growth_pct FROM upi_monthly;
5. Always use SELECT or WITH ... SELECT, and include LIMIT 50 unless returning a single aggregated row.
6. Whenever using ROUND(expr, 2), ALWAYS cast the expression to ::numeric first, e.g., ROUND((AVG(volume_mn))::numeric, 2), because PostgreSQL does not support ROUND(double precision, integer).
"""

def validate_sql(sql: str) -> str:
    # Strip markdown fences if the LLM still includes them
    cleaned = re.sub(r"^```(?:sql)?\s*|\s*```$", "", sql.strip(), flags=re.IGNORECASE).strip().rstrip(";")
    if ";" in cleaned:
        raise ValueError("Multiple SQL statements are blocked.")
    if not re.match(r"^(SELECT|WITH)\b", cleaned, re.IGNORECASE):
        raise ValueError(f"Only SELECT or WITH queries are permitted. Got: {cleaned[:60]}")
    if FORBIDDEN_KEYWORDS.search(cleaned):
        raise ValueError("Destructive or DDL SQL keyword detected.")
    if not re.search(r"\bLIMIT\b", cleaned, re.IGNORECASE):
        cleaned += " LIMIT 50"
    return cleaned


FORBIDDEN_KEYWORDS = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|TRUNCATE|CREATE|GRANT|REVOKE|COPY|EXECUTE)\b",
    re.IGNORECASE,
)

def validate_sql(sql: str) -> str:
    cleaned = sql.strip().rstrip(";")
    if ";" in cleaned:
        raise ValueError("Multiple SQL statements are blocked.")
    if not re.match(r"^(SELECT|WITH)\b", cleaned, re.IGNORECASE):
        raise ValueError("Only SELECT or WITH queries are permitted.")
    if FORBIDDEN_KEYWORDS.search(cleaned):
        raise ValueError("Destructive or DDL SQL keyword detected.")
    if not re.search(r"\bLIMIT\b", cleaned, re.IGNORECASE):
        cleaned += " LIMIT 50"
    return cleaned

def ask_upi_data(question: str):
    resp = client.chat.completions.create(
        model="openai/gpt-oss-120b",
        messages=[
            {"role": "system", "content": SCHEMA_PROMPT},
            {"role": "user", "content": question},
        ],
        temperature=0,
    )
    raw_sql = resp.choices[0].message.content
    safe_sql = validate_sql(raw_sql)

    with engine.connect() as conn:
        conn.execute(text("SET LOCAL statement_timeout = '3000ms'"))
        df = pd.read_sql(text(safe_sql), conn)

    return safe_sql, df

if __name__ == "__main__":
    q = input("Ask UPI question: ")
    sql, df = ask_upi_data(q)
    print("\nSQL:", sql)
    print(df)