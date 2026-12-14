"""Configuration: database connection settings.

Credentials are NEVER stored in the repository.  They are read from
environment variables, or from an untracked `.env` file in the project root
(copy `.env.example` to `.env` and fill it in).  Real environment variables
take precedence over `.env`.
"""

import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATABASE_DIR = PROJECT_ROOT / "database"
DATA_DIR = PROJECT_ROOT / "data"

PRICES_CSV = DATA_DIR / "wfp_food_prices_eth.csv"
MARKETS_CSV = DATA_DIR / "wfp_markets_eth.csv"

# The three application roles created by database/08_roles.sql.
ROLES = ("analyst", "reviewer", "importer")
ROLE_USERNAMES = {
    "analyst": "emi_analyst",
    "reviewer": "emi_reviewer",
    "importer": "emi_importer",
}


def load_env_file(path: Path = PROJECT_ROOT / ".env") -> None:
    """Load KEY=VALUE lines from .env into os.environ (without overriding)."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


load_env_file()


def _get(name: str, default: str | None = None) -> str | None:
    return os.environ.get(name, default)


def server_settings() -> dict:
    """Host, port and database name (no credentials)."""
    return {
        "host": _get("EMI_DB_HOST", "localhost"),
        "port": int(_get("EMI_DB_PORT", "5432")),
        "dbname": _get("EMI_DB_NAME", "ethiomarket"),
    }


def role_credentials(role: str) -> dict:
    """Connection keyword arguments for one application role.

    Raises RuntimeError with a clear message when the password is missing.
    """
    if role not in ROLES:
        raise ValueError(f"Unknown role '{role}'. Choose one of: {', '.join(ROLES)}")
    password = _get(f"EMI_{role.upper()}_PASSWORD")
    if not password:
        raise RuntimeError(
            f"EMI_{role.upper()}_PASSWORD is not set. Copy .env.example to .env "
            "and fill in the passwords (see README)."
        )
    settings = server_settings()
    settings["user"] = _get(f"EMI_{role.upper()}_USER", ROLE_USERNAMES[role])
    settings["password"] = password
    return settings


def admin_credentials() -> dict:
    """Administrator account used ONLY by setup_database.py and the tests
    (it must be allowed to create databases and roles, e.g. 'postgres')."""
    password = _get("EMI_ADMIN_PASSWORD")
    if not password:
        raise RuntimeError("EMI_ADMIN_PASSWORD is not set (needed for setup and tests; see README).")
    settings = server_settings()
    settings["user"] = _get("EMI_ADMIN_USER", "postgres")
    settings["password"] = password
    return settings
