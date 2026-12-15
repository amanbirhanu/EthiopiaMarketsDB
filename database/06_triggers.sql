-- =====================================================================
-- EthioMarket Insight  |  06_triggers.sql
--
-- 1. Audit trigger   : resolving a review case ALWAYS writes an audit row,
--                      whoever does it (CLI, psql, another program).
-- 2. Case guard      : a resolved case is final; only Open -> Resolved is
--                      possible; the resolution time is set by the server.
-- 3. Append-only     : audit rows and review cases cannot be changed or
--                      deleted; WFP source observations cannot be changed.
--
-- The audit row is written by an AFTER UPDATE trigger, i.e. inside the same
-- transaction as the resolution.  If the audit INSERT fails, the UPDATE is
-- rolled back with it; if the UPDATE is rolled back, no audit row remains.
-- =====================================================================

-- ---------------------------------------------------------------------
-- 2. Case guard (BEFORE UPDATE on review_case)
-- ---------------------------------------------------------------------
CREATE FUNCTION trg_review_case_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    -- A resolved case is final.
    IF OLD.status = 'Resolved' THEN
        RAISE EXCEPTION 'review case % is already resolved (by %, decision %) and cannot be changed',
            OLD.case_id, OLD.resolved_by, OLD.decision
            USING ERRCODE = 'object_not_in_prerequisite_state';
    END IF;

    -- Only the resolution fields may change on an open case.
    IF NEW.case_id        IS DISTINCT FROM OLD.case_id
    OR NEW.observation_id IS DISTINCT FROM OLD.observation_id
    OR NEW.reason         IS DISTINCT FROM OLD.reason
    OR NEW.priority       IS DISTINCT FROM OLD.priority
    OR NEW.opened_by      IS DISTINCT FROM OLD.opened_by
    OR NEW.created_at     IS DISTINCT FROM OLD.created_at THEN
        RAISE EXCEPTION 'review case %: only the resolution fields may be changed', OLD.case_id
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;

    -- The resolution time comes from the server clock, never from the caller.
    IF NEW.status = 'Resolved' THEN
        NEW.resolved_at := clock_timestamp();
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER trg_a_review_case_guard
    BEFORE UPDATE ON review_case
    FOR EACH ROW EXECUTE FUNCTION trg_review_case_guard();

-- ---------------------------------------------------------------------
-- 1. Audit trigger (AFTER UPDATE on review_case, only on Open -> Resolved)
-- SECURITY DEFINER: reviewers have no INSERT right on review_audit, so
-- nobody can forge audit rows by hand; only this trigger can write them.
-- session_user is the real login (e.g. emi_reviewer), not the definer.
-- ---------------------------------------------------------------------
CREATE FUNCTION trg_review_case_audit() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
    INSERT INTO review_audit (case_id, action, decision, decision_reason, reviewer, db_user, action_at)
    VALUES (NEW.case_id, 'RESOLVED', NEW.decision, NEW.decision_reason,
            NEW.resolved_by, session_user, NEW.resolved_at);
    RETURN NULL;
END $$;

CREATE TRIGGER trg_b_review_case_audit
    AFTER UPDATE ON review_case
    FOR EACH ROW
    WHEN (OLD.status = 'Open' AND NEW.status = 'Resolved')
    EXECUTE FUNCTION trg_review_case_audit();

-- ---------------------------------------------------------------------
-- 3. Append-only protection
-- ---------------------------------------------------------------------
CREATE FUNCTION trg_block_change() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION '% on % is not allowed: this table is append-only', TG_OP, TG_TABLE_NAME
        USING ERRCODE = 'insufficient_privilege';
END $$;

-- Audit rows: no UPDATE, DELETE or TRUNCATE for anybody (owner included).
CREATE TRIGGER trg_review_audit_append_only
    BEFORE UPDATE OR DELETE ON review_audit
    FOR EACH ROW EXECUTE FUNCTION trg_block_change();
CREATE TRIGGER trg_review_audit_no_truncate
    BEFORE TRUNCATE ON review_audit
    FOR EACH STATEMENT EXECUTE FUNCTION trg_block_change();

-- Review cases are kept forever.
CREATE TRIGGER trg_review_case_no_delete
    BEFORE DELETE ON review_case
    FOR EACH ROW EXECUTE FUNCTION trg_block_change();
CREATE TRIGGER trg_review_case_no_truncate
    BEFORE TRUNCATE ON review_case
    FOR EACH STATEMENT EXECUTE FUNCTION trg_block_change();

-- WFP source observations are never changed or deleted after loading.
-- (TEST rows may be cleaned up; they are not source data.)
CREATE FUNCTION trg_protect_source_observation() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.origin = 'WFP' THEN
        RAISE EXCEPTION '% of WFP source observation % is not allowed: source data is never modified',
            TG_OP, OLD.observation_id
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF TG_OP = 'DELETE' THEN
        RETURN OLD;
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER trg_observation_protect_source
    BEFORE UPDATE OR DELETE ON price_observation
    FOR EACH ROW EXECUTE FUNCTION trg_protect_source_observation();
