"""Generate the README "Key facts" block from the warehouse, so published numbers never go stale.

    python facts.py                  # print the markdown block
    python facts.py --update-readme  # rewrite the block between the FACTS markers in README.md
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

import pandas as pd

from sqlfile import SQL_DIR, load_queries
from warehouse import Warehouse

README = Path(__file__).resolve().parent / "README.md"
START, END = "<!-- FACTS:START -->", "<!-- FACTS:END -->"


def _has(wh: Warehouse, table: str) -> bool:
    return len(wh.query(f"SELECT 1 FROM information_schema.tables WHERE table_name = '{table}'")) > 0


def national_facts(wh: Warehouse) -> list[str]:
    df = wh.query("SELECT month_start, volume_mn, value_cr, avg_daily_volume_mn, days_covered "
                  "FROM upi_monthly ORDER BY month_start")
    cal = wh.query("SELECT month_start, days_in_month, has_data FROM dim_month ORDER BY month_start")
    if df.empty:
        return []
    df["month_start"] = pd.to_datetime(df["month_start"])
    first, last = df.iloc[0], df.iloc[-1]
    f_lbl, l_lbl = first["month_start"].strftime("%b %Y"), last["month_start"].strftime("%b %Y")
    missing = pd.to_datetime(cal.loc[~cal["has_data"].astype(bool), "month_start"]).dt.strftime("%b %Y").tolist()

    out = [f"**National data (NPCI UPI Product Statistics):** {len(df)} months, {f_lbl} – {l_lbl}"
           + (f"; missing: {', '.join(missing)}." if missing else "; no gaps in the calendar.")]

    g = (last["avg_daily_volume_mn"] / first["avg_daily_volume_mn"] - 1) * 100
    partial = pd.Timestamp(last["month_start"]).days_in_month > last["days_covered"]
    note = (f" ({l_lbl} is a partial month, {int(last['days_covered'])} of "
            f"{pd.Timestamp(last['month_start']).days_in_month} days, so daily averages are used instead of raw totals)"
            if partial else "")
    out.append(f"**{g:+,.0f}% growth in average daily transaction volume:** "
               f"{first['avg_daily_volume_mn']:,.1f} Mn/day ({f_lbl}) → {last['avg_daily_volume_mn']:,.1f} Mn/day ({l_lbl}){note}.")

    t0, t1 = first["value_cr"] * 10 / first["volume_mn"], last["value_cr"] * 10 / last["volume_mn"]
    out.append(f"**Average ticket size {(t1 / t0 - 1) * 100:+.0f}%:** ₹{t0:,.0f} ({f_lbl}) → ₹{t1:,.0f} ({l_lbl}). "
               f"{l_lbl} value: ₹{last['value_cr']:,.0f} Cr.")
    return out


def bank_facts(wh: Warehouse) -> list[str]:
    if not _has(wh, "upi_remitter_banks"):
        return []
    months = wh.query("SELECT DISTINCT month_start FROM upi_remitter_banks ORDER BY month_start")
    if months.empty:
        return []
    q = load_queries(SQL_DIR / "20_bank_failures.sql")
    rank, decl = wh.query(q["bank_ranking"]), wh.query(q["decline_breakdown"])
    flags, rel = wh.query(q["high_decline_flags"]), wh.query(q["udir_reliability"])
    mlist = pd.to_datetime(months["month_start"]).dt.strftime("%b %Y").tolist()
    month = pd.to_datetime(rank["month_start"].iloc[0]).strftime("%b %Y")

    vol = rank["total_volume_mn"]
    ok = (vol * rank["approved_pct"]).sum() / vol.sum()
    top5 = rank[rank["volume_rank"] <= 5]
    high = flags[flags["decline_flag"] == "HIGH"]
    out = [f"**Bank-wise data (NPCI UPI Ecosystem Statistics, remitter banks):** {', '.join(mlist)} loaded; "
           f"analysis below is for {month}" + (" (a single-month snapshot, so no trend yet)." if len(mlist) == 1 else ".")]
    out.append(f"**{len(rank)} remitter banks, volume-weighted national approval rate {ok:.2f}% and technical decline "
               f"{float(decl['national_td_pct'].iloc[0]):.2f}%.** The 5 largest banks handle "
               f"{float(top5['volume_share_pct'].sum()):.1f}% of volume.")
    out.append("**Largest banks:** " + "; ".join(
        f"{r.bank_name} ({r.volume_share_pct:.1f}% share, TD {r.td_pct:.2f}%)" for r in top5.itertuples()) + ".")
    worst = decl.iloc[0]
    out.append(f"**Highest technical-decline rate:** {worst['bank_name']} at {worst['td_pct']:.2f}% "
               f"({float(worst['td_vs_national_pp']):+.2f} pp vs national).")
    if len(high):
        out.append(f"**{len(high)} material bank(s) flagged as technical-decline outliers** "
                   f"(TD% above {float(flags['td_outlier_threshold_pct'].iloc[0]):.2f}, ≥0.5% of volume): "
                   + ", ".join(f"{r.bank_name} ({r.td_pct:.2f}%)" for r in high.head(5).itertuples()) + ".")
    else:
        out.append("**No material bank exceeds the technical-decline outlier threshold** "
                   f"(TD% > {float(flags['td_outlier_threshold_pct'].iloc[0]):.2f}).")
    out.append(f"**{int((rel['reliability_flag'] == 'REVIEW').sum())} bank(s) flagged for dispute-handling review** "
               "(reversal / UDIR success more than 5 pp below national).")
    return out


def pipeline_facts(wh: Warehouse) -> list[str]:
    a = wh.query("SELECT dataset, rows_in, rows_loaded, rows_rejected, status, run_at FROM etl_audit ORDER BY run_at")
    out = []
    for ds, g in a.groupby("dataset"):
        r = g.iloc[-1]
        out.append(f"`{ds}`: last run {r['status']}, {int(r['rows_loaded'])} of {int(r['rows_in'])} rows loaded, "
                   f"{int(r['rows_rejected'])} quarantined.")
    return out


def facts_markdown(wh: Warehouse) -> str:
    sections = [("National", national_facts(wh)), ("Banks", bank_facts(wh)), ("Pipeline (latest ETL runs)", pipeline_facts(wh))]
    lines = [f"_Generated by `python facts.py` from the loaded data._", ""]
    for title, items in sections:
        if items:
            lines += [f"**{title}**", ""] + [f"* {i}" for i in items] + [""]
    return "\n".join(lines).strip()


def update_readme(block: str, path: Path = README) -> None:
    text = path.read_text(encoding="utf-8")
    if START not in text or END not in text:
        raise SystemExit(f"{path.name} has no {START} / {END} markers")
    new = re.sub(re.escape(START) + r".*?" + re.escape(END), lambda _: f"{START}\n{block}\n{END}", text, flags=re.S)
    path.write_text(new, encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--update-readme", action="store_true")
    ap.add_argument("--db-url", default=None)
    args = ap.parse_args()
    wh = Warehouse(args.db_url)
    try:
        block = facts_markdown(wh)
    finally:
        wh.close()
    if args.update_readme:
        update_readme(block)
        print("README.md updated:\n")
    print(block)
    return 0


if __name__ == "__main__":
    sys.exit(main())
