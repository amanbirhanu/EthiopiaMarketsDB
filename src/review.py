"""Review workflow: open cases, queue, resolve (with audit via trigger).

  * Only ONE open case per observation (partial unique index).  Filing a second
    one returns the existing open case.
  * A resolution is ONE transaction: lock the case row, check it is still
    open, UPDATE it.  The audit row is written by a database trigger inside
    the same transaction (database/06_triggers.sql).
  * Review actions never touch price_observation.
"""

from dataclasses import dataclass

import psycopg

from . import db

PRIORITIES = ("Normal", "High")
DECISIONS = ("Keep", "Follow up", "Insufficient evidence")


class CaseNotFound(Exception):
    pass


class ObservationNotFound(Exception):
    pass


class AlreadyResolved(Exception):
    """The case was resolved (by someone else) before this attempt got the lock."""

    def __init__(self, case_id, decision, resolved_by, resolved_at):
        self.case_id, self.decision = case_id, decision
        self.resolved_by, self.resolved_at = resolved_by, resolved_at
        super().__init__(f"Case {case_id} is already resolved: decision '{decision}' by {resolved_by} "
                         f"at {resolved_at:%Y-%m-%d %H:%M:%S}.")


@dataclass
class OpenCaseResult:
    case_id: int
    created: bool          # False = an open case already existed and is returned instead
    priority: str
    reason: str
    opened_by: str
    created_at: object


def _clean(text: str, name: str) -> str:
    text = (text or "").strip()
    if not text:
        raise ValueError(f"{name} must not be empty.")
    return text


def open_case(conn: psycopg.Connection, observation_id: int, reason: str,
              priority: str, opened_by: str) -> OpenCaseResult:
    """Open a review case on a source observation, or return the existing open case."""
    reason, opened_by = _clean(reason, "Reason"), _clean(opened_by, "Reviewer name")
    if priority not in PRIORITIES:
        raise ValueError(f"Priority must be one of: {', '.join(PRIORITIES)}.")
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM price_observation WHERE observation_id = %s", (observation_id,))
            if cur.fetchone() is None:
                raise ObservationNotFound(f"Observation {observation_id} does not exist.")
            for _attempt in range(3):
                cur.execute("""INSERT INTO review_case (observation_id, reason, priority, opened_by)
                               VALUES (%s, %s, %s, %s)
                               ON CONFLICT (observation_id) WHERE status = 'Open' DO NOTHING
                               RETURNING case_id""", (observation_id, reason, priority, opened_by))
                inserted = cur.fetchone() is not None
                cur.execute("""SELECT case_id, priority, reason, opened_by, created_at FROM review_case
                               WHERE observation_id = %s AND status = 'Open'""", (observation_id,))
                row = cur.fetchone()
                if row:
                    conn.commit()
                    return OpenCaseResult(row[0], inserted, row[1], row[2], row[3], row[4])
                # The other open case was resolved between the two statements: try again.
        raise RuntimeError("Could not open or find a review case; please try again.")
    except Exception:
        conn.rollback()
        raise


def review_queue(conn: psycopg.Connection):
    """Open cases: High priority first, then Normal; oldest first inside each priority."""
    return db.query(conn, """SELECT case_id, priority, created_at, observation_id, market_name, obs_month,
                                    price, reason, opened_by
                             FROM v_review_queue
                             ORDER BY priority_rank, created_at, case_id""")


def case_history(conn: psycopg.Connection, only_resolved: bool = False):
    """All cases with status and decision (what an analyst sees later)."""
    return db.query(conn, """SELECT case_id, status, priority, observation_id, market_name, obs_month, price,
                                    decision, decision_reason, resolved_by, resolved_at
                             FROM v_review_history
                             WHERE (NOT %s OR status = 'Resolved')
                             ORDER BY case_id""", (only_resolved,))


def audit_history(conn: psycopg.Connection):
    return db.query(conn, """SELECT audit_id, case_id, action, decision, reviewer, db_user, action_at,
                                    market_name, obs_month
                             FROM v_audit_history ORDER BY audit_id""")


def resolve_case(conn: psycopg.Connection, case_id: int, decision: str, reason: str,
                 reviewer: str, *, _after_write=None) -> dict:
    """Resolve a case: one transaction, one decision, one audit row (trigger).

    Concurrency: SELECT ... FOR UPDATE locks the case row.  A second attempt on
    the same case waits for the first transaction to end, then sees status
    'Resolved' and raises AlreadyResolved.  (READ COMMITTED is enough because
    the row lock serialises the two attempts; see reports/final_report.md.)

    `_after_write` is a TEST HOOK: it is called after the UPDATE and before
    COMMIT, so tests can force a failure and prove the rollback.
    """
    reason, reviewer = _clean(reason, "Reason"), _clean(reviewer, "Reviewer name")
    if decision not in DECISIONS:
        raise ValueError(f"Decision must be one of: {', '.join(DECISIONS)}.")
    try:
        with conn.cursor() as cur:
            cur.execute("""SELECT status, decision, resolved_by, resolved_at
                           FROM review_case WHERE case_id = %s FOR UPDATE""", (case_id,))
            row = cur.fetchone()
            if row is None:
                raise CaseNotFound(f"Case {case_id} does not exist.")
            status, old_decision, old_by, old_at = row
            if status != "Open":
                raise AlreadyResolved(case_id, old_decision, old_by, old_at)
            cur.execute("""UPDATE review_case
                           SET status = 'Resolved', decision = %s, decision_reason = %s, resolved_by = %s
                           WHERE case_id = %s
                           RETURNING resolved_at""", (decision, reason, reviewer, case_id))
            resolved_at = cur.fetchone()[0]
            if _after_write is not None:
                _after_write(cur)
        conn.commit()
        return {"case_id": case_id, "decision": decision, "resolved_by": reviewer, "resolved_at": resolved_at}
    except Exception:
        conn.rollback()
        raise
