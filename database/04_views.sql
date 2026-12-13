-- =====================================================================
-- EthioMarket Insight  |  04_views.sql
-- Views: plain, read-only windows on the base tables.
-- =====================================================================

-- One row per price observation, with market and commodity names and the
-- provenance (CSV file and row).  Used to trace report results back to
-- the original source observations.
CREATE VIEW v_observation_detail AS
SELECT  o.observation_id,
        o.origin,
        o.obs_date,
        date_trunc('month', o.obs_date::timestamp)::date AS obs_month,
        o.market_id,
        m.market_name,
        m.admin1,
        m.admin2,
        o.commodity_id,
        c.commodity_name,
        c.category,
        o.unit,
        o.pricetype,
        o.currency,
        o.priceflag,
        o.price,
        o.usdprice,
        o.batch_id,
        b.source_file,
        o.source_row
FROM    price_observation o
JOIN    market    m ON m.market_id    = o.market_id
JOIN    commodity c ON c.commodity_id = o.commodity_id
LEFT JOIN import_batch b ON b.batch_id = o.batch_id;

COMMENT ON VIEW v_observation_detail IS
  'Observation + market + commodity names + source file/row. Used for traceability.';

-- Open review cases in queue order: High first, then Normal; oldest first
-- inside each priority (ties broken by case_id so the order is stable).
CREATE VIEW v_review_queue AS
SELECT  rc.case_id,
        rc.priority,
        CASE WHEN rc.priority = 'High' THEN 0 ELSE 1 END AS priority_rank,
        rc.created_at,
        rc.reason,
        rc.opened_by,
        d.observation_id,
        d.obs_month,
        d.market_id,
        d.market_name,
        d.commodity_name,
        d.unit,
        d.priceflag,
        d.price,
        d.origin
FROM    review_case rc
JOIN    v_observation_detail d ON d.observation_id = rc.observation_id
WHERE   rc.status = 'Open'
ORDER BY priority_rank, rc.created_at, rc.case_id;

COMMENT ON VIEW v_review_queue IS
  'Open review cases: High priority first, then oldest first.';

-- Every case (open or resolved) with its decision, so that an analyst who
-- opens the application later sees the status and decision of each case.
CREATE VIEW v_review_history AS
SELECT  rc.case_id,
        rc.status,
        rc.priority,
        rc.created_at,
        rc.opened_by,
        rc.reason,
        rc.decision,
        rc.decision_reason,
        rc.resolved_by,
        rc.resolved_at,
        d.observation_id,
        d.obs_month,
        d.market_name,
        d.commodity_name,
        d.unit,
        d.priceflag,
        d.price
FROM    review_case rc
JOIN    v_observation_detail d ON d.observation_id = rc.observation_id;

COMMENT ON VIEW v_review_history IS
  'All review cases with status and decision (open and resolved).';

-- Audit history, one row per audited action, with the observation it concerns.
CREATE VIEW v_audit_history AS
SELECT  a.audit_id,
        a.case_id,
        a.action,
        a.decision,
        a.decision_reason,
        a.reviewer,
        a.db_user,
        a.action_at,
        rc.observation_id,
        d.market_name,
        d.obs_month
FROM    review_audit a
JOIN    review_case  rc ON rc.case_id = a.case_id
JOIN    v_observation_detail d ON d.observation_id = rc.observation_id;

COMMENT ON VIEW v_audit_history IS
  'Audit records joined with the case and the observation they concern.';
