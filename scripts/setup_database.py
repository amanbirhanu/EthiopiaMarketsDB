"""Create the EthioMarket database from nothing: schema, constraints, indexes,
views, triggers, reports and roles (database/01 ... 08), then set the role
passwords from environment variables.

    python scripts/setup_database.py            # create the database and run all SQL
    python scripts/setup_database.py --reset    # drop it first (DESTROYS ALL DATA)
    python scripts/setup_database.py --import   # ... and import the course CSV files

Requires EMI_ADMIN_PASSWORD (and the three role passwords) in the environment
or in .env.  The administrator account must be allowed to create databases
and roles (for example the default 'postgres' user).
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import psycopg
from psycopg import sql

from src import config, db, importer

SQL_FILES = ["01_schema.sql", "02_constraints.sql", "03_indexes.sql", "04_views.sql",
             "05_materialized_views.sql", "06_triggers.sql", "07_reports.sql", "08_roles.sql"]


def create_database(dbname: str, reset: bool = False) -> None:
    with db.connect_admin("postgres", autocommit=True) as conn:
        exists = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (dbname,)).fetchone()
        if exists and reset:
            conn.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(dbname)))
            exists = None
        if not exists:
            conn.execute(sql.SQL("CREATE DATABASE {} ENCODING 'UTF8'").format(sql.Identifier(dbname)))
            print(f"Created database '{dbname}'.")
        else:
            print(f"Database '{dbname}' already exists (use --reset to recreate it).")


def run_sql_files(dbname: str) -> None:
    with db.connect_admin(dbname, autocommit=True) as conn:
        already = conn.execute("SELECT to_regclass('public.price_observation')").fetchone()[0]
        if already:
            print("Schema already present; skipping SQL files (use --reset to rebuild).")
            return
        for name in SQL_FILES:
            text = (config.DATABASE_DIR / name).read_text(encoding="utf-8")
            conn.execute(text)
            print(f"  ran {name}")


def set_role_passwords(dbname: str) -> None:
    """Passwords come from the environment, never from the repository."""
    with db.connect_admin(dbname, autocommit=True) as conn:
        for role in config.ROLES:
            password = config.role_credentials(role)["password"]
            username = config.ROLE_USERNAMES[role]
            conn.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(sql.Identifier(username),
                                                                    sql.Literal(password)))
        print("Role passwords set from environment variables.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--reset", action="store_true", help="drop and recreate the database first")
    parser.add_argument("--import", dest="do_import", action="store_true", help="import the course CSV files")
    args = parser.parse_args()

    dbname = config.server_settings()["dbname"]
    try:
        create_database(dbname, args.reset)
        run_sql_files(dbname)
        set_role_passwords(dbname)
        if args.do_import:
            with db.connect("importer") as conn:
                for report in importer.run_full_import(conn):
                    print(importer.format_report(report))
    except (RuntimeError, psycopg.Error, importer.ImportFailure) as exc:
        print(f"ERROR: {db.describe_error(exc)}", file=sys.stderr)
        return 1
    print("Setup finished.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
