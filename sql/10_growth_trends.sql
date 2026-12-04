-- Growth and trend analytics. Portable across PostgreSQL and DuckDB.
-- Every query runs on a GAP-FREE month calendar (dim_month LEFT JOIN upi_monthly), so
-- LAG(x, 1) / LAG(x, 12) always mean "1 / 12 calendar months ago". If that month is
-- missing from the source data the result is NULL, never a comparison with the wrong month.
-- Queries are separated by "-- name:" markers (tests/test_sql_queries.py runs each one).

-- name: growth_trends
-- MoM / YoY growth, avg ticket size, 3-month rolling average.
-- "daily" growth uses NPCI's avg-daily figures, which removes the 28/29/30/31-day calendar
-- effect and the partial-month effect (see is_partial_month).
WITH cal AS (
    SELECT d.month_start, d.days_in_month,
           f.volume_mn, f.value_cr, f.avg_daily_volume_mn, f.days_covered
    FROM dim_month d
    LEFT JOIN upi_monthly f ON f.month_start = d.month_start
),
metrics AS (
    SELECT month_start, days_in_month, days_covered,
           volume_mn, value_cr, avg_daily_volume_mn,
           value_cr * 10.0 / NULLIF(volume_mn, 0)  AS avg_ticket_inr,
           LAG(volume_mn, 1)           OVER w AS prev_month_vol,
           LAG(volume_mn, 12)          OVER w AS prev_year_vol,
           LAG(avg_daily_volume_mn, 1)  OVER w AS prev_month_daily_vol,
           LAG(avg_daily_volume_mn, 12) OVER w AS prev_year_daily_vol,
           CASE WHEN COUNT(volume_mn) OVER r3 = 3 THEN AVG(volume_mn) OVER r3 END AS rolling_3m_avg_vol
    FROM cal
    WINDOW w  AS (ORDER BY month_start),
           r3 AS (ORDER BY month_start ROWS BETWEEN 2 PRECEDING AND CURRENT ROW)
)
SELECT month_start,
       volume_mn,
       value_cr,
       ROUND(CAST(avg_ticket_inr AS numeric), 2) AS avg_ticket_inr,
       COALESCE(days_covered < days_in_month, FALSE) AS is_partial_month,
       ROUND(CAST(100.0 * (volume_mn - prev_month_vol) / NULLIF(prev_month_vol, 0) AS numeric), 2) AS mom_vol_growth_pct,
       ROUND(CAST(100.0 * (avg_daily_volume_mn - prev_month_daily_vol) / NULLIF(prev_month_daily_vol, 0) AS numeric), 2) AS mom_daily_vol_growth_pct,
       ROUND(CAST(100.0 * (volume_mn - prev_year_vol) / NULLIF(prev_year_vol, 0) AS numeric), 2) AS yoy_vol_growth_pct,
       ROUND(CAST(100.0 * (avg_daily_volume_mn - prev_year_daily_vol) / NULLIF(prev_year_daily_vol, 0) AS numeric), 2) AS yoy_daily_vol_growth_pct,
       ROUND(CAST(rolling_3m_avg_vol AS numeric), 2) AS rolling_3m_avg_vol
FROM metrics
ORDER BY month_start;

-- name: top_months
-- Rank months by average DAILY volume / value (fair across month lengths and partial months).
SELECT month_start,
       volume_mn,
       avg_daily_volume_mn,
       DENSE_RANK() OVER (ORDER BY avg_daily_volume_mn DESC) AS daily_volume_rank,
       DENSE_RANK() OVER (ORDER BY avg_daily_value_cr DESC)  AS daily_value_rank
FROM upi_monthly
ORDER BY daily_volume_rank
LIMIT 10;

-- name: fy_summary
-- Financial-year summary. Totals are only comparable when fy_complete is TRUE (12 months of data).
-- Ticket size is volume-weighted (sum value / sum volume), not an average of monthly averages.
SELECT d.fy_label AS financial_year,
       COUNT(*) AS months_in_calendar,
       SUM(CASE WHEN d.has_data THEN 1 ELSE 0 END) AS months_with_data,
       (SUM(CASE WHEN d.has_data THEN 1 ELSE 0 END) = 12) AS fy_complete,
       ROUND(CAST(SUM(f.volume_mn) AS numeric), 2) AS total_volume_mn_available,
       ROUND(CAST(SUM(f.value_cr) AS numeric), 2)  AS total_value_cr_available,
       ROUND(CAST(SUM(f.value_cr) * 10.0 / NULLIF(SUM(f.volume_mn), 0) AS numeric), 2) AS weighted_avg_ticket_inr
FROM dim_month d
LEFT JOIN upi_monthly f ON f.month_start = d.month_start
GROUP BY d.fy_label
ORDER BY d.fy_label;

-- name: data_gaps
-- Months inside the covered range that have no source data.
SELECT month_start, fy_label
FROM dim_month
WHERE NOT has_data
ORDER BY month_start;
