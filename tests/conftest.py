"""Shared test fixtures.

How the tests get a database
  * A session fixture builds two TEMPLATE databases from nothing, exactly like a
    new user would (scripts/setup_database.py functions):
        emi_tpl_empty  schema only
        emi_tpl_full   schema + the full course snapshot imported
  * Each test module clones a template (CREATE DATABASE ... TEMPLATE ...), so
    tests never touch the real 'ethiomarket' database and never depend on each
    other.  Clones are dropped when the session ends.
  * Test rows added by tests have origin = 'TEST' and live only in those clones.

Test records for the results document
  * The first docstring line of a test is "<ID> <description>"; a line that starts with
    "Expected:" gives the expected result.  The `evidence` fixture records what was
    actually observed.  scripts/run_tests.py turns this into docs/test_results.md.
"""

import json
import os
import sys
from pathlib import Path

import pytest
from psycopg import sql

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from scripts import setup_database          # noqa: E402
from src import config, db, importer       # noqa: E402

TEMPLATE_EMPTY = "emi_tpl_empty"
TEMPLATE_FULL = "emi_tpl_full"


# ----------------------------------------------------------------------
# Results collection (feeds docs/test_results.md)
# ----------------------------------------------------------------------
_RESULTS: list[dict] = []
_DOCS: dict[str, str] = {}


def pytest_addoption(parser):
    parser.addoption("--results-json", default=None, help="write a JSON record of every test result")


def pytest_collection_modifyitems(items):
    for item in items:
        _DOCS[item.nodeid] = (getattr(item.function, "__doc__", None) or "").strip()


def pytest_runtest_logreport(report):
    failed_setup = report.when == "setup" and report.outcome != "passed"
    if report.when != "call" and not failed_setup:
        return
    doc = _DOCS.get(report.nodeid, "")
    lines = [ln.strip() for ln in doc.splitlines() if ln.strip()]
    header = lines[0] if lines else report.nodeid
    test_id, _, description = header.partition(" ")
    expected = " ".join(ln[len("Expected:"):].strip() if ln.startswith("Expected:") else ln
                        for ln in _after_expected(lines))
    evidence = [value for key, value in report.user_properties if key == "evidence"]
    outcome = {"passed": "PASS", "failed": "FAIL", "skipped": "NOT RUN"}.get(report.outcome, report.outcome)
    _RESULTS.append({
        "id": test_id, "description": description, "expected": expected, "outcome": outcome,
        "evidence": evidence, "nodeid": report.nodeid,
        "error": (str(report.longrepr)[-1500:] if report.outcome != "passed" else ""),
        "duration": round(report.duration, 2),
    })


def _after_expected(lines):
    for index, line in enumerate(lines):
        if line.startswith("Expected:"):
            return lines[index:]
    return []


def pytest_sessionfinish(session):
    path = session.config.getoption("--results-json")
    if path:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(json.dumps(_RESULTS, indent=1), encoding="utf-8")


@pytest.fixture
def evidence(request):
    """Call evidence("what was observed") to store the actual result of a test."""
    def add(text):
        request.node.user_properties.append(("evidence", str(text)))
    return add


# ----------------------------------------------------------------------
# Databases
# ----------------------------------------------------------------------
def _drop(name: str) -> None:
    with db.connect_admin("postgres", autocommit=True) as conn:
        conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


def _clone(template: str, name: str) -> None:
    _drop(name)
    with db.connect_admin("postgres", autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(sql.Identifier(name),
                                                                     sql.Identifier(template)))


@pytest.fixture(scope="session", autouse=True)
def templates():
    """Build both template databases from nothing (the same code path as a new user)."""
    try:
        config.admin_credentials()
        for role in config.ROLES:
            config.role_credentials(role)
    except RuntimeError as exc:
        pytest.exit(f"Test environment not configured: {exc}", returncode=2)

    for template, with_data in ((TEMPLATE_EMPTY, False), (TEMPLATE_FULL, True)):
        setup_database.create_database(template, reset=True)
        setup_database.run_sql_files(template)
    setup_database.set_role_passwords(TEMPLATE_EMPTY)          # roles are cluster-wide
    with db.connect("importer", TEMPLATE_FULL) as conn:
        importer.run_full_import(conn)
    created: list[str] = []
    yield created
    for name in created:
        _drop(name)
    _drop(TEMPLATE_EMPTY)
    _drop(TEMPLATE_FULL)


def _make_clone(templates, template: str, name: str) -> str:
    _clone(template, name)
    templates.append(name)
    # CREATE DATABASE ... TEMPLATE does not copy database-level privileges (CONNECT): re-apply them.
    with db.connect_admin(name, autocommit=True) as conn:
        conn.execute("SELECT grant_database_access()")
    return name


@pytest.fixture(scope="module")
def db_full(request, templates):
    """A private copy of the fully imported database for this test module."""
    return _make_clone(templates, TEMPLATE_FULL, "emi_t_" + request.module.__name__.replace("test_", ""))


@pytest.fixture(scope="module")
def db_empty(request, templates):
    """A private copy of the empty schema for this test module."""
    return _make_clone(templates, TEMPLATE_EMPTY, "emi_t_" + request.module.__name__.replace("test_", "") + "_e")


@pytest.fixture
def make_db(templates, request):
    """Factory: make_db('full' | 'empty') returns the name of a brand-new clone."""
    counter = {"n": 0}

    def factory(kind: str = "full") -> str:
        counter["n"] += 1
        name = f"emi_t_{request.function.__name__[:30]}_{counter['n']}"
        return _make_clone(templates, TEMPLATE_FULL if kind == "full" else TEMPLATE_EMPTY, name)
    return factory


@pytest.fixture
def conns():
    """Open connections that are closed after the test: conns('reviewer', dbname)."""
    opened = []

    def open_connection(role: str, dbname: str):
        # The admin connection autocommits: a forgotten read transaction on it must never hold
        # a lock (for example on the materialized view) that blocks another connection.
        # Role connections behave like the application: they need an explicit commit.
        connection = db.connect_admin(dbname, autocommit=True) if role == "admin" else db.connect(role, dbname)
        connection.execute("SET lock_timeout = '30s'")       # a lock bug fails fast instead of hanging
        if not connection.autocommit:
            connection.commit()
        opened.append(connection)
        return connection
    yield open_connection
    for connection in opened:
        if not connection.closed:
            connection.close()
