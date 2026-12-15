-- =====================================================================
-- EthioMarket Insight  |  05_materialized_views.sql
--
-- mv_series_monthly_summary
--   WHAT IT STORES : for every series (commodity + unit + price type +
--     currency) and price flag, and every calendar month: how many
--     observations exist, at how many markets, and the min / max / average
--     price.  One row = one (origin, series, flag, month).
--   WHY IT HELPS   : "which series and months exist?" and national monthly
--     figures are asked again and again (series picker in the CLI, report
--     sanity checks).  Computing them needs a scan and a GROUP BY over all
--     66,125 observations; the materialized view stores the result once.
--   WHEN REFRESHED : after every successful import (the importer calls
--     refresh_series_summary() inside the import transaction) and by hand
--     with  SELECT refresh_series_summary();
--   The reports themselves do NOT read it: they work on the observations so
--   that every number stays traceable to a source row.
-- =====================================================================

CREATE MATERIALIZED VIEW mv_series_monthly_summary AS
SELECT  o.origin,
        o.commodity_id,
        c.commodity_name,
        o.unit,
        o.pricetype,
        o.currency,
        o.priceflag,
        date_trunc('month', o.obs_date::timestamp)::date AS obs_month,
        count(*)                       AS n_observations,
        count(DISTINCT o.market_id)    AS n_markets,
        min(o.price)                   AS min_price,
        max(o.price)                   AS max_price,
        round(avg(o.price), 2)         AS avg_price
FROM    price_observation o
JOIN    commodity c ON c.commodity_id = o.commodity_id
GROUP BY o.origin, o.commodity_id, c.commodity_name, o.unit, o.pricetype,
         o.currency, o.priceflag, date_trunc('month', o.obs_date::timestamp)
WITH DATA;

-- Lookup path for "one series, all months" and a requirement for
-- REFRESH ... CONCURRENTLY should the group ever want it.
CREATE UNIQUE INDEX uq_mv_series_month
    ON mv_series_monthly_summary (origin, commodity_id, unit, pricetype, currency, priceflag, obs_month);

-- Only the importer role may call this (see 08_roles.sql).  SECURITY DEFINER
-- lets it refresh a view it does not own, and nothing else.
CREATE FUNCTION refresh_series_summary() RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = public, pg_temp
AS $$ REFRESH MATERIALIZED VIEW mv_series_monthly_summary $$;
