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
- month_start (DATE, first day of month, e.g., '2023-06-01' to '2026-11-01')
- volume_mn (NUMERIC, total monthly UPI transactions in millions)
- avg_daily_volume_mn (NUMERIC, average daily transactions in millions)
- value_cr (NUMERIC, total monthly transaction value in INR crores)
- avg_daily_value_cr (NUMERIC, average daily transaction value in INR crores)

Rules:
- Return ONLY the SQL query, no markdown fences, no explanation.
- Use ONLY SELECT or WITH ... SELECT.
- Always include LIMIT 50 unless aggregating a single row.
- Average ticket size in INR = (value_cr * 10.0) / volume_mn.
"""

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