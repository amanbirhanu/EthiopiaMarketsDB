"""Review workflow tests: cases, duplicate prevention, queue order, decisions, source data untouched."""

import psycopg
import pytest
from psycopg import errors

import helpers
from src import config, review


@pytest.fixture(scope="module")
def pool(db_full):
    """Distinct WFP observation ids (Harar and Shashemene maize) handed out one per test case."""
    with psycopg.connect(**{**config.admin_credentials(), "dbname": db_full}) as conn:
        ids = [r[0] for r in conn.execute("""SELECT observation_id FROM price_observation
                                             WHERE commodity_id = 67 AND market_id IN (3075, 488) AND origin = 'WFP'
                                             ORDER BY observation_id""")]
    return iter(ids)


@pytest.fixture
def reviewer(db_full, conns):
    return conns("reviewer", db_full)


@pytest.fixture
def analyst(db_full, conns):
    return conns("analyst", db_full)


@pytest.fixture
def admin(db_full, conns):
    return conns("admin", db_full)


def test_open_case(reviewer, admin, pool, evidence):
    """T-REV-01 A reviewer opens a case on a source observation
    Expected: the case stores observation, reason, priority, status Open, creator and a creation timestamp; decision fields are empty.
    """
    obs = next(pool)
    result = review.open_case(reviewer, obs, "Harar price looks high", "High", "Saron")
    row = admin.execute("""SELECT observation_id, reason, priority, status, opened_by, created_at, decision,
                                  decision_reason, resolved_by, resolved_at FROM review_case WHERE case_id = %s""",
                        (result.case_id,)).fetchone()
    evidence(f"case #{result.case_id}: {row}")
    assert result.created is True
    assert row[:5] == (obs, "Harar price looks high", "High", "Open", "Saron")
    assert row[5] is not None and row[6:] == (None, None, None, None)


def test_duplicate_open_case_returns_existing(reviewer, admin, pool, evidence):
    """T-REV-02 Only one open case per observation; a second filing returns the existing case
    Expected: the second call returns the first case id with created=False and changes nothing; a raw INSERT is rejected by uq_one_open_case_per_observation.
    """
    obs = next(pool)
    first = review.open_case(reviewer, obs, "first reason", "Normal", "Ahlam")
    second = review.open_case(reviewer, obs, "second reason", "High", "Beki")
    count = admin.execute("SELECT count(*) FROM review_case WHERE observation_id = %s AND status = 'Open'", (obs,)).fetchone()[0]
    with pytest.raises(errors.UniqueViolation) as info:
        reviewer.execute("INSERT INTO review_case (observation_id, reason, opened_by) VALUES (%s, 'raw', 'x')", (obs,))
    reviewer.rollback()
    evidence(f"first=#{first.case_id} created={first.created}; second=#{second.case_id} created={second.created}, "
             f"reason kept='{second.reason}', priority kept={second.priority}; open cases={count}\nraw INSERT: "
             f"{str(info.value).splitlines()[0]}")
    assert (second.case_id, second.created, second.reason, second.priority) == (first.case_id, False, "first reason", "Normal")
    assert count == 1 and "uq_one_open_case_per_observation" in str(info.value)


def test_new_case_allowed_after_resolution(reviewer, admin, pool, evidence):
    """T-REV-03 After a case is resolved the observation can get a new case; both stay in the history
    Expected: two cases exist for the observation (one Resolved, one Open).
    """
    obs = next(pool)
    one = review.open_case(reviewer, obs, "round one", "Normal", "Amanuel G")
    review.resolve_case(reviewer, one.case_id, "Follow up", "needs a visit", "Amanuel G")
    two = review.open_case(reviewer, obs, "round two", "Normal", "Amanuel G")
    rows = admin.execute("SELECT case_id, status FROM review_case WHERE observation_id = %s ORDER BY case_id", (obs,)).fetchall()
    evidence(str(rows))
    assert two.created and two.case_id != one.case_id
    assert rows == [(one.case_id, "Resolved"), (two.case_id, "Open")]


def test_queue_order(reviewer, pool, evidence):
    """T-REV-04 The queue lists High priority first, then Normal, oldest first inside each priority
    Expected: cases opened in the order N1, H1, N2, H2 are listed H1, H2, N1, N2; the whole queue equals an independent sort.
    """
    opened = {}
    for label, priority in (("N1", "Normal"), ("H1", "High"), ("N2", "Normal"), ("H2", "High")):
        opened[label] = review.open_case(reviewer, next(pool), f"queue test {label}", priority, "Suud").case_id
    cols, rows = review.review_queue(reviewer)
    reviewer.rollback()
    ours = [r for r in rows if r[0] in opened.values()]
    order = [next(k for k, v in opened.items() if v == r[0]) for r in ours]
    independent = sorted(rows, key=lambda r: (0 if r[1] == "High" else 1, r[2], r[0]))
    evidence(f"queue order of the 4 new cases: {order}\nfull queue ({len(rows)} open): "
             + ", ".join(f"#{r[0]}:{r[1]}" for r in rows))
    assert order == ["H1", "H2", "N1", "N2"]
    assert rows == independent
    created = [r[2] for r in ours]
    assert len(set(created)) == 4                         # distinct timestamps, so "oldest first" was really tested


@pytest.mark.parametrize("decision", list(review.DECISIONS))
def test_valid_decisions(reviewer, admin, pool, evidence, decision):
    """T-REV-05 Each allowed decision resolves a case
    Expected: status Resolved with the decision, reason, reviewer and a resolution time recorded.
    """
    case = review.open_case(reviewer, next(pool), "decision test", "Normal", "Opener")
    out = review.resolve_case(reviewer, case.case_id, decision, f"reason for {decision}", "Reviewer R")
    row = admin.execute("SELECT status, decision, decision_reason, resolved_by, resolved_at FROM review_case WHERE case_id = %s",
                        (case.case_id,)).fetchone()
    evidence(f"{decision}: {row}")
    assert row[:4] == ("Resolved", decision, f"reason for {decision}", "Reviewer R") and row[4] == out["resolved_at"]


def test_invalid_decisions_rejected(reviewer, admin, pool, evidence):
    """T-REV-06 Invalid decisions are rejected by the application and by the database
    Expected: 'Maybe' raises ValueError in the application; a raw UPDATE with 'Maybe' is rejected by ck_case_decision; the case stays Open.
    """
    case = review.open_case(reviewer, next(pool), "invalid decision test", "Normal", "Opener")
    with pytest.raises(ValueError) as app_error:
        review.resolve_case(reviewer, case.case_id, "Maybe", "because", "Reviewer R")
    with pytest.raises(errors.CheckViolation) as db_error:
        reviewer.execute("""UPDATE review_case SET status='Resolved', decision='Maybe', decision_reason='x', resolved_by='y'
                            WHERE case_id = %s""", (case.case_id,))
    reviewer.rollback()
    status = admin.execute("SELECT status, decision FROM review_case WHERE case_id = %s", (case.case_id,)).fetchone()
    evidence(f"application: {app_error.value}\ndatabase: {str(db_error.value).splitlines()[0]}\ncase after both: {status}")
    assert status == ("Open", None) and "ck_case_decision" in str(db_error.value)


def test_blank_reason_rejected(reviewer, admin, pool, evidence):
    """T-REV-07 A decision without a reason, a case without a reason and a blank reviewer name are rejected
    Expected: ValueError in the application for all three; the database also rejects a blank decision reason (ck_case_state).
    """
    obs = next(pool)
    with pytest.raises(ValueError):
        review.open_case(reviewer, obs, "   ", "Normal", "Opener")
    case = review.open_case(reviewer, obs, "reason present", "Normal", "Opener")
    with pytest.raises(ValueError):
        review.resolve_case(reviewer, case.case_id, "Keep", "  ", "Reviewer R")
    with pytest.raises(ValueError):
        review.resolve_case(reviewer, case.case_id, "Keep", "ok", "")
    with pytest.raises(errors.CheckViolation) as info:
        reviewer.execute("UPDATE review_case SET status='Resolved', decision='Keep', decision_reason='  ', resolved_by='y' WHERE case_id=%s",
                         (case.case_id,))
    reviewer.rollback()
    evidence(f"database: {str(info.value).splitlines()[0]}")
    assert "ck_case_state" in str(info.value)
    assert admin.execute("SELECT status FROM review_case WHERE case_id = %s", (case.case_id,)).fetchone()[0] == "Open"


def test_source_prices_unchanged_by_review_actions(reviewer, admin, pool, evidence):
    """T-REV-08 Review actions never change the source prices
    Expected: an MD5 fingerprint of all 66125 source observations is identical before and after opening and resolving cases.
    """
    sql = """SELECT md5(string_agg(t::text, '|' ORDER BY observation_id)), count(*)
             FROM (SELECT * FROM price_observation WHERE origin = 'WFP') t"""
    before = admin.execute(sql).fetchone()
    for i in range(3):
        c = review.open_case(reviewer, next(pool), f"fingerprint test {i}", "Normal", "Opener")
        review.resolve_case(reviewer, c.case_id, "Keep", "fine", "Reviewer R")
    after = admin.execute(sql).fetchone()
    evidence(f"before: {before}\nafter:  {after}")
    assert before == after and after[1] == 66125


def test_resolved_case_is_final(reviewer, admin, pool, evidence):
    """T-REV-09 A resolved case cannot be resolved again or changed
    Expected: second resolve raises AlreadyResolved; a raw UPDATE is rejected by the guard trigger; decision and audit count are unchanged.
    """
    case = review.open_case(reviewer, next(pool), "final test", "Normal", "Opener")
    review.resolve_case(reviewer, case.case_id, "Keep", "first decision", "Reviewer A")
    with pytest.raises(review.AlreadyResolved) as app_error:
        review.resolve_case(reviewer, case.case_id, "Follow up", "second decision", "Reviewer B")
    with pytest.raises(errors.ObjectNotInPrerequisiteState) as db_error:
        reviewer.execute("UPDATE review_case SET decision='Follow up', decision_reason='tamper', resolved_by='B' WHERE case_id=%s",
                         (case.case_id,))
    reviewer.rollback()
    row = admin.execute("SELECT decision, decision_reason, resolved_by FROM review_case WHERE case_id = %s", (case.case_id,)).fetchone()
    audits = admin.execute("SELECT count(*) FROM review_audit WHERE case_id = %s", (case.case_id,)).fetchone()[0]
    evidence(f"application: {app_error.value}\ndatabase: {str(db_error.value).splitlines()[0]}\nstored: {row}; audit rows: {audits}")
    assert row == ("Keep", "first decision", "Reviewer A") and audits == 1


def test_open_case_fields_cannot_be_edited(reviewer, admin, pool, evidence):
    """T-REV-10 Reason, priority and observation of a case cannot be edited, only resolved
    Expected: reviewer UPDATE of reason/priority is denied by column privileges; even an administrator is stopped by the guard trigger.
    """
    case = review.open_case(reviewer, next(pool), "original reason", "Normal", "Opener")
    with pytest.raises(errors.InsufficientPrivilege) as denied:
        reviewer.execute("UPDATE review_case SET reason = 'rewritten' WHERE case_id = %s", (case.case_id,))
    reviewer.rollback()
    with pytest.raises(errors.IntegrityConstraintViolation) as guarded:
        admin.execute("UPDATE review_case SET priority = 'High' WHERE case_id = %s", (case.case_id,))
    evidence(f"reviewer: {str(denied.value).splitlines()[0]}\nadministrator: {str(guarded.value).splitlines()[0]}")
    assert admin.execute("SELECT reason, priority FROM review_case WHERE case_id=%s", (case.case_id,)).fetchone() == ("original reason", "Normal")


def test_cases_are_never_deleted(reviewer, admin, pool, evidence):
    """T-REV-11 Review cases cannot be deleted by anybody
    Expected: DELETE and TRUNCATE on review_case fail even for the administrator.
    """
    case = review.open_case(reviewer, next(pool), "delete test", "Normal", "Opener")
    messages = []
    for statement in ("DELETE FROM review_case WHERE case_id = %s", "TRUNCATE review_case CASCADE"):
        with pytest.raises(errors.InsufficientPrivilege) as info:
            admin.execute(statement, (case.case_id,) if "%s" in statement else ())
        messages.append(str(info.value).splitlines()[0])
    evidence("\n".join(messages))
    assert admin.execute("SELECT count(*) FROM review_case WHERE case_id=%s", (case.case_id,)).fetchone()[0] == 1


def test_analyst_sees_status_and_decision(reviewer, analyst, pool, evidence):
    """T-REV-12 Later, an analyst sees each case's status and decision
    Expected: the analyst view shows the Resolved case with its decision and reason and an Open case with no decision.
    """
    done = review.open_case(reviewer, next(pool), "visible to analyst", "Normal", "Opener")
    review.resolve_case(reviewer, done.case_id, "Insufficient evidence", "no second source", "Reviewer R")
    waiting = review.open_case(reviewer, next(pool), "still open", "High", "Opener")
    _, rows = review.case_history(analyst)
    analyst.rollback()
    by_id = {r[0]: r for r in rows}
    evidence(f"#{done.case_id}: {by_id[done.case_id][1]} / {by_id[done.case_id][7]} / {by_id[done.case_id][8]}\n"
             f"#{waiting.case_id}: {by_id[waiting.case_id][1]} / {by_id[waiting.case_id][7]}")
    assert (by_id[done.case_id][1], by_id[done.case_id][7]) == ("Resolved", "Insufficient evidence")
    assert (by_id[waiting.case_id][1], by_id[waiting.case_id][7]) == ("Open", None)


def test_unknown_observation_and_bad_priority(reviewer, evidence):
    """T-REV-13 A case needs an existing observation and a valid priority
    Expected: ObservationNotFound for observation 999999999; ValueError for priority 'Urgent'.
    """
    with pytest.raises(review.ObservationNotFound) as a:
        review.open_case(reviewer, 999999999, "x", "Normal", "Opener")
    with pytest.raises(ValueError) as b:
        review.open_case(reviewer, 1, "x", "Urgent", "Opener")
    evidence(f"{a.value}\n{b.value}")


def test_case_for_a_missing_price_cites_related_observation(db_full, conns, reviewer, admin, evidence):
    """T-REV-14 A case about a missing price names the missing market and month and cites a related observation
    Expected: with Harar's February price missing (TEST data), a case on Shashemene's February observation is accepted and its reason keeps the market, month and related observation.
    """
    helpers.clear_test_rows(admin)
    h = helpers.add_test_prices(admin, helpers.HARAR, {(2025, 1): 4000})
    s = helpers.add_test_prices(admin, helpers.SHASHEMENE, {(2025, 1): 4500, (2025, 2): 4500})
    reason = (f"Harar (market 3075) has no qualifying price for 2025-02; related source observation "
              f"{s[(2025, 2)]}: Shashemene 2025-02 = 4500 ETB / 100 KG")
    case = review.open_case(reviewer, s[(2025, 2)], reason, "Normal", "Saron")
    stored = admin.execute("SELECT reason, observation_id FROM review_case WHERE case_id = %s", (case.case_id,)).fetchone()
    evidence(f"case #{case.case_id} on observation {stored[1]}: {stored[0]}")
    assert "Harar" in stored[0] and "2025-02" in stored[0] and str(s[(2025, 2)]) in stored[0]
