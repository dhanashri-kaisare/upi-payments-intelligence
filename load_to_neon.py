import pandas as pd
from sqlalchemy import create_engine
import os
from dotenv import load_dotenv

load_dotenv()
engine = create_engine(os.getenv("DATABASE_URL"))

df = pd.read_csv("data/clean/upi_monthly_clean.csv")
df.to_sql("upi_monthly", engine, if_exists="replace", index=False)
print(f"Uploaded! Total rows: {len(df)}")