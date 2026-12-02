import pandas as pd
from sqlalchemy import create_engine
import os

# Yahi wala DATABASE_URL use karo jo ai_analyst me hai
DATABASE_URL = "postgresql://postgres:Dhani581359*@localhost:5433/upi_db"

df = pd.read_csv("data/clean/upi_monthly_clean.csv")
print(f"Rows: {len(df)}")
print(df.head())

engine = create_engine(DATABASE_URL)
df.to_sql("upi_monthly", engine, if_exists="replace", index=False)
print("SUCCESS! Table upi_monthly ban gaya DB me!")