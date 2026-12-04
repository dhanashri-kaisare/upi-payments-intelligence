"""Text-to-SQL smoke benchmark (needs GROQ_API_KEY and a loaded database).

Run from the repo root:  python evals/text_to_sql_benchmark.py

A question PASSES when the generated SQL passes the guard, executes, and returns rows.
It does NOT yet compare results with expected answers, so the score measures
"valid and runnable", not "correct". Expected-answer scoring is the next step.
"""
import sys, os
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from ai_analyst import ask_upi_data

TEST_QUESTIONS = [
    "Which month had the highest transaction volume?",
    "Which month had the lowest transaction value?",
    "What was the average monthly transaction volume in 2025?",
    "Show the top 5 months by transaction value in crores.",
    "What is the total transaction volume across all months in 2024?",
    "Which month had the lowest average ticket size?",
    "How many months had a transaction volume above 15,000 million?",
    "Compare total transaction value in 2024 vs 2025.",
    "What was the average daily volume in November 2026?",
    "Show all months where average daily value exceeded 90,000 crores.",
    "What is the overall average ticket size across the entire dataset?",
    "Which 3 months had the highest average daily transaction volume?",
    "Show monthly volume and value for Q1 2026 (Jan to Mar 2026).",
    "What was the percentage growth in volume from June 2023 to November 2026?",
    "List the bottom 3 months by transaction volume."
]

passed = 0
for i, q in enumerate(TEST_QUESTIONS, 1):
    try:
        sql, df = ask_upi_data(q)
        assert not df.empty, f"Empty result returned for SQL: {sql}"
        passed += 1
        print(f"[PASS] Q{i}: {q}")
    except Exception as e:
        print(f"[FAIL] Q{i}: {q}\n       Reason: {e}")

print(f"\nBenchmark Score: {passed}/{len(TEST_QUESTIONS)} ({passed/len(TEST_QUESTIONS)*100:.1f}%)")