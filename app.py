import os
import pandas as pd
import plotly.express as px
import streamlit as st
from sqlalchemy import create_engine
from dotenv import load_dotenv
from ai_analyst import ask_upi_data

load_dotenv()
st.set_page_config(page_title="UPI Payments Intelligence", layout="wide")
engine = create_engine(os.environ["DATABASE_URL"])

df = pd.read_sql("SELECT * FROM upi_monthly ORDER BY month_start", engine)
df["avg_ticket_inr"] = (df["value_cr"] * 10.0) / df["volume_mn"]
df["mom_vol_pct"] = df["volume_mn"].pct_change() * 100

st.title("UPI Payments Intelligence Platform (Jun 2023 – Nov 2026)")

# Top KPI Cards
latest = df.iloc[-1]
first = df.iloc[0]
c1, c2, c3, c4 = st.columns(4)
c1.metric("Latest Volume (Nov 2026)", f"{latest['volume_mn']:,.2f} Mn", f"{latest['mom_vol_pct']:.1f}% MoM")
c2.metric("Latest Value (Nov 2026)", f"₹{latest['value_cr']:,.0f} Cr")
c3.metric("Volume Growth (38 Mos)", f"+{((latest['volume_mn']/first['volume_mn'])-1)*100:.0f}%")
c4.metric("Avg Ticket Size (Latest)", f"₹{latest['avg_ticket_inr']:,.0f}")

# Charts
col1, col2 = st.columns(2)
with col1:
    fig1 = px.line(df, x="month_start", y="volume_mn", title="Monthly UPI Transaction Volume (Mn)", markers=True)
    st.plotly_chart(fig1, use_container_width=True)
with col2:
    fig2 = px.line(df, x="month_start", y="avg_ticket_inr", title="Average UPI Ticket Size (INR) — Merchant/Small-Ticket Shift", markers=True)
    st.plotly_chart(fig2, use_container_width=True)

# AI Text-to-SQL Section
st.divider()
st.subheader("Ask the UPI Data (Read-Only Text-to-SQL AI Analyst)")
q = st.text_input("Ask a question (e.g., 'Which 5 months had the highest transaction volume?' or 'Show average ticket size by year')")

if q:
    try:
        sql_used, res_df = ask_upi_data(q)
        with st.expander("Generated & Validated SQL"):
            st.code(sql_used, language="sql")
        st.dataframe(res_df, use_container_width=True)
    except Exception as e:
        st.error(f"Query blocked or failed: {e}")