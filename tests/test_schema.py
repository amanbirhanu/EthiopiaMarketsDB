"""Database design tests: tables, keys, constraints, NULL handling, functional dependencies."""

import datetime as dt
from decimal import Decimal
from itertools import combinations

import psycopg
import pytest
from psycopg import errors

import helpers
from src import config

BASE_TABLES = ["commodity", "import_batch", "import_rejection", "market", "price_observation",
               "review_audit", "review_case"]


def test_tables_created(db_empty, conns, evidence):
    """T-SCH-01 Schema scripts 01-08 create every table, view, materialized view, function and role
    Expected: 7 base tables, 4 views, 1 materialized view, report functions and 3 roles exist in an empty database.
    """
    admin = conns("admin", db_empty)
    tables = [r[0] for r in admin.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema='public' AND table_type='BASE TABLE' ORDER BY 1")]
    views = [r[0] for r in admin.execute(
        "SELECT table_name FROM information_schema.views WHERE table_schema='public' ORDER BY 1")]
    matviews = [r[0] for r in admin.execute("SELECT matviewname FROM pg_matviews WHERE schemaname='public'")]
    functions = [r[0] for r in admin.execute(
        "SELECT proname FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='public' ORDER BY 1")]
    roles = [r[0] for r in admin.execute("SELECT rolname FROM pg_roles WHERE rolname LIKE 'emi\\_%' ORDER BY 1")]
    evidence(f"tables={tables}\nviews={views}\nmaterialized views={matviews}\nfunctions={functions}\nroles={roles}")
    assert tables == BASE_TABLES
    assert views == ["v_audit_history", "v_observation_detail", "v_review_history", "v_review_queue"]
    assert matviews == ["mv_series_monthly_summary"]
    for name in ("rpt_price_history", "rpt_market_comparison", "rpt_cheaper_market_monthly",
                 "rpt_cheaper_market_changes", "rpt_cheaper_market_summary", "rpt_large_changes", "rpt_coverage"):
        assert name in functions
    assert roles == ["emi_analyst", "emi_importer", "emi_reviewer"]


def test_primary_keys_defined(db_empty, conns, evidence):
    """T-SCH-02 Every base table has a primary key
    Expected: 7 primary key constraints, one per base table, all named pk_*.
    """
    admin = conns("admin", db_empty)
    rows = admin.execute("""SELECT conrelid::regclass::text, conname, pg_get_constraintdef(oid)
                            FROM pg_constraint WHERE contype='p' AND connamespace='public'::regnamespace
                            ORDER BY 1""").fetchall()
    evidence("\n".join(f"{t}: {n} {d}" for t, n, d in rows))
    assert [r[0] for r in rows] == BASE_TABLES
    assert all(r[1].startswith("pk_") for r in rows)


def test_primary_key_rejects_duplicate(db_empty, conns, evidence):
    """T-SCH-03 A primary key value cannot be inserted twice
    Expected: the second INSERT of market_id 1 fails with a unique violation on pk_market.
    """
    admin = conns("admin", db_empty)
    admin.execute("INSERT INTO market (market_id, market_name, countryiso3) VALUES (1, 'Alpha', 'ETH')")
    admin.commit()
    with pytest.raises(errors.UniqueViolation) as info:
        admin.execute("INSERT INTO market (market_id, market_name, countryiso3) VALUES (1, 'Beta', 'ETH')")
    admin.rollback()
    evidence(str(info.value).splitlines()[0])
    assert "pk_market" in str(info.value)


def test_foreign_keys_enforced(db_full, conns, evidence):
    """T-SCH-04 Foreign keys reject references to rows that do not exist
    Expected: observation with unknown market/commodity, case on unknown observation and audit for unknown case are all rejected.
    """
    admin = conns("admin", db_full)
    attempts = {
        "fk_obs_market": """INSERT INTO price_observation (origin, obs_date, market_id, commodity_id, unit,
                              priceflag, pricetype, currency, price)
                            VALUES ('TEST', '2025-01-15', 999999, 67, '100 KG', 'actual', 'Retail', 'ETB', 1)""",
        "fk_obs_commodity": """INSERT INTO price_observation (origin, obs_date, market_id, commodity_id, unit,
                              priceflag, pricetype, currency, price)
                            VALUES ('TEST', '2025-01-15', 3075, 999999, '100 KG', 'actual', 'Retail', 'ETB', 1)""",
        "fk_case_observation": """INSERT INTO review_case (observation_id, reason, opened_by)
                                  VALUES (999999999, 'x', 'tester')""",
        "fk_audit_case": """INSERT INTO review_audit (case_id, action, decision, decision_reason, reviewer, db_user, action_at)
                            VALUES (999999, 'RESOLVED', 'Keep', 'x', 'r', 'u', now())""",
    }
    seen = []
    for constraint, statement in attempts.items():
        with pytest.raises(errors.ForeignKeyViolation) as info:
            admin.execute(statement)
        admin.rollback()
        seen.append(f"{constraint}: {str(info.value).splitlines()[0]}")
        assert constraint in str(info.value)
    evidence("\n".join(seen))


def test_unique_natural_key(db_full, conns, evidence):
    """T-SCH-05 The same source observation cannot be stored twice
    Expected: re-inserting an existing WFP observation violates uq_obs_natural_key.
    """
    admin = conns("admin", db_full)
    with pytest.raises(errors.UniqueViolation) as info:
        admin.execute("""INSERT INTO price_observation (origin, batch_id, source_row, obs_date, market_id,
                           commodity_id, unit, priceflag, pricetype, currency, price)
                         SELECT origin, batch_id, 1, obs_date, market_id, commodity_id, unit, priceflag,
                                pricetype, currency, price FROM price_observation
                         WHERE market_id = 3075 AND commodity_id = 67 AND obs_date = '2025-01-15'""")
    admin.rollback()
    evidence(str(info.value).splitlines()[0])
    assert "uq_obs_natural_key" in str(info.value)


CHECK_CASES = [
    ("ck_obs_price", "negative price",
     "INSERT INTO price_observation (origin,obs_date,market_id,commodity_id,unit,priceflag,pricetype,currency,price)"
     " VALUES ('TEST','2025-01-15',3075,67,'100 KG','actual','Retail','ETB',-5)"),
    ("ck_obs_origin", "unknown origin",
     "INSERT INTO price_observation (origin,obs_date,market_id,commodity_id,unit,priceflag,pricetype,currency,price)"
     " VALUES ('FAKE','2025-01-15',3075,67,'100 KG','actual','Retail','ETB',5)"),
    ("ck_obs_text_fields", "currency not 3 letters",
     "INSERT INTO price_observation (origin,obs_date,market_id,commodity_id,unit,priceflag,pricetype,currency,price)"
     " VALUES ('TEST','2025-01-15',3075,67,'100 KG','actual','Retail','BIRR',5)"),
    ("ck_obs_wfp_provenance", "WFP row without import batch",
     "INSERT INTO price_observation (origin,obs_date,market_id,commodity_id,unit,priceflag,pricetype,currency,price)"
     " VALUES ('WFP','2025-01-15',3075,67,'100 KG','actual','Retail','ETB',5)"),
    ("ck_market_latitude", "latitude out of range",
     "INSERT INTO market (market_id, market_name, countryiso3, latitude) VALUES (777777,'Bad','ETH',123)"),
    ("ck_case_priority", "priority Urgent",
     "INSERT INTO review_case (observation_id, reason, priority, opened_by)"
     " SELECT observation_id,'r','Urgent','t' FROM price_observation WHERE origin='WFP' LIMIT 1"),
    ("ck_case_state|ck_case_status", "status Closed (violates two checks; PostgreSQL names the first in name order)",
     "INSERT INTO review_case (observation_id, reason, status, opened_by)"
     " SELECT observation_id,'r','Closed','t' FROM price_observation WHERE origin='WFP' LIMIT 1"),
    ("ck_case_decision", "decision Maybe",
     "INSERT INTO review_case (observation_id, reason, status, decision, decision_reason, resolved_by, resolved_at, opened_by)"
     " SELECT observation_id,'r','Resolved','Maybe','why','me',now(),'t' FROM price_observation WHERE origin='WFP' LIMIT 1"),
    ("ck_case_state", "Resolved case without a decision",
     "INSERT INTO review_case (observation_id, reason, status, opened_by)"
     " SELECT observation_id,'r','Resolved','t' FROM price_observation WHERE origin='WFP' LIMIT 1"),
    ("ck_case_reason_not_blank", "blank reason",
     "INSERT INTO review_case (observation_id, reason, opened_by)"
     " SELECT observation_id,'   ','t' FROM price_observation WHERE origin='WFP' LIMIT 1"),
    ("ck_batch_entity", "unknown import entity",
     "INSERT INTO import_batch (source_file, entity, file_sha256) VALUES ('f','weather','x')"),
]


@pytest.mark.parametrize("constraint,label,statement", CHECK_CASES, ids=[c[0].split("|")[-1] for c in CHECK_CASES])
def test_check_constraints_reject_invalid(db_full, conns, evidence, constraint, label, statement):
    """T-SCH-06 CHECK constraints reject invalid records
    Expected: each invalid row is rejected by the named CHECK constraint.
    """
    admin = conns("admin", db_full)
    with pytest.raises(errors.CheckViolation) as info:
        admin.execute(statement)
    admin.rollback()
    evidence(f"{label}: {str(info.value).splitlines()[0]}")
    assert any(name in str(info.value) for name in constraint.split("|"))


def test_null_handling(db_full, conns, evidence):
    """T-SCH-07 Optional fields accept NULL, required fields do not
    Expected: market 3060 (Bichena) has NULL area and coordinates; NULL price, NULL unit and NULL market name are rejected.
    """
    admin = conns("admin", db_full)
    bichena = admin.execute("SELECT admin1, admin2, latitude, longitude FROM market WHERE market_id = 3060").fetchone()
    evidence(f"market 3060 optional fields = {bichena}")
    assert bichena == (None, None, None, None)
    required = [
        "INSERT INTO price_observation (origin,obs_date,market_id,commodity_id,unit,priceflag,pricetype,currency,price)"
        " VALUES ('TEST','2025-01-15',3075,67,'100 KG','actual','Retail','ETB',NULL)",
        "INSERT INTO price_observation (origin,obs_date,market_id,commodity_id,unit,priceflag,pricetype,currency,price)"
        " VALUES ('TEST','2025-01-15',3075,67,NULL,'actual','Retail','ETB',1)",
        "INSERT INTO market (market_id, market_name, countryiso3) VALUES (778, NULL, 'ETH')",
    ]
    messages = []
    for statement in required:
        with pytest.raises(errors.NotNullViolation) as info:
            admin.execute(statement)
        admin.rollback()
        messages.append(str(info.value).splitlines()[0])
    evidence("\n".join(messages))
    # usdprice is optional: NULL is accepted
    with admin.transaction(force_rollback=True):      # accepted, then undone: leaves no TEST row behind
        admin.execute("""INSERT INTO price_observation (origin,obs_date,market_id,commodity_id,unit,priceflag,pricetype,currency,price,usdprice)
                         VALUES ('TEST','2031-01-15',3075,67,'100 KG','actual','Retail','ETB',1,NULL)""")


def test_snapshot_loaded_exactly(db_full, conns, evidence):
    """T-SCH-08 The database holds exactly the course snapshot
    Expected: 327 markets, 66125 observations (all origin WFP), 96 commodities, no TEST rows.
    """
    admin = conns("admin", db_full)
    counts = {
        "markets": admin.execute("SELECT count(*) FROM market").fetchone()[0],
        "observations": admin.execute("SELECT count(*) FROM price_observation").fetchone()[0],
        "wfp_observations": admin.execute("SELECT count(*) FROM price_observation WHERE origin='WFP'").fetchone()[0],
        "test_observations": admin.execute("SELECT count(*) FROM price_observation WHERE origin='TEST'").fetchone()[0],
        "commodities": admin.execute("SELECT count(*) FROM commodity").fetchone()[0],
    }
    evidence(str(counts))
    assert counts == {"markets": 327, "observations": 66125, "wfp_observations": 66125,
                      "test_observations": 0, "commodities": 96}


def test_group_assignment_ids_match_csv(db_full, conns, evidence):
    """T-SCH-09 The assigned source IDs match the supplied CSV files
    Expected: commodity 67 = Maize (white) in 100 KG, market 3075 = Harar, market 488 = Shashemene (CSV and database agree).
    """
    names = {}
    for _, row in helpers.csv_rows():
        if row["commodity"] == "Maize (white)":
            names["commodity_id"] = row["commodity_id"]
            names["unit"] = row["unit"]
        if row["market"] in ("Harar", "Shashemene"):
            names[row["market"]] = row["market_id"]
    admin = conns("admin", db_full)
    db_names = dict(admin.execute("SELECT market_id, market_name FROM market WHERE market_id IN (3075, 488)").fetchall())
    commodity = admin.execute("SELECT commodity_name FROM commodity WHERE commodity_id = 67").fetchone()[0]
    evidence(f"CSV: {names}; database: markets={db_names}, commodity 67={commodity}")
    assert names == {"commodity_id": "67", "unit": "100 KG", "Harar": "3075", "Shashemene": "488"}
    assert db_names == {3075: "Harar", 488: "Shashemene"} and commodity == "Maize (white)"


# ----------------------------------------------------------------------
# Functional dependencies and attribute closures (docs/normalization.md)
# ----------------------------------------------------------------------
ATTRIBUTES = {"date", "market_id", "market", "admin1", "admin2", "latitude", "longitude", "commodity_id",
              "commodity", "category", "unit", "pricetype", "currency", "priceflag", "price", "usdprice"}
FDS = [
    ({"market_id"}, {"market", "admin1", "admin2", "latitude", "longitude"}),
    ({"commodity_id"}, {"commodity", "category"}),
    ({"date", "market_id", "commodity_id", "unit", "pricetype", "currency", "priceflag"}, {"price", "usdprice"}),
]


def closure(attributes: set, fds) -> set:
    result = set(attributes)
    changed = True
    while changed:
        changed = False
        for left, right in fds:
            if left <= result and not right <= result:
                result |= right
                changed = True
    return result


def test_functional_dependencies_and_keys(db_full, conns, evidence):
    """T-SCH-10 Functional dependencies hold in the data and give the candidate key
    Expected: FDs market_id->market data, commodity_id->name/category and key->price hold in all 66125 rows; closure of the key is every attribute and no proper subset of the key determines all attributes.
    """
    admin = conns("admin", db_full)
    # Check each FD on the real rows (no counter-example = holds in this snapshot)
    violations = {
        "market_id -> market,admin1,admin2,lat,lon": admin.execute("""
            SELECT count(*) FROM (SELECT market_id FROM v_observation_detail GROUP BY market_id
                                  HAVING count(DISTINCT (market_name, admin1, admin2)) > 1) x""").fetchone()[0],
        "commodity_id -> commodity,category": admin.execute("""
            SELECT count(*) FROM (SELECT commodity_id FROM v_observation_detail GROUP BY commodity_id
                                  HAVING count(DISTINCT (commodity_name, category)) > 1) x""").fetchone()[0],
        "key -> price,usdprice": admin.execute("""
            SELECT count(*) FROM (SELECT 1 FROM price_observation GROUP BY obs_date, market_id, commodity_id,
                                  unit, pricetype, currency, priceflag
                                  HAVING count(DISTINCT (price, usdprice)) > 1) x""").fetchone()[0],
    }
    key = FDS[2][0]
    full = closure(key, FDS)
    proper_subsets_that_are_keys = []
    for size in range(1, len(key)):
        for subset in combinations(sorted(key), size):
            if closure(set(subset), FDS) == ATTRIBUTES:
                proper_subsets_that_are_keys.append(subset)
    evidence(f"FD violations (0 = holds): {violations}\n"
             f"closure(key) = {sorted(full)}\nclosure(key) == all attributes: {full == ATTRIBUTES}\n"
             f"proper subsets of the key that are keys: {proper_subsets_that_are_keys}")
    assert all(v == 0 for v in violations.values())
    assert full == ATTRIBUTES
    assert proper_subsets_that_are_keys == []
    assert closure({"market_id"}, FDS) == {"market_id", "market", "admin1", "admin2", "latitude", "longitude"}
    assert closure({"commodity_id"}, FDS) == {"commodity_id", "commodity", "category"}


def test_decomposition_is_lossless(db_full, conns, evidence):
    """T-SCH-11 Joining market, commodity and price_observation gives back every row of the original price file
    Expected: all 66125 rows of wfp_food_prices_eth.csv are reproduced field by field (16 columns) by the natural join of the three tables, and the join returns no extra rows.
    """
    admin = conns("admin", db_full)
    rows = admin.execute("""SELECT o.source_row, o.obs_date, m.admin1, m.admin2, m.market_name, o.market_id, m.latitude, m.longitude,
                                   c.category, c.commodity_name, o.commodity_id, o.unit, o.priceflag, o.pricetype, o.currency,
                                   o.price, o.usdprice
                            FROM price_observation o
                            JOIN market m ON m.market_id = o.market_id
                            JOIN commodity c ON c.commodity_id = o.commodity_id
                            WHERE o.origin = 'WFP'""").fetchall()
    by_row = {r[0]: r for r in rows}

    def num(text):
        return Decimal(text) if text != "" else None

    def text(value):
        return value if value != "" else None

    compared = mismatches = 0
    for number, line in helpers.csv_rows():
        expected = (dt.date.fromisoformat(line["date"]), text(line["admin1"]), text(line["admin2"]), line["market"],
                    int(line["market_id"]), num(line["latitude"]), num(line["longitude"]), line["category"], line["commodity"],
                    int(line["commodity_id"]), line["unit"], line["priceflag"], line["pricetype"], line["currency"],
                    num(line["price"]), num(line["usdprice"]))
        actual = by_row.get(number)
        compared += 1
        if actual is None or tuple(actual[1:]) != expected:
            mismatches += 1
    evidence(f"{compared} CSV rows compared with the 3-table join ({len(rows)} joined rows, 16 columns each); mismatches: {mismatches}")
    assert compared == 66125 and len(rows) == 66125 and mismatches == 0
