import glob
import pandas as pd
import os
import re

DATASETS = {
    "upi_monthly": {
        "pattern": "upi_monthly*",
        "column_map": {
            "month": "month_raw",
            "volume_in_mn": "volume_mn",
            "avg_daily_volume_in_mn": "avg_daily_volume_mn",
            "value_in_cr": "value_cr",
            "avg_daily_value_in_cr": "avg_daily_value_cr",
        },
        "numeric": ["volume_mn", "avg_daily_volume_mn", "value_cr", "avg_daily_value_cr"],
        "key": ["month_start"],
    },
}

def clean_col(c):
    c = str(c).strip().lower()
    c = c.replace("(in mn.)", "in_mn").replace("(in cr.)", "in_cr")
    c = c.replace(".", "").replace(" ", "_")
    c = re.sub(r'[^a-z0-9_]', '', c)
    return c

os.makedirs("data/raw", exist_ok=True)
os.makedirs("data/clean", exist_ok=True)

all_dfs = []
files = glob.glob("data/raw/upi_monthly*")
print(f"Found files: {files}")

for f in files:
    df = pd.read_excel(f)
    df.columns = [clean_col(c) for c in df.columns]
    print(f"\n{f} columns -> {list(df.columns)}")
    # rename using column_map
    df = df.rename(columns=DATASETS["upi_monthly"]["column_map"])
    # keep only needed
    keep = ["month_raw"] + DATASETS["upi_monthly"]["numeric"]
    df = df[keep]
    # clean numeric - remove commas
    for col in DATASETS["upi_monthly"]["numeric"]:
        df[col] = pd.to_numeric(df[col].astype(str).str.replace(",", ""), errors="coerce")
    # parse month like Apr-23, Mar-24
    df["month_start"] = pd.to_datetime(df["month_raw"], format="%B-%Y", errors="coerce")
    all_dfs.append(df)

final = pd.concat(all_dfs, ignore_index=True)
final = final.sort_values("month_start").drop_duplicates("month_start")
final.to_csv("data/clean/upi_monthly_clean.csv", index=False)
print(f"\nSUCCESS! Total rows: {len(final)}")
print(final.head())
print(final.tail())