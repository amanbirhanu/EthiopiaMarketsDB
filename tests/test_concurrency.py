"""Transaction tests: audit trigger, atomic resolution, rollback and REAL concurrent resolution.

The concurrency tests use separate database connections (separate PostgreSQL backends) driven
by Python threads.  They check pg_stat_activity to PROVE that the second attempt really waited.
"""

import threading
import time

import psycopg
import pytest
from psycopg import errors

from src import review


@pytest.fixture(scope="module")
def pool(db_full):
    from src import config
    with psycopg.connect(**{**config.admin_credentials(), "dbname": db_full}) as conn:
        ids = [r[0] for r in conn.execute("""SELECT observation_id FROM price_observation
                                             WHERE commodity_id = 67 AND market_id = 3075 AND origin = 'WFP'
                                             ORDER BY observation_id""")]
    return iter(ids)


@pytest.fixture
def admin(db_full, conns):
    return conns("admin", db_full)


def new_case(conn, pool, priority="Normal"):
    return review.open_case(conn, next(pool), "transaction test", priority, "Opener").case_id


def audit_rows(admin, case_id):
    return admin.execute("""SELECT action, decision, decision_reason, reviewer, db_user, action_at
                            FROM review_audit WHERE case_id = %s ORDER BY audit_id""", (case_id,)).fetchall()


def wait_until_blocked(admin, dbname, timeout=15):
    """Poll pg_stat_activity until a backend of this database waits for a lock; return its wait info."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        row = admin.execute("""SELECT pid, wait_event_type, wait_event, left(query, 60) FROM pg_stat_activity
                               WHERE datname = %s AND wait_event_type = 'Lock'""", (dbname,)).fetchone()
        if row:
            return row
        time.sleep(0.05)
    return None


# ----------------------------------------------------------------------
# Audit trigger
# ----------------------------------------------------------------------
def test_audit_written_for_application_resolution(db_full, conns, admin, pool, evidence):
    """T-TXN-01 Resolving through the application writes one audit record with case, reviewer, action and time
    Expected: one audit row: action RESOLVED, the decision, reason, reviewer name, database login emi_reviewer and the resolution time.
    """
    reviewer = conns("reviewer", db_full)
    case_id = new_case(reviewer, pool)
    out = review.resolve_case(reviewer, case_id, "Follow up", "check with enumerator", "Saron Fiseha")
    rows = audit_rows(admin, case_id)
    evidence(f"audit rows for case #{case_id}: {rows}")
    assert len(rows) == 1
    assert rows[0][:5] == ("RESOLVED", "Follow up", "check with enumerator", "Saron Fiseha", "emi_reviewer")
    assert rows[0][5] == out["resolved_at"]


def test_audit_written_for_resolution_outside_application(db_full, conns, admin, pool, evidence):
    """T-TXN-02 A resolution made with plain SQL (not the application) is audited too
    Expected: an UPDATE typed in a psql-like session by the reviewer role and by the administrator each produce one audit row with the real login.
    """
    reviewer = conns("reviewer", db_full)
    by_reviewer = new_case(reviewer, pool)
    by_admin = new_case(reviewer, pool)
    reviewer.execute("""UPDATE review_case SET status='Resolved', decision='Keep', decision_reason='manual SQL',
                        resolved_by='Someone' WHERE case_id = %s""", (by_reviewer,))
    reviewer.commit()
    admin.execute("""UPDATE review_case SET status='Resolved', decision='Keep', decision_reason='admin SQL',
                     resolved_by='DBA' WHERE case_id = %s""", (by_admin,))
    a, b = audit_rows(admin, by_reviewer), audit_rows(admin, by_admin)
    evidence(f"reviewer SQL -> {a}\nadministrator SQL -> {b}")
    assert [(r[3], r[4]) for r in a] == [("Someone", "emi_reviewer")]
    assert [(r[3], r[4]) for r in b] == [("DBA", "postgres")]


def test_no_duplicate_audit_for_one_resolution(db_full, conns, admin, pool, evidence):
    """T-TXN-03 One committed resolution gives exactly one audit record, and a duplicate cannot be added
    Expected: exactly 1 audit row; inserting a second RESOLVED audit row for the case violates uq_audit_case_action; reviewer cannot insert audit rows at all.
    """
    reviewer = conns("reviewer", db_full)
    case_id = new_case(reviewer, pool)
    review.resolve_case(reviewer, case_id, "Keep", "fine", "Reviewer R")
    with pytest.raises(errors.UniqueViolation) as dup:
        admin.execute("""INSERT INTO review_audit (case_id, action, decision, decision_reason, reviewer, db_user, action_at)
                         VALUES (%s, 'RESOLVED', 'Keep', 'forged', 'x', 'x', now())""", (case_id,))
    with pytest.raises(errors.InsufficientPrivilege) as forged:
        reviewer.execute("""INSERT INTO review_audit (case_id, action, decision, decision_reason, reviewer, db_user, action_at)
                            VALUES (%s, 'RESOLVED', 'Keep', 'forged', 'x', 'x', now())""", (case_id,))
    reviewer.rollback()
    evidence(f"audit rows: {len(audit_rows(admin, case_id))}\nsecond audit row: {str(dup.value).splitlines()[0]}\n"
             f"reviewer forging an audit row: {str(forged.value).splitlines()[0]}")
    assert len(audit_rows(admin, case_id)) == 1


# ----------------------------------------------------------------------
# Atomic resolution and rollback
# ----------------------------------------------------------------------
def test_resolution_and_audit_commit_together(db_full, conns, admin, pool, evidence):
    """T-TXN-04 The resolution and its audit record become visible together, at commit
    Expected: before COMMIT another session sees the case Open and 0 audit rows; after COMMIT it sees Resolved and 1 audit row.
    """
    writer, observer = conns("reviewer", db_full), conns("reviewer", db_full)
    case_id = new_case(writer, pool)
    writer.execute("""UPDATE review_case SET status='Resolved', decision='Keep', decision_reason='atomic',
                      resolved_by='Reviewer R' WHERE case_id = %s""", (case_id,))
    inside = writer.execute("SELECT count(*) FROM review_audit WHERE case_id = %s", (case_id,)).fetchone()[0]
    before = (observer.execute("SELECT status FROM review_case WHERE case_id=%s", (case_id,)).fetchone()[0],
              observer.execute("SELECT count(*) FROM review_audit WHERE case_id=%s", (case_id,)).fetchone()[0])
    observer.commit()
    writer.commit()
    after = (observer.execute("SELECT status FROM review_case WHERE case_id=%s", (case_id,)).fetchone()[0],
             observer.execute("SELECT count(*) FROM review_audit WHERE case_id=%s", (case_id,)).fetchone()[0])
    observer.commit()
    evidence(f"writer inside its transaction sees {inside} audit row(s)\nother session before COMMIT: {before}\nother session after COMMIT: {after}")
    assert inside == 1 and before == ("Open", 0) and after == ("Resolved", 1)


def test_rollback_after_write(db_full, conns, admin, pool, evidence):
    """T-TXN-05 A failure after the write rolls everything back
    Expected: inside the failing transaction the resolution and audit row exist; after the forced error neither remains (case Open, no decision, 0 audit rows).
    """
    reviewer = conns("reviewer", db_full)
    case_id = new_case(reviewer, pool)
    seen = {}

    def fail_after_write(cur):
        cur.execute("SELECT status FROM review_case WHERE case_id = %s", (case_id,))
        seen["status"] = cur.fetchone()[0]
        cur.execute("SELECT count(*) FROM review_audit WHERE case_id = %s", (case_id,))
        seen["audit_inside"] = cur.fetchone()[0]
        raise RuntimeError("forced failure after the write, before COMMIT")

    with pytest.raises(RuntimeError):
        review.resolve_case(reviewer, case_id, "Keep", "will be rolled back", "Reviewer R", _after_write=fail_after_write)
    row = admin.execute("SELECT status, decision, decision_reason, resolved_by, resolved_at FROM review_case WHERE case_id=%s", (case_id,)).fetchone()
    evidence(f"inside the transaction: case status={seen['status']}, audit rows={seen['audit_inside']}\n"
             f"after the failure: case={row}, audit rows={len(audit_rows(admin, case_id))}")
    assert (seen["status"], seen["audit_inside"]) == ("Resolved", 1)
    assert row == ("Open", None, None, None, None) and audit_rows(admin, case_id) == []
    # and the case can still be resolved normally afterwards
    review.resolve_case(reviewer, case_id, "Keep", "now for real", "Reviewer R")
    assert len(audit_rows(admin, case_id)) == 1


def test_audit_failure_undoes_the_resolution(db_full, conns, admin, pool, evidence):
    """T-TXN-06 If the audit record cannot be written, the resolution does not stay committed
    Expected: with a conflicting audit row planted for the case, resolving raises a unique violation and the case is still Open with no decision.
    """
    reviewer = conns("reviewer", db_full)
    case_id = new_case(reviewer, pool)
    admin.execute("""INSERT INTO review_audit (case_id, action, decision, decision_reason, reviewer, db_user, action_at)
                     VALUES (%s, 'RESOLVED', 'Keep', 'planted to make the trigger fail', 'planted', 'postgres', now())""", (case_id,))
    with pytest.raises(errors.UniqueViolation) as info:
        review.resolve_case(reviewer, case_id, "Keep", "should not commit", "Reviewer R")
    row = admin.execute("SELECT status, decision, resolved_by FROM review_case WHERE case_id=%s", (case_id,)).fetchone()
    evidence(f"resolve failed with: {str(info.value).splitlines()[0]}\ncase afterwards: {row}")
    assert row == ("Open", None, None)


# ----------------------------------------------------------------------
# Concurrency
# ----------------------------------------------------------------------
def test_concurrent_resolution_through_application(db_full, conns, admin, pool, evidence):
    """T-TXN-07 Two connections resolve the same case at the same time: one commit, one audit record
    Expected: the second attempt waits for the row lock (seen in pg_stat_activity), then fails with AlreadyResolved; one resolution and one audit row remain.
    """
    first_conn, second_conn = conns("reviewer", db_full), conns("reviewer", db_full)
    case_id = new_case(first_conn, pool, "High")
    holding, release, results = threading.Event(), threading.Event(), {}

    def hold_the_lock(cur):
        holding.set()
        assert release.wait(30), "test did not release the first transaction"

    def attempt_a():
        try:
            results["A"] = review.resolve_case(first_conn, case_id, "Keep", "decision A", "Reviewer A", _after_write=hold_the_lock)
        except Exception as exc:                  # noqa: BLE001 - the test inspects the exception
            results["A"] = exc

    def attempt_b():
        assert holding.wait(30)
        try:
            results["B"] = review.resolve_case(second_conn, case_id, "Follow up", "decision B", "Reviewer B")
        except Exception as exc:                  # noqa: BLE001
            results["B"] = exc

    ta, tb = threading.Thread(target=attempt_a), threading.Thread(target=attempt_b)
    ta.start(); tb.start()
    assert holding.wait(30)
    waiting = wait_until_blocked(admin, db_full)
    still_running = tb.is_alive()
    release.set()
    ta.join(30); tb.join(30)

    row = admin.execute("SELECT status, decision, resolved_by FROM review_case WHERE case_id=%s", (case_id,)).fetchone()
    audits = audit_rows(admin, case_id)
    evidence(f"while A held the lock, B was waiting: backend pid={waiting[0]} wait_event_type={waiting[1]} wait_event={waiting[2]} "
             f"query='{waiting[3]}...'\nB still running before A committed: {still_running}\n"
             f"A result: {results['A']}\nB result: {type(results['B']).__name__}: {results['B']}\n"
             f"case: {row}; audit rows: {len(audits)}")
    assert waiting is not None and still_running
    assert isinstance(results["A"], dict) and isinstance(results["B"], review.AlreadyResolved)
    assert row == ("Resolved", "Keep", "Reviewer A") and len(audits) == 1


@pytest.mark.parametrize("isolation", ["READ COMMITTED", "REPEATABLE READ"])
def test_concurrent_plain_sql_resolution(db_full, conns, admin, pool, evidence, isolation):
    """T-TXN-08 Two plain-SQL sessions (no application, no explicit lock) resolve the same case
    Expected: the second UPDATE waits, then is rejected (guard trigger at READ COMMITTED, serialization failure at REPEATABLE READ); one resolution, one audit row.
    """
    a, b = conns("reviewer", db_full), conns("reviewer", db_full)
    case_id = new_case(a, pool)
    update = """UPDATE review_case SET status='Resolved', decision=%s, decision_reason=%s, resolved_by=%s
                WHERE case_id = %s"""
    level = {"READ COMMITTED": psycopg.IsolationLevel.READ_COMMITTED,
             "REPEATABLE READ": psycopg.IsolationLevel.REPEATABLE_READ}[isolation]
    a.isolation_level = level
    b.isolation_level = level
    b.execute("SELECT 1")                          # B's snapshot starts before A commits
    a.execute(update, ("Keep", "session A", "A", case_id))
    outcome = {}

    def session_b():
        try:
            b.execute(update, ("Follow up", "session B", "B", case_id))
            b.commit()
            outcome["B"] = "committed"
        except Exception as exc:                   # noqa: BLE001
            b.rollback()
            outcome["B"] = exc

    tb = threading.Thread(target=session_b)
    tb.start()
    waiting = wait_until_blocked(admin, db_full)
    a.commit()
    tb.join(30)
    row = admin.execute("SELECT decision, resolved_by FROM review_case WHERE case_id=%s", (case_id,)).fetchone()
    audits = audit_rows(admin, case_id)
    evidence(f"[{isolation}] B waited: {waiting is not None} (wait_event={waiting[2] if waiting else None})\n"
             f"B outcome: {type(outcome['B']).__name__}: {str(outcome['B']).splitlines()[0]}\ncase: {row}; audit rows: {len(audits)}")
    assert waiting is not None
    assert isinstance(outcome["B"], (errors.ObjectNotInPrerequisiteState, errors.SerializationFailure))
    assert row == ("Keep", "A") and len(audits) == 1


def test_many_simultaneous_resolutions(db_full, conns, admin, pool, evidence):
    """T-TXN-09 Eight connections try to resolve one case at the same instant
    Expected: exactly 1 succeeds, 7 get AlreadyResolved, 1 audit row.
    """
    n = 8
    connections = [conns("reviewer", db_full) for _ in range(n)]
    case_id = new_case(connections[0], pool)
    barrier, results = threading.Barrier(n), [None] * n

    def attempt(i):
        barrier.wait(30)
        try:
            results[i] = review.resolve_case(connections[i], case_id, review.DECISIONS[i % 3], f"attempt {i}", f"Reviewer {i}")
        except Exception as exc:                   # noqa: BLE001
            results[i] = exc

    threads = [threading.Thread(target=attempt, args=(i,)) for i in range(n)]
    [t.start() for t in threads]
    [t.join(60) for t in threads]
    won = [i for i, r in enumerate(results) if isinstance(r, dict)]
    lost = [r for r in results if isinstance(r, review.AlreadyResolved)]
    audits = audit_rows(admin, case_id)
    evidence(f"winner: attempt {won}; AlreadyResolved: {len(lost)}; other outcomes: "
             f"{[r for r in results if not isinstance(r, (dict, review.AlreadyResolved))]}\naudit rows: {len(audits)}")
    assert len(won) == 1 and len(lost) == n - 1 and len(audits) == 1
    assert audits[0][3] == f"Reviewer {won[0]}"
