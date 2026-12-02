# UPI Payments Intelligence Platform

An end-to-end Data Engineering, SQL Analytics, and Guarded Text-to-SQL platform analyzing **38 months (Jun 2023 – Nov 2026)** of official NPCI Unified Payments Interface (UPI) transaction data.

**Live Demo:** 🚀 https://upi-payments-intelligence-8m6fxpcy5s7wsgf4aoen2b.streamlit.app/

![Dashboard Screenshot](assets/dashboard.png)

---

## Architecture & Pipeline

```text
NPCI Raw Files (.xlsx / .csv)
   └──► etl.py (Schema validation, type coercion, null/duplicate checks)
          ├──► PostgreSQL: upi_monthly (38 clean monthly records)
          └──► PostgreSQL: etl_audit & etl_rejects (run metadata + quarantined rows)
                 └──► sql/queries.sql (MoM/YoY growth via LAG, DENSE_RANK, rolling averages)
                        └──► ai_analyst.py (Read-only Text-to-SQL via Groq Llama 3.3 70B)
                               └──► app.py (Interactive Streamlit + Plotly Dashboard)
```

---

## Key Analytical Findings (Jun 2023 – Nov 2026)

* **+156% Transaction Volume Growth:** Monthly UPI volume scaled from **9,335.06 Mn** (Jun 2023) to **23,909.17 Mn** (Nov 2026), reaching **₹2,985,030 Cr** in monthly transaction value.
* **21% Drop in Average Ticket Size (₹1,580 → ₹1,248):** While overall transaction volume more than doubled, the average value per transaction steadily declined—demonstrating India's structural shift from high-value peer-to-peer transfers to high-frequency daily merchant payments.

---

## Engineering Highlights & Guardrails

* **Idempotent ETL & Audit Logging (`etl.py`):** Normalizes inconsistent NPCI headers and multi-format date strings (`%B-%Y`), strips numeric formatting commas, quarantines invalid rows into `etl_rejects`, and logs row counts per run in `etl_audit`.
* **Advanced PostgreSQL Analytics (`sql/queries.sql`):** Uses CTEs and window functions (`LAG`, `DENSE_RANK`, 3-month moving averages) to track Month-over-Month (MoM) growth, Year-over-Year (YoY) growth, and peak volume months.
* **Read-Only Text-to-SQL Guardrails (`ai_analyst.py`):**
  * Enforces single-statement `SELECT` / `WITH` queries only.
  * Blocks destructive DDL/DML keywords (`INSERT`, `UPDATE`, `DELETE`, `DROP`, `ALTER`, `TRUNCATE`) via regex validation.
  * Applies automatic `LIMIT 50` caps and a `3000ms` PostgreSQL `statement_timeout`.

---

## Text-to-SQL Evaluation Benchmark (`tests/test_questions.py`)


Evaluated across **15 domain-specific analytical queries** covering aggregations, year-over-year comparisons, ticket-size calculations, and date-range filtering:

| Metric | Result |
| :--- | :--- |
| **Total Test Cases** | 15 |
| **Passed (Valid SQL + Accurate Result)** | **15 / 15 (100.0%)** |
| **Unauthorized Write/DDL Queries Blocked** | 100% |

![Benchmark Proof](assets/benchmark.png)

---

## Tech Stack

* **Language & Data:** Python, Pandas, SQLAlchemy, Psycopg2
* **Database:** PostgreSQL (Local + Neon Cloud)
* **AI / LLM:** Groq API (`llama-3.3-70b-versatile`), Guarded Text-to-SQL
* **Frontend & Visualization:** Streamlit, Plotly

---

## How to Run Locally

```bash
# 1. Install dependencies
pip install -r requirements.txt

# 2. Configure environment variables (.env)
# DATABASE_URL=postgresql+psycopg2://user:password@localhost:5432/upi
# GROQ_API_KEY=your_groq_api_key

# 3. Run ETL pipeline to populate PostgreSQL
python etl.py

# 4. Run the 15-question Text-to-SQL benchmark
python tests/test_questions.py

# 5. Launch the Streamlit dashboard
streamlit run app.py
```
