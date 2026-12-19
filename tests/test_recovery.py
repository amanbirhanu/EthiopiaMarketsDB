"""Backup and recovery tests: pg_dump / pg_restore into a second database, then compare."""

import os
import subprocess
from pathlib import Path

import pytest
from psycopg import errors, sql

from src import config, db, review

ROOT = Path(__file__).resolve().parent.parent
TABLES = ["market", "commodity", "import_batch", "import_rejection", "price_observation",
          "review_case", "review_audit", "mv_series_monthly_summary"]


def pg_env():
    return {**os.environ, "PGPASSWORD": config.admin_credentials()["password"]}


def pg_args():
    settings = config.admin_credentials()
    return ["-h", settings["host"], "-p", str(settings["port"]), "-U", settings["user"]]


@pytest.fixture(scope="module")
def source(db_full):
    """The source database with some review history in it."""
    from psycopg import connect
    with connect(**{**config.role_credentials("reviewer"), "dbname": db_full}) as reviewer:
        ids = [r[0] for r in reviewer.execute("SELECT observation_id FROM price_observation WHERE market_id = 3075 "
                                              "AND commodity_id = 67 AND origin = 'WFP' ORDER BY observation_id LIMIT 4")]
        review.open_case(reviewer, ids[0], "restore test: open High", "High", "Suud")
        review.open_case(reviewer, ids[1], "restore test: open Normal", "Normal", "Suud")
        done = review.open_case(reviewer, ids[2], "restore test: resolved", "Normal", "Suud")
        review.resolve_case(reviewer, done.case_id, "Insufficient evidence", "only one enumerator", "Suud")
    return db_full


@pytest.fixture(scope="module")
def restored(source, tmp_path_factory, templates):
    """pg_dump the source, create a second database and pg_restore into it."""
    dump = tmp_path_factory.mktemp("dump") / "backup.dump"
    target = source + "_restored"
    subprocess.run(["pg_dump", *pg_args(), "-Fc", "-f", str(dump), source], check=True, env=pg_env(), capture_output=True)
    with db.connect_admin("postgres", autocommit=True) as conn:
        conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(target)))
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(target)))
    templates.append(target)
    subprocess.run(["pg_restore", *pg_args(), "-d", target, "--exit-on-error", str(dump)], check=True, env=pg_env(), capture_output=True)
    with db.connect_admin(target, autocommit=True) as conn:
        conn.execute("SELECT grant_database_access()")      # database-level privileges are not part of a plain restore
    return {"source": source, "target": target, "dump": dump}


def values(dbname, query):
    with db.connect_admin(dbname, autocommit=True) as conn:
        return conn.execute(query).fetchall()


def test_backup_created(restored, evidence):
    """T-REC-01 pg_dump creates a backup file of the populated database
    Expected: a non-empty custom-format dump file that pg_restore can list.
    """
    size = restored["dump"].stat().st_size
    listing = subprocess.run(["pg_restore", "--list", str(restored["dump"])], capture_output=True, text=True, check=True).stdout
    entries = [ln for ln in listing.splitlines() if ln and not ln.startswith(";")]
    evidence(f"dump size = {size} bytes; {len(entries)} objects in the archive")
    assert size > 100_000 and any("TABLE DATA public price_observation" in ln for ln in entries)


def test_restored_row_counts_match(restored, evidence):
    """T-REC-02 The restored database has the same row counts as the source
    Expected: every table and the materialized view have equal counts (66125 observations, 327 markets, 3 review cases, 1 audit row).
    """
    rows = []
    for table in TABLES:
        a = values(restored["source"], f"SELECT count(*) FROM {table}")[0][0]
        b = values(restored["target"], f"SELECT count(*) FROM {table}")[0][0]
        rows.append((table, a, b))
        assert a == b, table
    evidence("\n".join(f"{t}: source={a} restored={b}" for t, a, b in rows))
    counts = {t: a for t, a, _ in rows}
    assert counts["price_observation"] == 66125 and counts["review_case"] == 3 and counts["review_audit"] == 1


def test_review_history_identical(restored, evidence):
    """T-REC-03 The review-history query gives identical output in both databases
    Expected: v_review_history and v_audit_history return identical rows (3 cases, 1 audit record) in source and restored copy.
    """
    history = ("SELECT case_id, status, priority, observation_id, reason, decision, decision_reason, resolved_by, resolved_at "
               "FROM v_review_history ORDER BY case_id")
    audit = "SELECT audit_id, case_id, action, decision, reviewer, db_user, action_at FROM v_audit_history ORDER BY audit_id"
    h1, h2 = values(restored["source"], history), values(restored["target"], history)
    a1, a2 = values(restored["source"], audit), values(restored["target"], audit)
    evidence("restored review history:\n" + "\n".join(f"#{r[0]} {r[1]} {r[2]} obs {r[3]} decision={r[5]}" for r in h2)
             + f"\nrestored audit rows: {len(a2)}; identical to source: {h1 == h2 and a1 == a2}")
    assert h1 == h2 and a1 == a2 and len(h2) == 3 and len(a2) == 1


def test_constraints_and_objects_restored(restored, evidence):
    """T-REC-04 Constraints, indexes, triggers, views, functions and privileges are restored
    Expected: constraint, index and trigger names, view/matview/function counts, table grants and the database CONNECT ACL are identical.
    """
    checks = {
        "constraints": "SELECT string_agg(conname || ':' || pg_get_constraintdef(oid), ',' ORDER BY conname) FROM pg_constraint WHERE connamespace = 'public'::regnamespace",
        "indexes": "SELECT string_agg(indexdef, ',' ORDER BY indexname) FROM pg_indexes WHERE schemaname = 'public'",
        "triggers": "SELECT string_agg(tgname, ',' ORDER BY tgname) FROM pg_trigger WHERE NOT tgisinternal",
        "views": "SELECT string_agg(viewname, ',' ORDER BY viewname) FROM pg_views WHERE schemaname = 'public'",
        "materialized views": "SELECT string_agg(matviewname, ',' ORDER BY matviewname) FROM pg_matviews WHERE schemaname = 'public'",
        "functions": "SELECT string_agg(proname, ',' ORDER BY proname) FROM pg_proc WHERE pronamespace = 'public'::regnamespace",
        "table grants": "SELECT string_agg(grantee || table_name || privilege_type, ',' ORDER BY grantee, table_name, privilege_type) FROM information_schema.role_table_grants WHERE table_schema = 'public' AND grantee LIKE 'emi\\_%'",
    }
    lines = []
    for name, query in checks.items():
        a, b = values(restored["source"], query)[0][0], values(restored["target"], query)[0][0]
        lines.append(f"{name}: identical={a == b} ({len(a.split(',')) if a else 0} entries)")
        assert a == b and a, name
    acl = "SELECT datacl::text FROM pg_database WHERE datname = %s"
    with db.connect_admin("postgres", autocommit=True) as conn:
        acl_s = conn.execute(acl, (restored["source"],)).fetchone()[0].replace(restored["source"], "DB")
        acl_t = conn.execute(acl, (restored["target"],)).fetchone()[0].replace(restored["target"], "DB")
    lines.append(f"database ACL identical after grant_database_access(): {acl_s == acl_t}")
    evidence("\n".join(lines))
    assert acl_s == acl_t


def test_restored_database_still_enforces_rules(restored, conns, evidence):
    """T-REC-05 The restored database still enforces its rules and roles
    Expected: source observations and audit rows cannot be changed, a second open case is rejected by the restored partial unique index, the reviewer role can still resolve a case, and the audit trigger still fires.
    """
    admin = conns("admin", restored["target"])
    outcomes = []
    with pytest.raises(errors.InsufficientPrivilege):
        admin.execute("UPDATE price_observation SET price = 1 WHERE origin = 'WFP'")
    outcomes.append("UPDATE of a source observation: rejected")
    with pytest.raises(errors.InsufficientPrivilege):
        admin.execute("DELETE FROM review_audit")
    outcomes.append("DELETE of audit rows: rejected")
    open_obs = admin.execute("SELECT observation_id FROM review_case WHERE status = 'Open' LIMIT 1").fetchone()[0]
    reviewer = conns("reviewer", restored["target"])
    existing = review.open_case(reviewer, open_obs, "second filing after restore", "Normal", "Tester")
    outcomes.append(f"second open case on observation {open_obs}: existing case #{existing.case_id} returned (created={existing.created})")
    assert existing.created is False
    review.resolve_case(reviewer, existing.case_id, "Keep", "resolved in the restored copy", "Tester")
    audits = admin.execute("SELECT count(*) FROM review_audit").fetchone()[0]
    outcomes.append(f"resolved case #{existing.case_id} as reviewer role in the restored copy; audit rows now {audits}")
    evidence("\n".join(outcomes))
    assert audits == 2


def test_backup_restore_script(make_db, templates, evidence):
    """T-REC-06 The repository script scripts/backup_restore.sh runs the whole procedure and verifies it
    Expected: exit code 0 and the line 'BACKUP AND RESTORE VERIFIED' with every check PASS.
    """
    name = make_db("full")
    env = {**pg_env(), "EMI_DB_NAME": name}
    templates.append(name + "_restored")
    proc = subprocess.run(["bash", "scripts/backup_restore.sh"], cwd=ROOT, env=env, capture_output=True, text=True, timeout=300)
    passes = proc.stdout.count("PASS ")
    fails = proc.stdout.count("FAIL ")
    for dump in (ROOT / "backups").glob(f"{name}_*.dump"):
        dump.unlink()
    evidence(f"exit code {proc.returncode}; {passes} checks PASS, {fails} FAIL\n" + proc.stdout.strip().splitlines()[-1])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "BACKUP AND RESTORE VERIFIED" in proc.stdout and fails == 0 and passes >= 20
