"""Database access helpers (psycopg 3).

Every SQL statement in the application is executed with bound parameters
(`%s` placeholders + a parameter tuple).  User input is never concatenated
into SQL text.
"""

import psycopg
from psycopg import errors

from . import config


def connect(role: str, dbname: str | None = None) -> psycopg.Connection:
    """Open a connection as one of the application roles."""
    params = config.role_credentials(role)
    if dbname:
        params["dbname"] = dbname
    params["application_name"] = f"ethiomarket-{role}"
    return psycopg.connect(**params)


def connect_admin(dbname: str | None = None, autocommit: bool = False) -> psycopg.Connection:
    """Open a connection as the administrator (setup and tests only)."""
    params = config.admin_credentials()
    if dbname:
        params["dbname"] = dbname
    params["application_name"] = "ethiomarket-admin"
    return psycopg.connect(autocommit=autocommit, **params)


def query(conn: psycopg.Connection, sql: str, params: tuple | dict = ()) -> tuple[list[str], list[tuple]]:
    """Run a SELECT and return (column names, rows)."""
    with conn.cursor() as cur:
        cur.execute(sql, params)
        columns = [d.name for d in cur.description] if cur.description else []
        rows = cur.fetchall() if cur.description else []
    return columns, rows


def describe_error(exc: Exception) -> str:
    """Turn a database error into a short message a user can understand."""
    if isinstance(exc, errors.InsufficientPrivilege):
        detail = str(exc).strip().splitlines()[0]
        return (f"Permission denied by PostgreSQL: {detail}. "
                "Your database role is not allowed to do this.")
    if isinstance(exc, errors.UniqueViolation):
        return f"Duplicate value rejected by a unique constraint: {_first_line(exc)}"
    if isinstance(exc, errors.ForeignKeyViolation):
        return f"Referenced record does not exist: {_first_line(exc)}"
    if isinstance(exc, errors.CheckViolation):
        return f"Value rejected by a data rule (CHECK constraint): {_first_line(exc)}"
    if isinstance(exc, errors.ObjectNotInPrerequisiteState):
        return _first_line(exc)
    if isinstance(exc, errors.OperationalError):
        return ("Cannot reach the database. Check that PostgreSQL is running and that "
                f"the settings in .env are right. ({_first_line(exc)})")
    if isinstance(exc, psycopg.Error):
        return f"Database error: {_first_line(exc)}"
    return str(exc)


def _first_line(exc: Exception) -> str:
    text = str(exc).strip()
    return text.splitlines()[0] if text else exc.__class__.__name__
