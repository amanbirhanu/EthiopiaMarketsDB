-- =====================================================================
-- EthioMarket Insight  |  03_indexes.sql
-- Secondary indexes.  (Primary keys, uq_obs_natural_key and
-- uq_one_open_case_per_observation already have indexes of their own.)
-- =====================================================================

-- Series scans.  The reports always start from "one commodity / unit /
-- price type / currency / flag over a range of dates" and often over ALL
-- markets (changes to review, coverage).  uq_obs_natural_key cannot serve
-- that access path because it starts with origin and market_id.
-- scripts/performance_demo.py drops this index, measures the query,
-- re-creates it and measures again (docs/performance.md).
CREATE INDEX idx_obs_series_date
    ON price_observation (commodity_id, unit, pricetype, currency, priceflag, obs_date);

-- Review queue: open cases, high priority first, then oldest first.
-- The expression is the same one used by v_review_queue.
CREATE INDEX idx_case_open_queue
    ON review_case ((CASE WHEN priority = 'High' THEN 0 ELSE 1 END), created_at, case_id)
    WHERE status = 'Open';

-- Join from a case to its observation and from observation to market.
CREATE INDEX idx_case_observation ON review_case (observation_id);
CREATE INDEX idx_market_admin     ON market (admin1, admin2);
