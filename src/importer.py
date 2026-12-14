"""Repeatable, validating CSV import for the two WFP files.

What the import guarantees
  * Source IDs, names, units, flags, currency, price type and prices are
    stored exactly as read (nothing is converted or rounded).
  * Blank optional fields (admin areas, coordinates, usdprice) become NULL.
  * Every record is either loaded, recognised as already loaded, or REJECTED
    with a reason that is printed and stored in import_rejection.
  * Both files and the materialized-view refresh run in ONE transaction:
    an error leaves the database exactly as it was.
  * Importing the same snapshot again changes nothing: rows are inserted with
    ON CONFLICT DO NOTHING on the natural key, so existing observations (and
    the review cases that point to them) are preserved.
"""

import csv
import datetime as dt
import hashlib
import io
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path

import psycopg

from . import config

MARKET_COLUMNS = ["market_id", "market", "countryiso3", "admin1", "admin2", "latitude", "longitude"]
PRICE_COLUMNS = ["date", "admin1", "admin2", "market", "market_id", "latitude", "longitude",
                 "category", "commodity", "commodity_id", "unit", "priceflag", "pricetype",
                 "currency", "price", "usdprice"]

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class ImportFailure(Exception):
    """The file cannot be imported at all (wrong header, checksum, encoding...)."""


@dataclass
class Rejection:
    source_row: int
    reason: str
    raw_record: str


@dataclass
class ImportReport:
    source_file: str
    entity: str
    sha256: str
    rows_read: int = 0
    rows_inserted: int = 0
    rows_existing: int = 0
    rejections: list[Rejection] = field(default_factory=list)
    commodities_inserted: int = 0
    batch_id: int | None = None

    @property
    def rows_rejected(self) -> int:
        return len(self.rejections)


# ----------------------------------------------------------------------
# Small parsing helpers.  Each raises ValueError with a readable reason.
# ----------------------------------------------------------------------
def _required_text(value: str | None, name: str) -> str:
    if value is None or value.strip() == "":
        raise ValueError(f"{name} is blank")
    return value                       # kept exactly as in the file


def _optional_text(value: str | None) -> str | None:
    return None if value is None or value.strip() == "" else value


def _integer(value: str | None, name: str) -> int:
    if value is None or not re.fullmatch(r"\d+", value.strip()):
        raise ValueError(f"{name} '{value}' is not a whole number")
    return int(value.strip())


def _decimal(value: str | None, name: str, *, required: bool, minimum=None, maximum=None) -> Decimal | None:
    if value is None or value.strip() == "":
        if required:
            raise ValueError(f"{name} is blank")
        return None                    # optional field -> NULL
    try:
        number = Decimal(value.strip())
    except InvalidOperation:
        raise ValueError(f"{name} '{value}' is not a number") from None
    if not number.is_finite():
        raise ValueError(f"{name} '{value}' is not a finite number")
    if minimum is not None and number < minimum:
        raise ValueError(f"{name} {number} is below the allowed minimum {minimum}")
    if maximum is not None and number > maximum:
        raise ValueError(f"{name} {number} is above the allowed maximum {maximum}")
    return number


def _date(value: str | None) -> dt.date:
    if value is None or not _DATE_RE.match(value.strip()):
        raise ValueError(f"date '{value}' is not in YYYY-MM-DD format")
    try:
        return dt.date.fromisoformat(value.strip())
    except ValueError:
        raise ValueError(f"date '{value}' is not a real calendar date") from None


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def expected_checksums() -> dict[str, str]:
    """Checksums of the course snapshot (data/checksums.sha256)."""
    path = config.DATA_DIR / "checksums.sha256"
    result = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                digest, _, name = line.partition("  ")
                result[name.strip()] = digest.strip()
    return result


def _read_records(path: Path, expected_columns: list[str]):
    """Yield (row_number, raw_text, dict) for each data row; validate the header."""
    try:
        text = Path(path).read_text(encoding="utf-8-sig", newline="")
    except UnicodeDecodeError as exc:
        raise ImportFailure(f"{Path(path).name} is not valid UTF-8 text: {exc}") from None
    reader = csv.DictReader(io.StringIO(text, newline=""))
    header = reader.fieldnames or []
    if set(header) != set(expected_columns) or len(header) != len(expected_columns):
        missing = sorted(set(expected_columns) - set(header))
        extra = sorted(set(header) - set(expected_columns))
        raise ImportFailure(
            f"{Path(path).name}: unexpected columns. Missing: {missing or 'none'}; unexpected: {extra or 'none'}")
    for number, row in enumerate(reader, start=1):
        raw = ",".join("" if row.get(c) is None else row[c] for c in header)
        if None in row or any(v is None for v in row.values()):
            yield number, raw, None           # wrong number of fields
        else:
            yield number, raw, row


# ----------------------------------------------------------------------
# Markets
# ----------------------------------------------------------------------
def import_markets(conn: psycopg.Connection, path: Path, *, verify_checksum: bool = True) -> ImportReport:
    path = Path(path)
    digest = _check_checksum(path, verify_checksum)
    report = ImportReport(source_file=path.name, entity="markets", sha256=digest)

    valid: list[tuple] = []
    seen_ids: dict[int, int] = {}
    for number, raw, row in _read_records(path, MARKET_COLUMNS):
        report.rows_read += 1
        try:
            if row is None:
                raise ValueError("record does not have the expected number of fields")
            market_id = _integer(row["market_id"], "market_id")
            name = _required_text(row["market"], "market")
            country = _required_text(row["countryiso3"], "countryiso3").strip()
            if len(country) != 3:
                raise ValueError(f"countryiso3 '{country}' is not a 3-letter code")
            latitude = _decimal(row["latitude"], "latitude", required=False, minimum=-90, maximum=90)
            longitude = _decimal(row["longitude"], "longitude", required=False, minimum=-180, maximum=180)
            if market_id in seen_ids:
                raise ValueError(f"duplicate market_id {market_id} (first seen in data row {seen_ids[market_id]})")
        except ValueError as exc:
            report.rejections.append(Rejection(number, str(exc), raw))
            continue
        seen_ids[market_id] = number
        valid.append((number, market_id, name, country, _optional_text(row["admin1"]),
                      _optional_text(row["admin2"]), latitude, longitude))

    batch_id = _start_batch(conn, report)
    with conn.cursor() as cur:
        cur.execute("""CREATE TEMP TABLE stg_market (
                         source_row int, market_id int, market_name text, countryiso3 text,
                         admin1 text, admin2 text, latitude numeric, longitude numeric) ON COMMIT DROP""")
        with cur.copy("COPY stg_market FROM STDIN") as copy:
            for record in valid:
                copy.write_row(record)
        cur.execute("""INSERT INTO market (market_id, market_name, countryiso3, admin1, admin2, latitude, longitude)
                       SELECT market_id, market_name, countryiso3, admin1, admin2, latitude, longitude
                       FROM stg_market ORDER BY source_row
                       ON CONFLICT (market_id) DO NOTHING""")
        report.rows_inserted = cur.rowcount
        # Rows whose ID already existed: identical (fine) or different (conflict)?
        cur.execute("""SELECT s.source_row, s.market_id, m.market_name, s.market_name
                       FROM stg_market s JOIN market m USING (market_id)
                       WHERE ROW(m.market_name, m.countryiso3, m.admin1, m.admin2, m.latitude, m.longitude)
                             IS DISTINCT FROM
                             ROW(s.market_name, s.countryiso3, s.admin1, s.admin2, s.latitude, s.longitude)""")
        for source_row, market_id, db_name, file_name in cur.fetchall():
            report.rejections.append(Rejection(
                source_row,
                f"conflicts with existing market {market_id} ('{db_name}'): the file has different values "
                f"('{file_name}'...); the existing row was kept",
                f"market_id={market_id}"))
    conflicts = sum(1 for r in report.rejections if r.reason.startswith("conflicts with existing market"))
    report.rows_existing = len(valid) - report.rows_inserted - conflicts
    _finish_batch(conn, report, batch_id)
    return report


