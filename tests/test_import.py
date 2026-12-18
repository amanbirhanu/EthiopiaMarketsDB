"""Import tests: valid, duplicate, invalid and missing-optional records; repeat imports;
review history preservation; atomicity; checksum and header checks."""

import hashlib

import pytest

from src import importer, review

MARKET_HEADER = "market_id,market,countryiso3,admin1,admin2,latitude,longitude"
PRICE_HEADER = ("date,admin1,admin2,market,market_id,latitude,longitude,category,commodity,commodity_id,"
                "unit,priceflag,pricetype,currency,price,usdprice")

GOOD_MARKETS = [
    "3075,Harar,ETH,Harari,HARAR/HUNDENE,9.31,42.12",
    "488,Shashemene,ETH,Oromia,E. SHEWA,7.18,38.58",
    "3060,Bichena,ETH,,,,",                      # optional fields blank in the source
]


def price_row(**changes):
    fields = dict(date="2025-01-15", admin1="Harari", admin2="HARAR/HUNDENE", market="Harar", market_id="3075",
                  lat="9.31", lon="42.12", category="cereals and tubers", commodity="Maize (white)",
                  commodity_id="67", unit="100 KG", flag="actual", ptype="Retail", cur="ETB",
                  price="5400", usd="100.5")
    fields.update(changes)
    return ",".join(fields[k] for k in ("date", "admin1", "admin2", "market", "market_id", "lat", "lon", "category",
                                        "commodity", "commodity_id", "unit", "flag", "ptype", "cur", "price", "usd"))


def write_csv(path, header, rows):
    path.write_text("\n".join([header, *rows]) + "\n", encoding="utf-8")
    return path


def load(conn, tmp_path, price_rows, market_rows=GOOD_MARKETS):
    markets = write_csv(tmp_path / "markets_test.csv", MARKET_HEADER, market_rows)
    prices = write_csv(tmp_path / "prices_test.csv", PRICE_HEADER, price_rows)
    m = importer.import_markets(conn, markets)
    p = importer.import_prices(conn, prices)
    conn.commit()
    return m, p


def source_fingerprint(conn):
    rows = conn.execute("""SELECT md5(string_agg(t::text, '|' ORDER BY observation_id))
                           FROM (SELECT * FROM price_observation WHERE origin = 'WFP') t""").fetchone()
    return rows[0]


def test_full_valid_import(make_db, conns, evidence):
    """T-IMP-01 Importing the supplied snapshot into an empty database
    Expected: 327 markets and 66125 observations loaded, 0 rejected, 96 commodities created, SHA-256 checked, materialized view filled.
    """
    name = make_db("empty")
    conn = conns("importer", name)
    reports = importer.run_full_import(conn)
    markets, prices = reports
    admin = conns("admin", name)
    mv = admin.execute("SELECT count(*) FROM mv_series_monthly_summary").fetchone()[0]
    batches = admin.execute("SELECT entity, rows_read, rows_inserted, rows_existing, rows_rejected FROM import_batch ORDER BY batch_id").fetchall()
    evidence(f"{importer.format_report(markets)}\n{importer.format_report(prices)}\n"
             f"import_batch rows: {batches}\nmaterialized view rows: {mv}")
    assert (markets.rows_read, markets.rows_inserted, markets.rows_rejected) == (327, 327, 0)
    assert (prices.rows_read, prices.rows_inserted, prices.rows_rejected) == (66125, 66125, 0)
    assert prices.commodities_inserted == 96
    assert mv > 0
    assert batches == [("markets", 327, 327, 0, 0), ("prices", 66125, 66125, 0, 0)]


def test_second_import_changes_nothing(make_db, conns, evidence):
    """T-IMP-02 A second import of the same snapshot creates no duplicates
    Expected: 0 inserted, 66125 reported as already existing, 0 rejected; row counts and source data unchanged.
    """
    name = make_db("full")
    conn = conns("importer", name)
    admin = conns("admin", name)
    before = (admin.execute("SELECT count(*) FROM price_observation").fetchone()[0], source_fingerprint(admin))
    markets, prices = importer.run_full_import(conn)
    after = (admin.execute("SELECT count(*) FROM price_observation").fetchone()[0], source_fingerprint(admin))
    evidence(f"{importer.format_report(markets)}\n{importer.format_report(prices)}\n"
             f"observations before={before[0]} after={after[0]}; data fingerprint unchanged={before[1] == after[1]}")
    assert (markets.rows_inserted, markets.rows_existing, markets.rows_rejected) == (0, 327, 0)
    assert (prices.rows_inserted, prices.rows_existing, prices.rows_rejected) == (0, 66125, 0)
    assert before == after


def test_second_import_preserves_review_history(make_db, conns, evidence):
    """T-IMP-03 A second import keeps review cases, decisions and audit records
    Expected: cases, decisions and audit rows are byte-identical after re-import; no new audit rows are created.
    """
    name = make_db("full")
    reviewer = conns("reviewer", name)
    admin = conns("admin", name)
    obs = [r[0] for r in admin.execute("""SELECT observation_id FROM price_observation
                                          WHERE market_id = 3075 AND commodity_id = 67 AND obs_date >= '2025-01-01'
                                          ORDER BY obs_date LIMIT 3""")]
    review.open_case(reviewer, obs[0], "Check January price", "High", "Tester")
    open_case = review.open_case(reviewer, obs[1], "Check February price", "Normal", "Tester")
    done = review.open_case(reviewer, obs[2], "Check March price", "Normal", "Tester")
    review.resolve_case(reviewer, done.case_id, "Keep", "Price confirmed", "Tester")

    def history():
        return (admin.execute("SELECT * FROM review_case ORDER BY case_id").fetchall(),
                admin.execute("SELECT * FROM review_audit ORDER BY audit_id").fetchall())
    admin.commit()
    before = history()
    admin.commit()
    importer.run_full_import(conns("importer", name))
    admin.commit()
    after = history()
    evidence(f"cases before={len(before[0])}, after={len(after[0])}; audit before={len(before[1])}, after={len(after[1])}; "
             f"identical={before == after}")
    assert before == after
    assert len(after[0]) == 3 and len(after[1]) == 1


def test_normal_valid_record(make_db, conns, tmp_path, evidence):
    """T-IMP-04 A normal valid record is loaded with all source values preserved
    Expected: 1 row inserted; unit '100 KG', flag 'actual', type 'Retail', currency 'ETB', price 5400 and usdprice 100.5 stored exactly.
    """
    conn = conns("importer", make_db("empty"))
    m, p = load(conn, tmp_path, [price_row()])
    row = conns("admin", conn.info.dbname).execute(
        "SELECT market_id, commodity_id, unit, priceflag, pricetype, currency, price, usdprice, origin, source_row "
        "FROM price_observation").fetchall()
    evidence(f"{importer.format_report(p)}\nstored: {row}")
    assert (p.rows_read, p.rows_inserted, p.rows_rejected) == (1, 1, 0)
    assert row == [(3075, 67, "100 KG", "actual", "Retail", "ETB", 5400, 100.5, "WFP", 1)]


def test_duplicate_record_in_file(make_db, conns, tmp_path, evidence):
    """T-IMP-05 A duplicate record in the file is rejected, not silently dropped
    Expected: second identical key is rejected with a reason naming the first row; exactly one row is stored.
    """
    conn = conns("importer", make_db("empty"))
    _, p = load(conn, tmp_path, [price_row(), price_row(price="9999")])
    admin = conns("admin", conn.info.dbname)
    stored = admin.execute("SELECT price FROM price_observation").fetchall()
    rejected = admin.execute("SELECT source_row, reason FROM import_rejection").fetchall()
    evidence(f"{importer.format_report(p)}\nstored prices: {stored}\nimport_rejection: {rejected}")
    assert (p.rows_read, p.rows_inserted, p.rows_rejected) == (2, 1, 1)
    assert stored == [(5400,)] and "duplicate of data row 1" in rejected[0][1]


INVALID = [
    ("date='2025-13-45'", dict(date="2025-13-45"), "not a real calendar date"),
    ("date format DD/MM/YYYY", dict(date="15/01/2025"), "YYYY-MM-DD"),
    ("price text", dict(price="abc"), "not a number"),
    ("negative price", dict(price="-5"), "below the allowed minimum"),
    ("blank price", dict(price=""), "price is blank"),
    ("blank unit", dict(unit=""), "unit is blank"),
    ("currency 4 letters", dict(cur="BIRR"), "not a 3-letter code"),
    ("unknown market_id", dict(market_id="99999"), "not in the market directory"),
    ("market name differs", dict(market="Harrar"), "differs from the directory name"),
    ("area differs from directory", dict(admin1="Oromia"), "differ from the market directory"),
    ("latitude not a number", dict(lat="north"), "latitude 'north' is not a number"),
    ("commodity_id not a number", dict(commodity_id="six"), "not a whole number"),
]


@pytest.mark.parametrize("label,changes,reason", INVALID, ids=[c[0] for c in INVALID])
def test_invalid_records_rejected(make_db, conns, tmp_path, evidence, label, changes, reason):
    """T-IMP-06 Invalid records are rejected with a stated reason
    Expected: the bad row is rejected (reason stored in import_rejection), the valid row beside it is still loaded.
    """
    conn = conns("importer", make_db("empty"))
    good = price_row(date="2025-02-15")
    _, p = load(conn, tmp_path, [good, price_row(**changes)])
    stored = conns("admin", conn.info.dbname).execute(
        "SELECT source_row, reason, raw_record FROM import_rejection").fetchall()
    evidence(f"{label}: {stored[0][1]}")
    assert (p.rows_read, p.rows_inserted, p.rows_rejected) == (2, 1, 1)
    assert len(stored) == 1 and stored[0][0] == 2 and reason in stored[0][1] and stored[0][2]


def test_wrong_field_count_rejected(make_db, conns, tmp_path, evidence):
    """T-IMP-06b A record with the wrong number of fields is rejected
    Expected: a short record and a long record are both rejected with a clear reason.
    """
    conn = conns("importer", make_db("empty"))
    short = "2025-03-15,Harari,HARAR/HUNDENE,Harar,3075"
    long = price_row(date="2025-04-15") + ",extra,fields"
    _, p = load(conn, tmp_path, [price_row(), short, long])
    reasons = [r.reason for r in p.rejections]
    evidence("\n".join(reasons))
    assert (p.rows_inserted, p.rows_rejected) == (1, 2)
    assert all("expected number of fields" in r for r in reasons)


def test_missing_optional_values_become_null(make_db, conns, tmp_path, evidence):
    """T-IMP-07 Missing optional fields are stored as NULL, not as empty text or 0
    Expected: Bichena has NULL admin1/admin2/latitude/longitude; an observation with blank usdprice has NULL usdprice.
    """
    conn = conns("importer", make_db("empty"))
    _, p = load(conn, tmp_path, [price_row(usd="")])
    admin = conns("admin", conn.info.dbname)
    market = admin.execute("SELECT admin1, admin2, latitude, longitude FROM market WHERE market_id = 3060").fetchone()
    usd = admin.execute("SELECT usdprice FROM price_observation").fetchone()[0]
    evidence(f"market 3060 optional fields={market}; usdprice={usd}")
    assert market == (None, None, None, None) and usd is None
    assert p.rows_inserted == 1


def test_wrong_header_rejected_and_nothing_saved(make_db, conns, tmp_path, evidence):
    """T-IMP-08 A file with the wrong columns cannot be imported
    Expected: ImportFailure naming the missing column; the database stays empty.
    """
    conn = conns("importer", make_db("empty"))
    bad = write_csv(tmp_path / "prices_test.csv", PRICE_HEADER.replace(",price,usdprice", ",cost,usdprice"), [price_row()])
    with pytest.raises(importer.ImportFailure) as info:
        importer.import_prices(conn, bad)
    conn.rollback()
    count = conns("admin", conn.info.dbname).execute("SELECT count(*) FROM price_observation").fetchone()[0]
    evidence(f"{info.value}; observations stored: {count}")
    assert "price" in str(info.value) and count == 0


def test_checksum_mismatch_refused(make_db, conns, tmp_path, evidence):
    """T-IMP-09 A modified copy of the course snapshot is refused
    Expected: ImportFailure explaining the SHA-256 mismatch.
    """
    from src import config
    conn = conns("importer", make_db("empty"))
    tampered = tmp_path / "wfp_markets_eth.csv"        # same file name as the snapshot, different content
    tampered.write_bytes(config.MARKETS_CSV.read_bytes() + b"9999,Fake,ETH,,,,\n")
    with pytest.raises(importer.ImportFailure) as info:
        importer.import_markets(conn, tampered)
    conn.rollback()
    evidence(str(info.value)[:200])
    assert "does not match the course snapshot" in str(info.value)


def test_import_is_atomic(make_db, conns, tmp_path, evidence):
    """T-IMP-10 A failed import leaves no partial data
    Expected: markets are valid but the price file has a bad header; run_full_import raises and the market table is still empty.
    """
    conn = conns("importer", make_db("empty"))
    markets = write_csv(tmp_path / "markets_test.csv", MARKET_HEADER, GOOD_MARKETS)
    prices = write_csv(tmp_path / "prices_test.csv", "date,market", ["2025-01-15,Harar"])
    with pytest.raises(importer.ImportFailure):
        importer.run_full_import(conn, markets, prices)
    admin = conns("admin", conn.info.dbname)
    counts = (admin.execute("SELECT count(*) FROM market").fetchone()[0],
              admin.execute("SELECT count(*) FROM import_batch").fetchone()[0])
    evidence(f"markets stored={counts[0]}, import_batch rows={counts[1]} after the failed import")
    assert counts == (0, 0)


def test_conflicting_reimport_reported(make_db, conns, tmp_path, evidence):
    """T-IMP-11 A re-imported record with a different price is reported and the stored price is kept
    Expected: stored price stays 5400; the changed record is rejected as a conflict with both prices in the reason.
    """
    conn = conns("importer", make_db("empty"))
    load(conn, tmp_path, [price_row()])
    _, p = load(conn, tmp_path, [price_row(price="6000")])
    stored = conns("admin", conn.info.dbname).execute("SELECT price FROM price_observation").fetchall()
    evidence(f"{importer.format_report(p)}\nstored: {stored}")
    assert stored == [(5400,)]
    assert p.rows_inserted == 0 and p.rows_rejected == 1 and "conflicts with existing observation" in p.rejections[0].reason


def test_materialized_view_refreshed_after_import(make_db, conns, tmp_path, evidence):
    """T-IMP-12 The monthly-summary materialized view is refreshed by the import
    Expected: before the import the view is empty; right after it, it holds the summary of the imported rows.
    """
    name = make_db("empty")
    admin = conns("admin", name)
    before = admin.execute("SELECT count(*) FROM mv_series_monthly_summary").fetchone()[0]
    conn = conns("importer", name)
    markets = write_csv(tmp_path / "markets_test.csv", MARKET_HEADER, GOOD_MARKETS)
    prices = write_csv(tmp_path / "prices_test.csv", PRICE_HEADER,
                       [price_row(), price_row(date="2025-02-15", price="5500"),
                        price_row(market="Shashemene", market_id="488", admin1="Oromia", admin2="E. SHEWA",
                                  lat="7.18", lon="38.58", price="4000")])
    importer.run_full_import(conn, markets, prices)
    admin.commit()
    after = admin.execute("""SELECT obs_month, n_observations, n_markets, min_price, max_price
                             FROM mv_series_monthly_summary ORDER BY obs_month""").fetchall()
    evidence(f"rows before import={before}; summary after import={after}")
    assert before == 0
    assert [(str(r[0]), r[1], r[2]) for r in after] == [("2025-01-01", 2, 2), ("2025-02-01", 1, 1)]


def test_every_loaded_row_traceable_to_csv(db_full, conns, evidence):
    """T-IMP-13 Loaded observations keep their provenance (file and row)
    Expected: for 25 sampled observations the stored values equal the CSV row at the stored source_row.
    """
    import helpers
    admin = conns("admin", db_full)
    sample = admin.execute("""SELECT source_row, obs_date, market_id, commodity_id, unit, priceflag, pricetype,
                                     currency, price, usdprice
                              FROM price_observation ORDER BY observation_id
                              OFFSET 1000 LIMIT 1 """).fetchall()
    wanted = {r[0]: r for r in admin.execute("""SELECT source_row, obs_date, market_id, commodity_id, unit, priceflag,
                                                      pricetype, currency, price, usdprice
                                               FROM price_observation WHERE source_row % 2650 = 0""").fetchall()}
    checked = 0
    for number, row in helpers.csv_rows():
        if number in wanted:
            d = wanted[number]
            assert (str(d[1]), str(d[2]), str(d[3]), d[4], d[5], d[6], d[7]) == (
                row["date"], row["market_id"], row["commodity_id"], row["unit"], row["priceflag"],
                row["pricetype"], row["currency"])
            assert d[8] == __import__("decimal").Decimal(row["price"]) and d[9] == __import__("decimal").Decimal(row["usdprice"])
            checked += 1
    evidence(f"{checked} observations compared with their CSV rows; all fields identical")
    assert checked == len(wanted) >= 20
