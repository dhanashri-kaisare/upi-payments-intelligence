-- 1. Month-over-Month (MoM) & Year-over-Year (YoY) Volume/Value Growth + Avg Ticket Size
-- 1. Month-over-Month (MoM) & Year-over-Year (YoY) Volume/Value Growth + Avg Ticket Size
WITH monthly_metrics AS (
    SELECT 
        month_start,
        volume_mn,
        value_cr,
        ROUND(((value_cr * 10.0) / NULLIF(volume_mn, 0))::numeric, 2) AS avg_ticket_size_inr,
        LAG(volume_mn, 1) OVER (ORDER BY month_start) AS prev_month_vol,
        LAG(volume_mn, 12) OVER (ORDER BY month_start) AS prev_year_vol
    FROM upi_monthly
)
SELECT 
    month_start,
    volume_mn,
    value_cr,
    avg_ticket_size_inr,
    ROUND((100.0 * (volume_mn - prev_month_vol) / NULLIF(prev_month_vol, 0))::numeric, 2) AS mom_vol_growth_pct,
    ROUND((100.0 * (volume_mn - prev_year_vol) / NULLIF(prev_year_vol, 0))::numeric, 2) AS yoy_vol_growth_pct,
    ROUND((AVG(volume_mn) OVER (ORDER BY month_start ROWS BETWEEN 2 PRECEDING AND CURRENT ROW))::numeric, 2) AS rolling_3m_avg_vol
FROM monthly_metrics
ORDER BY month_start;

-- 2. Rank Top Months by Transaction Volume & Festive Surge Detection
SELECT 
    TO_CHAR(month_start, 'Mon-YYYY') AS month_label,
    volume_mn,
    value_cr,
    DENSE_RANK() OVER (ORDER BY volume_mn DESC) AS volume_rank,
    DENSE_RANK() OVER (ORDER BY value_cr DESC) AS value_rank
FROM upi_monthly
ORDER BY volume_rank
LIMIT 10;

-- 3. Financial Year (FY) Summary Aggregation
-- 3. Financial Year (FY) Summary Aggregation
SELECT 
    CASE 
        WHEN EXTRACT(MONTH FROM month_start) >= 4 
        THEN CONCAT('FY ', EXTRACT(YEAR FROM month_start), '-', RIGHT((EXTRACT(YEAR FROM month_start) + 1)::text, 2))
        ELSE CONCAT('FY ', EXTRACT(YEAR FROM month_start) - 1, '-', RIGHT(EXTRACT(YEAR FROM month_start)::text, 2))
    END AS financial_year,
    COUNT(*) AS months_recorded,
    ROUND(SUM(volume_mn)::numeric, 2) AS total_volume_mn,
    ROUND(SUM(value_cr)::numeric, 2) AS total_value_cr,
    ROUND((AVG((value_cr * 10.0) / NULLIF(volume_mn, 0)))::numeric, 2) AS avg_ticket_inr
FROM upi_monthly
GROUP BY 1
ORDER BY 1;