import os

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st
from dotenv import load_dotenv

from ai_analyst import ask_upi_data
from sql_guard import SQLValidationError
from sqlfile import SQL_DIR, load_queries
from warehouse import Warehouse

load_dotenv()
st.set_page_config(page_title="UPI Payments Intelligence", layout="wide")


@st.cache_resource
def get_warehouse() -> Warehouse:
    return Warehouse(os.environ.get("DATABASE_URL"))


# ------------------------------------------------------------------ national (monthly)
@st.cache_data(ttl=600)
def load_calendar() -> pd.DataFrame:
    """Gap-free month calendar LEFT JOINed to the data: a missing month stays a NaN row,
    so shift()/pct_change() can never compare two months that are not adjacent."""
    df = get_warehouse().query(
        """
        SELECT d.month_start, d.days_in_month, d.has_data,
               f.volume_mn, f.value_cr, f.avg_daily_volume_mn, f.days_covered
        FROM dim_month d
        LEFT JOIN upi_monthly f ON f.month_start = d.month_start
        ORDER BY d.month_start
        """
    )
    df["month_start"] = pd.to_datetime(df["month_start"])
    df["avg_ticket_inr"] = df["value_cr"] * 10.0 / df["volume_mn"]
    df["mom_daily_vol_pct"] = df["avg_daily_volume_mn"].pct_change(fill_method=None) * 100
    return df


def render_national() -> None:
    cal = load_calendar()
    data = cal[cal["has_data"]]
    latest, first = data.iloc[-1], data.iloc[0]
    missing = cal.loc[~cal["has_data"], "month_start"].dt.strftime("%b %Y").tolist()
    partial = latest["days_covered"] < latest["days_in_month"]
    latest_label = latest["month_start"].strftime("%b %Y")
    first_label = first["month_start"].strftime("%b %Y")

    st.caption(f"Source: NPCI UPI Product Statistics (real data), {first_label} – {latest_label}.")
    if missing:
        st.warning(
            f"Data gap: {len(missing)} month(s) are missing from the source files "
            f"({', '.join(missing)}). They are shown as gaps, and growth rates are not "
            f"computed across them."
        )

    daily_growth = (latest["avg_daily_volume_mn"] / first["avg_daily_volume_mn"] - 1) * 100
    c1, c2, c3, c4 = st.columns(4)
    c1.metric(f"Volume ({latest_label})", f"{latest['volume_mn']:,.0f} Mn")
    c2.metric(f"Value ({latest_label})", f"₹{latest['value_cr']:,.0f} Cr")
    c3.metric(
        f"Avg daily volume growth since {first_label}", f"+{daily_growth:,.0f}%",
        f"{latest['mom_daily_vol_pct']:.1f}% MoM (daily avg)"
        if pd.notna(latest["mom_daily_vol_pct"]) else None,
    )
    c4.metric("Avg Ticket Size (latest)", f"₹{latest['avg_ticket_inr']:,.0f}")
    if partial:
        st.caption(
            f"{latest_label} is a partial month in NPCI's data ({int(latest['days_covered'])} of "
            f"{int(latest['days_in_month'])} days). Growth is therefore based on average daily "
            f"volume, which is comparable across months of different length."
        )

    col1, col2 = st.columns(2)
    with col1:
        fig1 = px.line(cal, x="month_start", y="avg_daily_volume_mn", markers=True,
                       title="Average Daily UPI Volume (Mn), gaps shown as breaks")
        fig1.update_traces(connectgaps=False)
        st.plotly_chart(fig1, width="stretch")
    with col2:
        fig2 = px.line(cal, x="month_start", y="avg_ticket_inr", markers=True,
                       title="Average UPI Ticket Size (INR)")
        fig2.update_traces(connectgaps=False)
        st.plotly_chart(fig2, width="stretch")


# --------------------------------------------------------------- bank performance tab
# (column, label, higher_is_worse)
HEAT_METRICS = [
    ("td_pct", "TD %", True),
    ("bd_pct", "BD %", True),
    ("approved_pct", "Approved %", False),
    ("debit_reversal_success_pct", "Debit reversal success %", False),
    ("udir_auto_update_sr_pct", "UDIR auto-update SR %", False),
    ("udir_refund_sr_pct", "UDIR refund SR %", False),
]
BANK_QUERIES = ["bank_ranking", "decline_breakdown", "udir_reliability", "high_decline_flags"]


@st.cache_data(ttl=600)
def bank_months() -> list[str]:
    try:
        df = get_warehouse().query(
            "SELECT DISTINCT month_start FROM upi_remitter_banks ORDER BY month_start DESC")
    except Exception:
        return []
    return pd.to_datetime(df["month_start"]).dt.strftime("%Y-%m-01").tolist()


@st.cache_data(ttl=600)
def bank_frames(month: str) -> dict[str, pd.DataFrame]:
    q = load_queries(SQL_DIR / "20_bank_failures.sql", month=month)
    wh = get_warehouse()
    return {name: wh.query(q[name]) for name in BANK_QUERIES}


@st.cache_data(ttl=600)
def bank_trend() -> pd.DataFrame:
    q = load_queries(SQL_DIR / "20_bank_failures.sql")["bank_td_trend"]
    df = get_warehouse().query(q)
    df["month_start"] = pd.to_datetime(df["month_start"])
    return df


def build_heatmap(df: pd.DataFrame) -> go.Figure:
    """Rows = banks, columns = metrics. Colour = rank among the banks shown, per column
    (red = worst vs peers) because TD% (~0.5) and approval % (~97) cannot share one scale.
    Cell text = the real value."""
    labels = [m[1] for m in HEAT_METRICS]
    badness = pd.DataFrame(index=df.index, columns=labels, dtype=float)
    text = pd.DataFrame(index=df.index, columns=labels, dtype=object)
    for col, label, higher_is_worse in HEAT_METRICS:
        r = df[col].rank(method="average")
        n = int(r.count())
        b = (r - 1) / (n - 1) if n > 1 else r * 0 + 0.5
        badness[label] = b if higher_is_worse else 1 - b
        text[label] = df[col].map(lambda v: "–" if pd.isna(v) else f"{v:.2f}")
    fig = go.Figure(go.Heatmap(
        z=badness.to_numpy(dtype=float), x=labels, y=df["bank_name"].tolist(),
        text=text.to_numpy(), texttemplate="%{text}", colorscale="RdYlGn_r", zmin=0, zmax=1,
        xgap=2, ygap=2, hoverongaps=False,
        hovertemplate="%{y}<br>%{x}: %{text}<extra></extra>",
        colorbar=dict(title="vs peers", tickvals=[0, 1], ticktext=["best", "worst"]),
    ))
    fig.update_yaxes(autorange="reversed")
    fig.update_xaxes(side="top")
    fig.update_layout(height=max(320, 24 * len(df) + 130), margin=dict(l=10, r=10, t=60, b=10))
    return fig


def render_banks() -> None:
    months = bank_months()
    if not months:
        st.info("Bank-wise data is not loaded yet. Add an NPCI *UPI Remitter Bank-wise* file to "
                "`data/raw/` (month in the file name, e.g. `upi_remitter_banks_2026-10.xlsx`) and run `python etl.py`.")
        return

    ctl1, ctl2, ctl3 = st.columns([1, 1, 1])
    month = ctl1.selectbox("Month", months, format_func=lambda m: pd.Timestamp(m).strftime("%b %Y"))
    frames = bank_frames(month)
    ranking, decl, rel, flags = (frames[k] for k in BANK_QUERIES)
    n_banks = len(ranking)
    top_n = (ctl2.slider("Banks shown (by volume)", min(5, n_banks), min(50, n_banks), min(25, n_banks))
             if n_banks > 5 else n_banks)
    sort_by = ctl3.radio("Sort by", ["Volume", "TD % (worst first)"], horizontal=True)

    st.caption(
        "Source: NPCI UPI Ecosystem Statistics, remitter banks (real data). Percentages are shares of each "
        "bank's own volume. TD = technical decline (bank/network failure, fixable); BD = business decline "
        "(customer-side, e.g. insufficient funds). National figures are volume-weighted."
    )

    nat_td = float(decl["national_td_pct"].iloc[0])
    nat_ok = (ranking["total_volume_mn"] * ranking["approved_pct"]).sum() / ranking["total_volume_mn"].sum()
    top5 = float(ranking.loc[ranking["volume_rank"] <= 5, "volume_share_pct"].sum())
    k1, k2, k3, k4 = st.columns(4)
    k1.metric("Banks reporting", f"{n_banks}")
    k2.metric("National approval rate", f"{nat_ok:.2f}%")
    k3.metric("National technical decline", f"{nat_td:.2f}%")
    k4.metric("Top-5 banks' volume share", f"{top5:.1f}%")

    view = ranking.merge(
        rel[["bank_name", "debit_reversal_success_pct", "udir_auto_update_sr_pct", "udir_refund_sr_pct"]],
        on="bank_name", how="left")
    view = view.sort_values(["td_pct", "total_volume_mn"], ascending=False) if sort_by.startswith("TD") \
        else view.sort_values("total_volume_mn", ascending=False)
    shown = view.head(top_n).reset_index(drop=True)

    st.subheader("Bank Performance & Technical Decline Heatmap")
    st.plotly_chart(build_heatmap(shown), width="stretch")
    st.caption("Colour ranks banks against each other within each column (red = worst among the banks shown); "
               "cell text is the real value. Missing reversal/UDIR figures are shown as –.")

    left, right = st.columns(2)
    with left:
        st.subheader("High technical-decline outliers")
        out = flags[flags["decline_flag"].isin(["HIGH", "LOW_VOLUME_OUTLIER"])]
        if out.empty:
            st.success("No bank exceeds the outlier threshold "
                       f"(TD% > {float(flags['td_outlier_threshold_pct'].iloc[0]):.2f}).")
        else:
            st.dataframe(out[["bank_name", "td_pct", "volume_share_pct", "td_outlier_threshold_pct", "decline_flag"]],
                         width="stretch", hide_index=True)
        st.caption("Tukey rule: TD% above Q3 + 1.5 x IQR across banks. HIGH = also at least 0.5% of volume; "
                   "smaller banks are shown as LOW_VOLUME_OUTLIER because their rates are noisy.")
    with right:
        st.subheader("Dispute-handling reliability")
        review = rel[rel["reliability_flag"] == "REVIEW"]
        if review.empty:
            st.success("No bank is more than 5 pp below the national average on reversal or UDIR success.")
        else:
            st.dataframe(review[["bank_name", "total_volume_mn", "debit_reversal_success_pct",
                                 "udir_auto_update_sr_pct", "udir_refund_sr_pct"]],
                         width="stretch", hide_index=True)
        st.caption("REVIEW = debit-reversal, UDIR auto-update or UDIR refund success rate is more than 5 "
                   "percentage points below the volume-weighted national figure.")

    with st.expander("Full bank ranking (volume, market share, TD / BD)"):
        st.dataframe(ranking, width="stretch", hide_index=True)

    trend = bank_trend()
    if trend["month_start"].nunique() > 1:
        st.subheader("TD % over time")
        pick = st.multiselect("Banks", shown["bank_name"].tolist(), default=shown["bank_name"].tolist()[:3])
        t = trend[trend["bank_name"].isin(pick)]
        if not t.empty:
            full = pd.date_range(t["month_start"].min(), t["month_start"].max(), freq="MS")
            wide = t.pivot(index="month_start", columns="bank_name", values="td_pct").reindex(full)
            fig = px.line(wide.reset_index(names="month_start"), x="month_start", y=list(wide.columns), markers=True)
            fig.update_traces(connectgaps=False)
            fig.update_layout(yaxis_title="TD %", legend_title="Bank")
            st.plotly_chart(fig, width="stretch")
    else:
        st.caption("Only one month of bank data is loaded, so this view is a snapshot. Add more months of NPCI "
                   "remitter files to unlock month-over-month TD trends.")


# ------------------------------------------------------------------------------- page
st.title("UPI Payments Intelligence Platform")
tab_nat, tab_bank, tab_ai = st.tabs(["National Trends", "Bank Performance & TD Heatmap", "Ask the Data"])

with tab_nat:
    render_national()
with tab_bank:
    render_banks()
with tab_ai:
    st.subheader("Ask the UPI Data (Read-Only Text-to-SQL AI Analyst)")
    q = st.text_input("Ask a question (e.g. 'Which 5 months had the highest average daily volume?' or "
                      "'Which banks have the highest technical decline rate?')")
    if q:
        try:
            sql_used, res_df = ask_upi_data(q)
            with st.expander("Generated & Validated SQL"):
                st.code(sql_used, language="sql")
            st.dataframe(res_df, width="stretch")
        except SQLValidationError as e:
            st.error(f"Query blocked by the safety guard: {e}")
        except Exception as e:
            st.error(f"Query failed: {e}")
