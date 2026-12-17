"""Report access: validated inputs -> SQL report functions (bound parameters).

The SQL itself lives in database/07_reports.sql.  This module only
  * validates what the user typed,
  * passes it to PostgreSQL as bound parameters,
  * returns (column names, rows).
"""

import datetime as dt
import re
from dataclasses import dataclass, field
from decimal import Decimal

import psycopg

from . import db

# ----------------------------------------------------------------------
# Our group assignment (Section A, Group 1).  These are INPUT PARAMETERS of
# the reports, not results.  The IDs are WFP source IDs; tests verify that
# they match the supplied CSV files.
# ----------------------------------------------------------------------
GROUP_COMMODITY_ID = 67          # Maize (white)
GROUP_MARKET1_ID = 3075          # Harar
GROUP_MARKET2_ID = 488           # Shashemene
MAX_MONTHS = 600                 # protects the recursive calendar from absurd ranges


@dataclass
class Series:
    """One price series plus the reporting range and the flags that are included."""
    commodity_id: int = GROUP_COMMODITY_ID
    unit: str = "100 KG"
    pricetype: str = "Retail"
    currency: str = "ETB"
    flags: list[str] = field(default_factory=lambda: ["actual"])
    first_month: dt.date = dt.date(2025, 1, 1)
    last_month: dt.date = dt.date(2025, 12, 1)
    origin: str = "WFP"

    def sql_args(self) -> tuple:
        """Parameters in the order the SQL report functions expect them."""
        return (self.commodity_id, self.unit, self.pricetype, self.currency,
                list(self.flags), self.first_month, self.last_month, self.origin)

    def describe(self) -> str:
        return (f"commodity_id {self.commodity_id}, unit '{self.unit}', {self.pricetype}, {self.currency}, "
                f"{self.first_month:%Y-%m} to {self.last_month:%Y-%m}; "
                f"price flags included: {', '.join(self.flags)}")


# ----------------------------------------------------------------------
# Input validation
# ----------------------------------------------------------------------
def parse_month(text: str) -> dt.date:
    """'2025-03' -> date(2025, 3, 1).  Raises ValueError with a friendly message."""
    text = (text or "").strip()
    if not re.fullmatch(r"\d{4}-\d{2}", text):
        raise ValueError(f"'{text}' is not a month. Use YYYY-MM, for example 2025-03.")
    year, month = int(text[:4]), int(text[5:])
    if not 1 <= month <= 12 or not 1900 <= year <= 2100:
        raise ValueError(f"'{text}' is not a valid month (year 1900-2100, month 01-12).")
    return dt.date(year, month, 1)


def validate_series(series: Series) -> None:
    if series.first_month > series.last_month:
        raise ValueError("The first month must not be after the last month.")
    months = (series.last_month.year - series.first_month.year) * 12 + series.last_month.month - series.first_month.month + 1
    if months > MAX_MONTHS:
        raise ValueError(f"The range covers {months} months; the maximum is {MAX_MONTHS}.")
    if not series.flags or any(not f.strip() for f in series.flags):
        raise ValueError("Select at least one price flag.")
    if series.pricetype not in ("Retail", "Wholesale"):
        raise ValueError("Price type must be Retail or Wholesale.")
    if not series.unit.strip() or len(series.currency.strip()) != 3:
        raise ValueError("Unit must not be blank and currency must be a 3-letter code.")


def parse_flags(text: str, default: list[str] | None = None) -> list[str]:
    """'actual, aggregate' -> ['actual', 'aggregate'] (a flag is matched exactly)."""
    parts = [p.strip() for p in (text or "").split(";") if p.strip()]
    if not parts:
        return list(default or ["actual"])
    return parts


def parse_threshold(text: str, default: float = 20.0) -> float:
    text = (text or "").strip()
    if not text:
        return default
    try:
        value = float(text)
    except ValueError:
        raise ValueError(f"'{text}' is not a number.") from None
    if value <= 0 or value > 10000:
        raise ValueError("The threshold must be greater than 0 (percent).")
    return value


# ----------------------------------------------------------------------
# Lookups (markets, commodities, areas, series catalogue)
# ----------------------------------------------------------------------
def find_markets(conn: psycopg.Connection, text: str) -> list[tuple]:
    """Find markets by WFP market_id or by (part of) the name."""
    text = (text or "").strip()
    if not text:
        return []
    if text.isdigit():
        _, rows = db.query(conn, "SELECT market_id, market_name, admin1, admin2 FROM market WHERE market_id = %s",
                           (int(text),))
        return rows
    _, rows = db.query(conn, """SELECT market_id, market_name, admin1, admin2 FROM market
                                WHERE lower(market_name) = lower(%s)
                                   OR market_name ILIKE %s
                                ORDER BY (lower(market_name) = lower(%s)) DESC, market_name""",
                       (text, f"%{text}%", text))
    return rows


def find_commodities(conn: psycopg.Connection, text: str) -> list[tuple]:
    text = (text or "").strip()
    if not text:
        return []
    if text.isdigit():
        _, rows = db.query(conn, "SELECT commodity_id, commodity_name, category FROM commodity WHERE commodity_id = %s",
                           (int(text),))
        return rows
    _, rows = db.query(conn, """SELECT commodity_id, commodity_name, category FROM commodity
                                WHERE commodity_name ILIKE %s ORDER BY commodity_name""", (f"%{text}%",))
    return rows


def list_units(conn: psycopg.Connection, commodity_id: int) -> list[str]:
    _, rows = db.query(conn, """SELECT DISTINCT unit FROM mv_series_monthly_summary
                                WHERE origin = 'WFP' AND commodity_id = %s ORDER BY unit""", (commodity_id,))
    return [r[0] for r in rows]


def list_areas(conn: psycopg.Connection) -> list[tuple]:
    return db.query(conn, """SELECT admin1, count(*) AS markets FROM market
                             WHERE admin1 IS NOT NULL GROUP BY admin1 ORDER BY admin1""")[1]


def series_catalogue(conn: psycopg.Connection, commodity_id: int | None = None):
    """Series and months that exist in the data, from the materialized view."""
    return db.query(conn, """
        SELECT commodity_id, commodity_name, unit, pricetype, currency, priceflag,
               min(obs_month) AS first_month, max(obs_month) AS last_month,
               count(*) AS months, sum(n_observations) AS observations
        FROM mv_series_monthly_summary
        WHERE origin = 'WFP' AND (%s::int IS NULL OR commodity_id = %s::int)
        GROUP BY commodity_id, commodity_name, unit, pricetype, currency, priceflag
        ORDER BY commodity_name, unit, pricetype, priceflag""", (commodity_id, commodity_id))


# ----------------------------------------------------------------------
# The reports
# ----------------------------------------------------------------------
def price_history(conn, market_id: int, series: Series):
    """Report 1: every month of the range for one market, missing months included."""
    validate_series(series)
    return db.query(conn, "SELECT * FROM rpt_price_history(%s, %s, %s, %s, %s, %s::text[], %s, %s, %s)",
                    (market_id, *series.sql_args()))


def market_comparison(conn, market1: int, market2: int, series: Series):
    """Report 2: matched months, difference, cheaper market, EXCEPT list of excluded months."""
    validate_series(series)
    if market1 == market2:
        raise ValueError("Choose two different markets.")
    return db.query(conn, "SELECT * FROM rpt_market_comparison(%s, %s, %s, %s, %s, %s, %s::text[], %s, %s, %s)",
                    (market1, market2, *series.sql_args()))


def cheaper_market_monthly(conn, market1: int, market2: int, series: Series):
    """Group rule step 1: one row per calendar month."""
    validate_series(series)
    return db.query(conn, "SELECT * FROM rpt_cheaper_market_monthly(%s, %s, %s, %s, %s, %s, %s::text[], %s, %s, %s)",
                    (market1, market2, *series.sql_args()))


def cheaper_market_changes(conn, market1: int, market2: int, series: Series):
    """Group rule step 2: consecutive months in which the cheaper market changes."""
    validate_series(series)
    return db.query(conn, "SELECT * FROM rpt_cheaper_market_changes(%s, %s, %s, %s, %s, %s, %s::text[], %s, %s, %s)",
                    (market1, market2, *series.sql_args()))


def cheaper_market_summary(conn, market1: int, market2: int, series: Series):
    """Group rule step 3: counts of matched / equal / missing months and changes."""
    validate_series(series)
    return db.query(conn, "SELECT * FROM rpt_cheaper_market_summary(%s, %s, %s, %s, %s, %s, %s::text[], %s, %s, %s)",
                    (market1, market2, *series.sql_args()))


def large_changes(conn, market_ids: list[int] | None, series: Series, threshold_pct: float = 20.0):
    """Report 3: large month-to-month changes (|%change| >= threshold) at the same market."""
    validate_series(series)
    c, f, u, t, cur, first, last, origin = (series.commodity_id, series.flags, series.unit,
                                            series.pricetype, series.currency, series.first_month,
                                            series.last_month, series.origin)
    # Explicit casts: psycopg sends a Python float as double precision, which PostgreSQL will not
    # implicitly convert to the numeric parameter of the SQL function.
    return db.query(conn, """SELECT * FROM rpt_large_changes(%s::int[], %s::int, %s::text, %s::text, %s::text,
                                                             %s::text[], %s::date, %s::date, %s::numeric, %s::text)""",
                    (market_ids, c, u, t, cur, f, first, last, Decimal(str(threshold_pct)), origin))


def coverage(conn, admin1: str | None, admin2: str | None, series: Series):
    """Report 4: months with a qualifying price per market (zero-coverage markets included)."""
    validate_series(series)
    return db.query(conn, "SELECT * FROM rpt_coverage(%s, %s, %s, %s, %s, %s, %s::text[], %s, %s, %s)",
                    (admin1, admin2, *series.sql_args()))


def observation_details(conn, observation_ids: list[int]):
    """Trace report results back to the source observations (and CSV rows)."""
    ids = sorted({i for i in observation_ids if i is not None})
    if not ids:
        return [], []
    return db.query(conn, """SELECT observation_id, obs_date, market_id, market_name, commodity_name, unit,
                                    pricetype, priceflag, price, currency, source_file, source_row
                             FROM v_observation_detail WHERE observation_id = ANY(%s::bigint[])
                             ORDER BY obs_date, market_name""", (ids,))


def find_observations(conn, market_id: int, month: dt.date, series: Series):
    """List the source observations of one market in one month (all flags), to pick a case target."""
    return db.query(conn, """SELECT observation_id, obs_date, market_name, commodity_name, unit, pricetype,
                                    priceflag, price, currency
                             FROM v_observation_detail
                             WHERE market_id = %s AND commodity_id = %s AND unit = %s AND pricetype = %s
                               AND currency = %s AND origin = %s AND obs_month = %s
                             ORDER BY priceflag""",
                    (market_id, series.commodity_id, series.unit, series.pricetype, series.currency,
                     series.origin, month))
