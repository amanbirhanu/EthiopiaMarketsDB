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


# ----------------------------------------------------------------------
# Prices
# ----------------------------------------------------------------------
def import_prices(conn: psycopg.Connection, path: Path, *, verify_checksum: bool = True) -> ImportReport:
    path = Path(path)
    digest = _check_checksum(path, verify_checksum)
    report = ImportReport(source_file=path.name, entity="prices", sha256=digest)

    with conn.cursor() as cur:
        cur.execute("SELECT market_id, market_name, admin1, admin2, latitude, longitude FROM market")
        known_markets = {r[0]: r[1:] for r in cur.fetchall()}
        cur.execute("SELECT commodity_id, commodity_name, category FROM commodity")
        known_commodities = {cid: (name, cat) for cid, name, cat in cur.fetchall()}
    new_commodities: dict[int, tuple[str, str]] = {}

    valid: list[tuple] = []
    seen_keys: dict[tuple, int] = {}
    for number, raw, row in _read_records(path, PRICE_COLUMNS):
        report.rows_read += 1
        try:
            if row is None:
                raise ValueError("record does not have the expected number of fields")
            obs_date = _date(row["date"])
            market_id = _integer(row["market_id"], "market_id")
            commodity_id = _integer(row["commodity_id"], "commodity_id")
            market_name = _required_text(row["market"], "market")
            commodity_name = _required_text(row["commodity"], "commodity")
            category = _required_text(row["category"], "category")
            unit = _required_text(row["unit"], "unit")
            priceflag = _required_text(row["priceflag"], "priceflag")
            pricetype = _required_text(row["pricetype"], "pricetype")
            currency = _required_text(row["currency"], "currency").strip()
            if len(currency) != 3:
                raise ValueError(f"currency '{currency}' is not a 3-letter code")
            price = _decimal(row["price"], "price", required=True, minimum=0)
            usdprice = _decimal(row["usdprice"], "usdprice", required=False, minimum=0)
            latitude = _decimal(row["latitude"], "latitude", required=False, minimum=-90, maximum=90)
            longitude = _decimal(row["longitude"], "longitude", required=False, minimum=-180, maximum=180)

            if market_id not in known_markets:
                raise ValueError(f"market_id {market_id} is not in the market directory")
            # The price file repeats the market's name, area and coordinates.  They are stored once,
            # in `market`; here we make sure the repeated values agree, so nothing is lost silently.
            dir_name, dir_admin1, dir_admin2, dir_lat, dir_lon = known_markets[market_id]
            if dir_name != market_name:
                raise ValueError(f"market name '{market_name}' differs from the directory name "
                                 f"'{dir_name}' for market_id {market_id}")
            if (_optional_text(row["admin1"]), _optional_text(row["admin2"]), latitude, longitude) != \
                    (dir_admin1, dir_admin2, dir_lat, dir_lon):
                raise ValueError(f"admin area or coordinates of market {market_id} differ from the market directory")
            expected = known_commodities.get(commodity_id) or new_commodities.get(commodity_id)
            if expected is not None and expected != (commodity_name, category):
                raise ValueError(f"commodity_id {commodity_id} is already '{expected[0]}' / '{expected[1]}', "
                                 f"not '{commodity_name}' / '{category}'")
            key = (market_id, commodity_id, unit, pricetype, currency, priceflag, obs_date)
            if key in seen_keys:
                raise ValueError(f"duplicate of data row {seen_keys[key]} in the same file "
                                 f"(same market, commodity, unit, price type, currency, flag and date)")
        except ValueError as exc:
            report.rejections.append(Rejection(number, str(exc), raw))
            continue
        seen_keys[key] = number
        if commodity_id not in known_commodities:
            new_commodities.setdefault(commodity_id, (commodity_name, category))
        valid.append((number, obs_date, market_id, commodity_id, unit, priceflag, pricetype,
                      currency, price, usdprice))

    batch_id = _start_batch(conn, report)
    with conn.cursor() as cur:
        for commodity_id, (name, category) in sorted(new_commodities.items()):
            cur.execute("""INSERT INTO commodity (commodity_id, commodity_name, category)
                           VALUES (%s, %s, %s) ON CONFLICT (commodity_id) DO NOTHING""",
                        (commodity_id, name, category))
            report.commodities_inserted += cur.rowcount

        cur.execute("""CREATE TEMP TABLE stg_price (
                         source_row int, obs_date date, market_id int, commodity_id int, unit text,
                         priceflag text, pricetype text, currency text, price numeric, usdprice numeric
                       ) ON COMMIT DROP""")
        with cur.copy("COPY stg_price FROM STDIN") as copy:
            for record in valid:
                copy.write_row(record)

        cur.execute("""INSERT INTO price_observation
                         (origin, batch_id, source_row, obs_date, market_id, commodity_id,
                          unit, priceflag, pricetype, currency, price, usdprice)
                       SELECT 'WFP', %s, source_row, obs_date, market_id, commodity_id,
                              unit, priceflag, pricetype, currency, price, usdprice
                       FROM stg_price ORDER BY source_row
                       ON CONFLICT ON CONSTRAINT uq_obs_natural_key DO NOTHING""", (batch_id,))
        report.rows_inserted = cur.rowcount

        # Rows that were not inserted already existed from an EARLIER import
        # (this batch's own rows carry this batch_id).  Same values -> "existing";
        # different values -> conflict, reported and the stored row is kept.
        cur.execute("""SELECT s.source_row, o.observation_id, o.price, s.price, o.usdprice, s.usdprice
                       FROM stg_price s
                       JOIN price_observation o
                         ON  o.origin = 'WFP' AND o.market_id = s.market_id AND o.commodity_id = s.commodity_id
                         AND o.unit = s.unit AND o.pricetype = s.pricetype AND o.currency = s.currency
                         AND o.priceflag = s.priceflag AND o.obs_date = s.obs_date
                       WHERE o.batch_id <> %s
                       ORDER BY s.source_row""", (batch_id,))
        existing_rows = cur.fetchall()
    conflicts = 0
    for source_row, obs_id, db_price, file_price, db_usd, file_usd in existing_rows:
        if db_price != file_price or db_usd != file_usd:
            conflicts += 1
            report.rejections.append(Rejection(
                source_row,
                f"conflicts with existing observation {obs_id}: database price {db_price}, file price "
                f"{file_price}; the existing row was kept",
                f"observation_id={obs_id}"))
    report.rows_existing = len(existing_rows) - conflicts
    _finish_batch(conn, report, batch_id)
    return report


# ----------------------------------------------------------------------
# Batch bookkeeping and the public entry point
# ----------------------------------------------------------------------
def _check_checksum(path: Path, verify: bool) -> str:
    digest = file_sha256(path)
    if verify:
        expected = expected_checksums().get(path.name)
        if expected is not None and expected != digest:
            raise ImportFailure(
                f"{path.name}: SHA-256 {digest} does not match the course snapshot ({expected}). "
                "The supplied snapshot is required for reproducible results.")
    return digest


def _start_batch(conn: psycopg.Connection, report: ImportReport) -> int:
    with conn.cursor() as cur:
        cur.execute("""INSERT INTO import_batch (source_file, entity, file_sha256)
                       VALUES (%s, %s, %s) RETURNING batch_id""",
                    (report.source_file, report.entity, report.sha256))
        report.batch_id = cur.fetchone()[0]
    return report.batch_id


def _finish_batch(conn: psycopg.Connection, report: ImportReport, batch_id: int) -> None:
    with conn.cursor() as cur:
        for rejection in report.rejections:
            cur.execute("""INSERT INTO import_rejection (batch_id, source_row, reason, raw_record)
                           VALUES (%s, %s, %s, %s)""",
                        (batch_id, rejection.source_row, rejection.reason, rejection.raw_record))
        cur.execute("""UPDATE import_batch
                       SET finished_at = now(), rows_read = %s, rows_inserted = %s,
                           rows_existing = %s, rows_rejected = %s
                       WHERE batch_id = %s""",
                    (report.rows_read, report.rows_inserted, report.rows_existing,
                     report.rows_rejected, batch_id))


def run_full_import(conn: psycopg.Connection,
                    markets_path: Path = config.MARKETS_CSV,
                    prices_path: Path = config.PRICES_CSV,
                    *, verify_checksum: bool = True) -> list[ImportReport]:
    """Import markets, then prices, then refresh the materialized view.

    Everything happens in ONE transaction: on any error nothing is kept.
    """
    try:
        reports = [import_markets(conn, markets_path, verify_checksum=verify_checksum),
                   import_prices(conn, prices_path, verify_checksum=verify_checksum)]
        with conn.cursor() as cur:
            cur.execute("SELECT refresh_series_summary()")      # after every successful import
        conn.commit()
        return reports
    except Exception:
        conn.rollback()
        raise


def format_report(report: ImportReport, max_listed: int = 50) -> str:
    """Human-readable import report."""
    lines = [
        f"Import report: {report.source_file}  ({report.entity})",
        f"  SHA-256             : {report.sha256}",
        f"  Rows read           : {report.rows_read}",
        f"  Inserted            : {report.rows_inserted}",
        f"  Already existing    : {report.rows_existing}",
        f"  Rejected            : {report.rows_rejected}",
    ]
    if report.entity == "prices":
        lines.append(f"  New commodities     : {report.commodities_inserted}")
    for rejection in report.rejections[:max_listed]:
        lines.append(f"    - data row {rejection.source_row}: {rejection.reason}")
    if report.rows_rejected > max_listed:
        lines.append(f"    ... {report.rows_rejected - max_listed} more; "
                     f"see table import_rejection (batch_id = {report.batch_id})")
    return "\n".join(lines)
