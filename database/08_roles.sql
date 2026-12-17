-- =====================================================================
-- EthioMarket Insight  |  08_roles.sql
-- Least-privilege database roles.  Runs LAST because it grants rights on
-- the tables, views, functions and triggers created by 01-07.
--
-- No passwords appear in this file.  scripts/setup_database.py sets them
-- from environment variables (EMI_ANALYST_PASSWORD, ...).
--
--   emi_analyst : read prices, reports and case status.  Cannot write.
--   emi_reviewer: everything analysts can read + file and resolve review
--                 cases.  Cannot touch source data or audit rows.
--   emi_importer: load source data only.  No access to reviews.
--
-- Roles are cluster-wide objects; the GRANTs below are per database.
-- =====================================================================

DO $$
DECLARE r text;
BEGIN
    FOREACH r IN ARRAY ARRAY['emi_analyst', 'emi_reviewer', 'emi_importer'] LOOP
        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
            EXECUTE format('CREATE ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT', r);
        END IF;
    END LOOP;
END $$;

-- Database-level privileges (who may CONNECT).  These are NOT copied by CREATE DATABASE ... TEMPLATE
-- and NOT restored by a plain pg_restore into an existing database, so they are kept in a function that
-- travels with the dump: after a restore run  SELECT grant_database_access();  (backup_restore.sh does).
CREATE FUNCTION grant_database_access() RETURNS void
LANGUAGE plpgsql AS $$
BEGIN
    EXECUTE format('REVOKE ALL ON DATABASE %I FROM PUBLIC', current_database());
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO emi_analyst, emi_reviewer, emi_importer', current_database());
    EXECUTE format('GRANT TEMPORARY ON DATABASE %I TO emi_importer', current_database());  -- staging table
END $$;

SELECT grant_database_access();

REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO emi_analyst, emi_reviewer, emi_importer;

-- Start from nothing: functions are executable by PUBLIC by default.
REVOKE ALL ON ALL TABLES    IN SCHEMA public FROM PUBLIC;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA public FROM PUBLIC;

-- ---------------------------------------------------------------------
-- Analyst: read-only
-- ---------------------------------------------------------------------
GRANT SELECT ON market, commodity, price_observation, import_batch, import_rejection,
                review_case, review_audit,
                v_observation_detail, v_review_queue, v_review_history, v_audit_history,
                mv_series_monthly_summary
      TO emi_analyst;

-- ---------------------------------------------------------------------
-- Reviewer: same reads + file and resolve cases.
--   INSERT is limited to the four columns a reviewer fills in; status,
--   created_at and ids come from DEFAULTs.
--   UPDATE is limited to the resolution columns; resolved_at is set by the
--   trigger, and the guard trigger refuses any other change.
--   No rights at all on price_observation writes, import tables, or on
--   review_audit writes (audit rows come from the trigger only).
-- ---------------------------------------------------------------------
GRANT SELECT ON market, commodity, price_observation, import_batch, import_rejection,
                review_case, review_audit,
                v_observation_detail, v_review_queue, v_review_history, v_audit_history,
                mv_series_monthly_summary
      TO emi_reviewer;
GRANT INSERT (observation_id, reason, priority, opened_by) ON review_case TO emi_reviewer;
GRANT UPDATE (status, decision, decision_reason, resolved_by) ON review_case TO emi_reviewer;

-- ---------------------------------------------------------------------
-- Importer: load source data and its metadata; nothing else.
--   SELECT is needed to classify rows that already exist.
--   No UPDATE / DELETE on source observations, no access to review tables.
-- ---------------------------------------------------------------------
GRANT SELECT, INSERT ON market, commodity, price_observation, import_rejection TO emi_importer;
GRANT SELECT, INSERT, UPDATE ON import_batch TO emi_importer;

-- ---------------------------------------------------------------------
-- Function rights
-- ---------------------------------------------------------------------
DO $$
DECLARE f record;
BEGIN
    FOR f IN SELECT p.oid::regprocedure AS sig
             FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
             WHERE n.nspname = 'public'
               AND (p.proname LIKE 'rpt\_%' OR p.proname = 'fn_monthly_series_price')
    LOOP
        EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO emi_analyst, emi_reviewer', f.sig);
    END LOOP;
END $$;

GRANT EXECUTE ON FUNCTION refresh_series_summary() TO emi_importer;
