-- Bank-level performance from NPCI UPI Ecosystem Statistics (remitter banks).
-- Portable across PostgreSQL and DuckDB. All percentages are on a 0-100 scale and are
-- shares of the bank's OWN volume, so national figures are volume-weighted, never simple averages.
-- Queries marked "month under review" use the latest loaded month; sqlfile.load_queries(month=...)
-- swaps in another month for the dashboard.

-- name: bank_ranking
-- Rank banks by volume, with market share and cumulative share (concentration).
WITH latest AS (
    SELECT MAX(month_start) AS month_start FROM upi_remitter_banks
),
b AS (
    SELECT r.* FROM upi_remitter_banks r JOIN latest l ON r.month_start = l.month_start
),
tot AS (
    SELECT SUM(total_volume_mn) AS total_vol FROM b
)
SELECT b.month_start,
       b.bank_name,
       b.total_volume_mn,
       DENSE_RANK() OVER (ORDER BY b.total_volume_mn DESC) AS volume_rank,
       ROUND(CAST(100.0 * b.total_volume_mn / tot.total_vol AS numeric), 2) AS volume_share_pct,
       ROUND(CAST(100.0 * SUM(b.total_volume_mn) OVER (
                    ORDER BY b.total_volume_mn DESC, b.bank_name
                    ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) / tot.total_vol AS numeric), 2) AS cumulative_share_pct,
       b.approved_pct, b.bd_pct, b.td_pct
FROM b CROSS JOIN tot
ORDER BY volume_rank, b.bank_name;

-- name: decline_breakdown
-- Business decline (BD: insufficient funds, wrong PIN... the customer side) versus technical
-- decline (TD: bank or network failure). Only TD is something the bank can fix.
WITH latest AS (
    SELECT MAX(month_start) AS month_start FROM upi_remitter_banks
),
b AS (
    SELECT r.* FROM upi_remitter_banks r JOIN latest l ON r.month_start = l.month_start
),
nat AS (
    SELECT SUM(total_volume_mn * td_pct)       / SUM(total_volume_mn) AS nat_td,
           SUM(total_volume_mn * bd_pct)       / SUM(total_volume_mn) AS nat_bd,
           SUM(total_volume_mn * approved_pct) / SUM(total_volume_mn) AS nat_approved
    FROM b
)
SELECT b.month_start,
       b.bank_name,
       b.total_volume_mn,
       b.approved_pct, b.bd_pct, b.td_pct,
       ROUND(CAST(b.total_volume_mn * b.td_pct / 100.0 AS numeric), 2) AS technical_declines_mn,
       ROUND(CAST(b.total_volume_mn * b.bd_pct / 100.0 AS numeric), 2) AS business_declines_mn,
       ROUND(CAST(100.0 * b.td_pct / NULLIF(b.td_pct + b.bd_pct, 0) AS numeric), 1) AS td_share_of_declines_pct,
       ROUND(CAST(nat.nat_td AS numeric), 2) AS national_td_pct,
       ROUND(CAST(b.td_pct - nat.nat_td AS numeric), 2) AS td_vs_national_pp,
       DENSE_RANK() OVER (ORDER BY b.td_pct DESC) AS td_rank_worst_first
FROM b CROSS JOIN nat
ORDER BY b.td_pct DESC, b.total_volume_mn DESC;

-- name: udir_reliability
-- Dispute / reversal handling: debit-reversal success and UDIR (auto-update, refund) success rates.
-- Banks are flagged REVIEW when any of the three is more than review_gap_pp below the
-- volume-weighted national figure. Banks with no data for a metric are never ranked on it.
WITH latest AS (
    SELECT MAX(month_start) AS month_start FROM upi_remitter_banks
),
b AS (
    SELECT r.* FROM upi_remitter_banks r JOIN latest l ON r.month_start = l.month_start
),
params AS (
    SELECT 5.0 AS review_gap_pp
),
nat AS (
    SELECT SUM(total_volume_mn * debit_reversal_success_pct) / NULLIF(SUM(CASE WHEN debit_reversal_success_pct IS NOT NULL THEN total_volume_mn END), 0) AS nat_drs,
           SUM(total_volume_mn * udir_auto_update_sr_pct)    / NULLIF(SUM(CASE WHEN udir_auto_update_sr_pct IS NOT NULL THEN total_volume_mn END), 0) AS nat_auto,
           SUM(total_volume_mn * udir_refund_sr_pct)         / NULLIF(SUM(CASE WHEN udir_refund_sr_pct IS NOT NULL THEN total_volume_mn END), 0) AS nat_refund
    FROM b
),
scored AS (
    SELECT b.*,
           CASE WHEN b.udir_refund_sr_pct IS NOT NULL
                THEN DENSE_RANK() OVER (PARTITION BY (b.udir_refund_sr_pct IS NULL) ORDER BY b.udir_refund_sr_pct ASC)
           END AS refund_sr_rank_worst_first,
           (b.debit_reversal_success_pct < nat.nat_drs     - params.review_gap_pp
         OR b.udir_auto_update_sr_pct     < nat.nat_auto    - params.review_gap_pp
         OR b.udir_refund_sr_pct          < nat.nat_refund  - params.review_gap_pp) AS below_national
    FROM b CROSS JOIN nat CROSS JOIN params
)
SELECT month_start,
       bank_name,
       total_volume_mn,
       debit_reversal_count_mn,
       ROUND(CAST(100.0 * debit_reversal_count_mn / NULLIF(total_volume_mn, 0) AS numeric), 3) AS reversal_rate_pct,
       debit_reversal_success_pct,
       udir_auto_update_sr_pct,
       udir_refund_sr_pct,
       refund_sr_rank_worst_first,
       CASE WHEN COALESCE(below_national, FALSE) THEN 'REVIEW' ELSE 'OK' END AS reliability_flag
FROM scored
ORDER BY refund_sr_rank_worst_first, bank_name;

-- name: high_decline_flags
-- Cross-sectional outliers on technical-decline rate using Tukey's rule
-- (TD% > Q3 + iqr_k * IQR). Tiny banks have noisy rates, so an outlier is only HIGH when the
-- bank also carries at least min_share_pct of volume; otherwise LOW_VOLUME_OUTLIER.
WITH latest AS (
    SELECT MAX(month_start) AS month_start FROM upi_remitter_banks
),
b AS (
    SELECT r.* FROM upi_remitter_banks r JOIN latest l ON r.month_start = l.month_start
),
params AS (
    SELECT 1.5 AS iqr_k, 0.5 AS min_share_pct
),
stats AS (
    SELECT PERCENTILE_CONT(0.25) WITHIN GROUP (ORDER BY td_pct) AS q1,
           PERCENTILE_CONT(0.75) WITHIN GROUP (ORDER BY td_pct) AS q3,
           SUM(total_volume_mn * td_pct) / SUM(total_volume_mn) AS nat_td,
           SUM(total_volume_mn) AS tot_vol
    FROM b
),
scored AS (
    SELECT b.month_start, b.bank_name, b.total_volume_mn, b.td_pct, b.bd_pct,
           100.0 * b.total_volume_mn / stats.tot_vol AS share_pct,
           stats.q3 + params.iqr_k * (stats.q3 - stats.q1) AS threshold,
           stats.nat_td, params.min_share_pct
    FROM b CROSS JOIN stats CROSS JOIN params
)
SELECT month_start,
       bank_name,
       total_volume_mn,
       td_pct,
       bd_pct,
       ROUND(CAST(share_pct AS numeric), 3) AS volume_share_pct,
       ROUND(CAST(threshold AS numeric), 2) AS td_outlier_threshold_pct,
       ROUND(CAST(nat_td AS numeric), 2) AS national_td_pct,
       (td_pct > threshold) AS is_td_outlier,
       (share_pct >= min_share_pct) AS is_material,
       CASE WHEN td_pct > threshold AND share_pct >= min_share_pct THEN 'HIGH'
            WHEN td_pct > threshold THEN 'LOW_VOLUME_OUTLIER'
            WHEN td_pct > nat_td THEN 'ABOVE_NATIONAL'
            ELSE 'OK' END AS decline_flag
FROM scored
ORDER BY td_pct DESC, total_volume_mn DESC;

-- name: bank_td_trend
-- Month-over-month change in TD% per bank. Only computed when the previous row really is the
-- previous calendar month; across a gap the change is NULL, never a wrong comparison.
WITH t AS (
    SELECT month_start, bank_name, td_pct,
           LAG(td_pct)      OVER w AS prev_td,
           LAG(month_start) OVER w AS prev_month
    FROM upi_remitter_banks
    WINDOW w AS (PARTITION BY bank_name ORDER BY month_start)
)
SELECT month_start,
       bank_name,
       td_pct,
       CASE WHEN CAST(prev_month + INTERVAL '1 month' AS DATE) = month_start
            THEN ROUND(CAST(td_pct - prev_td AS numeric), 2) END AS td_change_pp
FROM t
ORDER BY month_start, bank_name;

-- name: national_reconciliation
-- Cross-check: successful remitter volume (approved% x volume) against the national monthly
-- total from upi_monthly. The two NPCI tables are published separately, so a ratio near 1.0
-- is a sanity check, not an identity; report it, do not assume it.
SELECT b.month_start,
       ROUND(CAST(SUM(b.total_volume_mn * b.approved_pct / 100.0) AS numeric), 2) AS bank_approved_volume_mn,
       ROUND(CAST(MAX(u.volume_mn) AS numeric), 2) AS national_volume_mn,
       ROUND(CAST(SUM(b.total_volume_mn * b.approved_pct / 100.0) / NULLIF(MAX(u.volume_mn), 0) AS numeric), 4) AS ratio
FROM upi_remitter_banks b
LEFT JOIN upi_monthly u ON u.month_start = b.month_start
GROUP BY b.month_start
ORDER BY b.month_start;
