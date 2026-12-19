"""Security tests: the three database roles are tested with REAL connections and REAL attempts.

Every attempt runs in a transaction that is rolled back, so the allowed operations leave no trace.
A "denied" result must be a PostgreSQL permission error (SQLSTATE 42501), not any other failure.
"""

import os
import re
import subprocess
from pathlib import Path

import psycopg
import pytest
from psycopg import errors

from src import config, review

ROOT = Path(__file__).resolve().parent.parent

REPORT_CALL = ("SELECT count(*) FROM rpt_cheaper_market_changes(3075, 488, 67, '100 KG', 'Retail', 'ETB', "
               "ARRAY['actual'], '2025-01-01', '2025-12-01')")
TEST_ROW = ("INSERT INTO price_observation (origin, obs_date, market_id, commodity_id, unit, priceflag, pricetype, "
            "currency, price) VALUES ('TEST', '2030-01-15', 3075, 67, '100 KG', 'actual', 'Retail', 'ETB', 1)")

OPERATIONS = {
    "SELECT price_observation": "SELECT count(*) FROM price_observation",
    "SELECT review_case": "SELECT count(*) FROM review_case",
    "SELECT review_audit": "SELECT count(*) FROM review_audit",
    "SELECT v_review_queue": "SELECT count(*) FROM v_review_queue",
    "SELECT v_review_history": "SELECT count(*) FROM v_review_history",
    "run report function": REPORT_CALL,
    "SELECT materialized view": "SELECT count(*) FROM mv_series_monthly_summary",
    "INSERT review_case": "INSERT INTO review_case (observation_id, reason, opened_by) VALUES (%(free_obs)s, 'perm test', 'x')",
    "UPDATE review_case (resolve)": "UPDATE review_case SET status='Resolved', decision='Keep', decision_reason='x', resolved_by='y' WHERE case_id = %(case)s",
    "UPDATE price_observation": "UPDATE price_observation SET price = price + 1 WHERE observation_id = %(obs)s",
    "DELETE price_observation": "DELETE FROM price_observation WHERE observation_id = %(obs)s",
    "INSERT price_observation": TEST_ROW,
    "INSERT market": "INSERT INTO market (market_id, market_name, countryiso3) VALUES (888888, 'Perm Test', 'ETH')",
    "INSERT commodity": "INSERT INTO commodity (commodity_id, commodity_name, category) VALUES (888888, 'Perm Test', 'x')",
    "INSERT import_batch": "INSERT INTO import_batch (source_file, entity, file_sha256) VALUES ('f', 'prices', 'x')",
    "INSERT review_audit": "INSERT INTO review_audit (case_id, action, decision, decision_reason, reviewer, db_user, action_at) VALUES (%(case)s, 'RESOLVED', 'Keep', 'x', 'x', 'x', now())",
    "UPDATE review_audit": "UPDATE review_audit SET reviewer = 'forged'",
    "DELETE review_audit": "DELETE FROM review_audit",
    "refresh materialized view": "SELECT refresh_series_summary()",
    "CREATE TABLE": "CREATE TABLE sneaky (id int)",
}

EXPECTED = {   # operation -> {role: allowed?}
    "SELECT price_observation":     dict(analyst=True,  reviewer=True,  importer=True),
    "SELECT review_case":           dict(analyst=True,  reviewer=True,  importer=False),
    "SELECT review_audit":          dict(analyst=True,  reviewer=True,  importer=False),
    "SELECT v_review_queue":        dict(analyst=True,  reviewer=True,  importer=False),
    "SELECT v_review_history":      dict(analyst=True,  reviewer=True,  importer=False),
    "run report function":          dict(analyst=True,  reviewer=True,  importer=False),
    "SELECT materialized view":     dict(analyst=True,  reviewer=True,  importer=False),
    "INSERT review_case":           dict(analyst=False, reviewer=True,  importer=False),
    "UPDATE review_case (resolve)": dict(analyst=False, reviewer=True,  importer=False),
    "UPDATE price_observation":     dict(analyst=False, reviewer=False, importer=False),
    "DELETE price_observation":     dict(analyst=False, reviewer=False, importer=False),
    "INSERT price_observation":     dict(analyst=False, reviewer=False, importer=True),
    "INSERT market":                dict(analyst=False, reviewer=False, importer=True),
    "INSERT commodity":             dict(analyst=False, reviewer=False, importer=True),
    "INSERT import_batch":          dict(analyst=False, reviewer=False, importer=True),
    "INSERT review_audit":          dict(analyst=False, reviewer=False, importer=False),
    "UPDATE review_audit":          dict(analyst=False, reviewer=False, importer=False),
    "DELETE review_audit":          dict(analyst=False, reviewer=False, importer=False),
    "refresh materialized view":    dict(analyst=False, reviewer=False, importer=True),
    "CREATE TABLE":                 dict(analyst=False, reviewer=False, importer=False),
}


@pytest.fixture(scope="module")
def fixtures(db_full):
    """An observation and an open case that the permission attempts point at."""
    with psycopg.connect(**{**config.admin_credentials(), "dbname": db_full}, autocommit=True) as admin:
        obs = admin.execute("SELECT observation_id FROM price_observation WHERE market_id = 3075 AND commodity_id = 67 "
                            "AND origin = 'WFP' ORDER BY observation_id LIMIT 1").fetchone()[0]
    with psycopg.connect(**{**config.admin_credentials(), "dbname": db_full}, autocommit=True) as admin:
        free = admin.execute("SELECT observation_id FROM price_observation WHERE market_id = 3075 AND commodity_id = 67 "
                             "AND origin = 'WFP' ORDER BY observation_id OFFSET 5 LIMIT 1").fetchone()[0]
    with psycopg.connect(**{**config.role_credentials("reviewer"), "dbname": db_full}) as reviewer:
        case = review.open_case(reviewer, obs, "permission test case", "Normal", "Tester").case_id
        # one resolved case so that an audit row exists to attack
        other = reviewer.execute("SELECT observation_id FROM price_observation WHERE market_id = 488 AND commodity_id = 67 "
                                 "AND origin = 'WFP' ORDER BY observation_id LIMIT 1").fetchone()[0]
        resolved = review.open_case(reviewer, other, "audit target", "Normal", "Tester").case_id
        review.resolve_case(reviewer, resolved, "Keep", "make an audit row", "Tester")
    return {"obs": obs, "case": case, "resolved_case": resolved, "free_obs": free}


def attempt(conn, statement, params):
    """Run one statement and roll back.  Returns 'allowed' or the PostgreSQL error class name."""
    try:
        conn.execute(statement, params)
        return "allowed"
    except psycopg.Error as exc:
        return type(exc).__name__
    finally:
        conn.rollback()


def run_matrix(db_full, conns, fixtures, role):
    conn = conns(role, db_full)
    params = {"obs": fixtures["obs"], "case": fixtures["case"], "free_obs": fixtures["free_obs"]}
    return {name: attempt(conn, statement, params) for name, statement in OPERATIONS.items()}


def table(results, role):
    return "\n".join(f"{name:<32} {role:<9} -> {outcome}" for name, outcome in results.items())


def check(results, role):
    wrong = []
    for name, outcome in results.items():
        allowed = EXPECTED.get(name, {}).get(role)
        if allowed is None:
            continue
        if allowed and outcome != "allowed":
            wrong.append(f"{name}: expected allowed, got {outcome}")
        if not allowed and outcome != "InsufficientPrivilege":
            wrong.append(f"{name}: expected permission denied, got {outcome}")
    assert not wrong, wrong


def test_analyst_can_read_but_not_write(db_full, conns, fixtures, evidence):
    """T-SEC-01 The analyst role can read prices, reports and case status, and cannot write anything
    Expected: all SELECTs and report calls are allowed; INSERT/UPDATE/DELETE on cases, observations, markets, import data and audit rows, the refresh function and CREATE TABLE are denied (42501).
    """
    results = run_matrix(db_full, conns, fixtures, "analyst")
    evidence(table(results, "analyst"))
    check(results, "analyst")


def test_reviewer_can_review_but_not_touch_source_data(db_full, conns, fixtures, evidence):
    """T-SEC-02 The reviewer role can read the queue and file/resolve cases, and cannot change source data, imports or audit rows
    Expected: SELECT, INSERT review_case and UPDATE (resolve) are allowed; changing observations, markets, commodities, import tables, audit rows and the refresh function are denied (42501).
    """
    results = run_matrix(db_full, conns, fixtures, "reviewer")
    evidence(table(results, "reviewer"))
    check(results, "reviewer")


def test_importer_is_separate(db_full, conns, fixtures, evidence):
    """T-SEC-03 The importer role only loads source data: it has no access to reviews and cannot alter loaded rows
    Expected: INSERT of observations/markets/import data and the refresh function are allowed; every review table, view and report is denied; UPDATE/DELETE of observations denied.
    """
    results = run_matrix(db_full, conns, fixtures, "importer")
    evidence(table(results, "importer"))
    check(results, "importer")


def test_reviewer_column_privileges(db_full, conns, fixtures, evidence):
    """T-SEC-04 A reviewer can only fill the intended columns of a case
    Expected: updating reason, priority, resolved_at, observation_id or created_at is denied by column privileges; the audit table cannot be touched.
    """
    conn = conns("reviewer", db_full)
    outcomes = {}
    for column, value in (("reason", "'rewritten'"), ("priority", "'High'"), ("resolved_at", "now()"),
                          ("observation_id", "1"), ("created_at", "now()"), ("opened_by", "'someone else'")):
        outcomes[column] = attempt(conn, f"UPDATE review_case SET {column} = {value} WHERE case_id = %(case)s",
                                   {"case": fixtures["case"]})
    evidence("\n".join(f"UPDATE review_case SET {c} -> {o}" for c, o in outcomes.items()))
    assert set(outcomes.values()) == {"InsufficientPrivilege"}


def test_audit_rows_are_immutable_even_for_the_owner(db_full, conns, fixtures, evidence):
    """T-SEC-05 Audit records cannot be changed or deleted by anybody, not even the administrator
    Expected: UPDATE, DELETE and TRUNCATE on review_audit fail for the administrator with 'append-only'; row count unchanged.
    """
    admin = conns("admin", db_full)
    before = admin.execute("SELECT count(*) FROM review_audit").fetchone()[0]
    messages = []
    for statement in ("UPDATE review_audit SET reviewer = 'forged'", "DELETE FROM review_audit", "TRUNCATE review_audit"):
        with pytest.raises(errors.InsufficientPrivilege) as info:
            admin.execute(statement)
        messages.append(f"{statement}: {str(info.value).splitlines()[0]}")
    after = admin.execute("SELECT count(*) FROM review_audit").fetchone()[0]
    evidence("\n".join(messages) + f"\naudit rows before={before} after={after}")
    assert before == after >= 1


def test_source_observations_are_immutable_even_for_the_owner(db_full, conns, fixtures, evidence):
    """T-SEC-06 Source observations cannot be changed or deleted by anybody; test rows can be removed
    Expected: UPDATE and DELETE of a WFP observation fail for the administrator; the price is unchanged; a TEST row can be deleted.
    """
    admin = conns("admin", db_full)
    before = admin.execute("SELECT price FROM price_observation WHERE observation_id = %s", (fixtures["obs"],)).fetchone()[0]
    messages = []
    for statement in ("UPDATE price_observation SET price = price * 2 WHERE observation_id = %s",
                      "DELETE FROM price_observation WHERE observation_id = %s"):
        with pytest.raises(errors.InsufficientPrivilege) as info:
            admin.execute(statement, (fixtures["obs"],))
        messages.append(str(info.value).splitlines()[0])
    after = admin.execute("SELECT price FROM price_observation WHERE observation_id = %s", (fixtures["obs"],)).fetchone()[0]
    admin.execute(TEST_ROW)
    admin.execute("DELETE FROM price_observation WHERE origin = 'TEST'")
    evidence("\n".join(messages) + f"\nprice before={before} after={after}; TEST row inserted and deleted")
    assert before == after


def test_login_without_grant_cannot_connect(db_full, conns, evidence):
    """T-SEC-07 A database login that is not one of the three roles cannot connect
    Expected: a new role without CONNECT permission is refused with 'permission denied for database'.
    """
    admin = conns("admin", db_full)
    admin.execute("DROP ROLE IF EXISTS emi_outsider")
    admin.execute("CREATE ROLE emi_outsider LOGIN PASSWORD 'outsider_pw'")
    try:
        with pytest.raises(psycopg.OperationalError) as info:
            psycopg.connect(**{**config.server_settings(), "dbname": db_full, "user": "emi_outsider", "password": "outsider_pw"})
        evidence(str(info.value).strip().splitlines()[-1])
        assert "permission denied" in str(info.value)
    finally:
        admin.execute("DROP ROLE emi_outsider")


def test_roles_have_no_dangerous_attributes(db_full, conns, evidence):
    """T-SEC-08 The application roles are ordinary login roles with passwords
    Expected: NOSUPERUSER, NOCREATEDB, NOCREATEROLE, can log in, password set (stored hashed with SCRAM) for all three.
    """
    admin = conns("admin", db_full)
    rows = admin.execute("""SELECT rolname, rolsuper, rolcreatedb, rolcreaterole, rolcanlogin,
                                   rolpassword IS NOT NULL, left(rolpassword, 13)
                            FROM pg_authid WHERE rolname LIKE 'emi\\_%' ORDER BY 1""").fetchall()
    evidence("\n".join(f"{r[0]}: super={r[1]} createdb={r[2]} createrole={r[3]} login={r[4]} password_set={r[5]} ({r[6]}...)" for r in rows))
    assert [r[0] for r in rows] == ["emi_analyst", "emi_importer", "emi_reviewer"]
    assert all((r[1], r[2], r[3], r[4], r[5]) == (False, False, False, True, True) for r in rows)
    assert all(r[6].startswith("SCRAM-SHA-256") for r in rows)


def test_no_credentials_in_repository(evidence):
    """T-SEC-09 No real password is stored in the repository files
    Expected: .env is ignored by git, .env.example holds placeholders only, and none of the configured passwords appears in any tracked file.
    """
    ignore = (ROOT / ".gitignore").read_text()
    example = (ROOT / ".env.example").read_text()
    secrets = {v for k, v in os.environ.items() if k.startswith("EMI_") and k.endswith("_PASSWORD") and v}
    found = []
    for path in ROOT.rglob("*"):
        rel = path.relative_to(ROOT)
        if (not path.is_file() or rel.parts[0] in (".git", "data", "backups", ".pytest_cache") or "__pycache__" in rel.parts
                or rel.name == ".env"):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        found += [f"{rel}: contains a configured password" for s in secrets if s in text]
    placeholders = re.findall(r"^EMI_\w*PASSWORD=(.*)$", example, flags=re.M)
    evidence(f".gitignore lists .env: {'.env' in ignore.splitlines()}\n.env.example passwords: {placeholders}\n"
             f"files scanned for {len(secrets)} configured secrets, hits: {found or 'none'}")
    assert ".env" in ignore.splitlines() and not found
    assert placeholders and all(p.startswith("change-me") for p in placeholders)
