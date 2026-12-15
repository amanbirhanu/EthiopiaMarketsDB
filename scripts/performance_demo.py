"""EXPLAIN ANALYZE before and after adding an index (docs/performance.md).

Query: the core of report 3 "Changes to review" (monthly price per market, LAG over the previous
month, join to market) for Maize (white), 100 KG, Retail, ETB, flag actual, January-December 2025,
all markets, threshold 20 %.  Data and parameters stay fixed between the two runs.

    python scripts/performance_demo.py                 # prints the evidence
    python scripts/performance_demo.py --write         # also saves docs/evidence/performance_plans.txt

It DROPS and RE-CREATES idx_obs_series_date in the selected database (and always restores it).
Run it on a database you own; the tests run it on a private copy.
"""

import argparse
import hashlib
import re
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from psycopg import sql

from src import config, db

INDEX_NAME = "idx_obs_series_date"
CREATE_INDEX = ("CREATE INDEX idx_obs_series_date ON price_observation "
                "(commodity_id, unit, pricetype, currency, priceflag, obs_date)")

# Fixed parameters of the experiment (bound with sql.Literal: safe, and EXPLAIN cannot take $n parameters)
PARAMS = dict(commodity_id=67, unit="100 KG", pricetype="Retail", currency="ETB", flag="actual",
              first="2025-01-01", end_exclusive="2026-01-01", threshold=20)

REPORT_QUERY = """
WITH monthly AS (
    SELECT o.market_id,
           date_trunc('month', o.obs_date::timestamp)::date AS obs_month,
           min(o.price) AS price
    FROM   price_observation o
    WHERE  o.commodity_id = {commodity_id} AND o.unit = {unit} AND o.pricetype = {pricetype}
      AND  o.currency = {currency} AND o.priceflag = {flag} AND o.origin = 'WFP'
      AND  o.obs_date >= {first} AND o.obs_date < {end_exclusive}
    GROUP BY o.market_id, date_trunc('month', o.obs_date::timestamp)
    HAVING count(*) = 1
), lagged AS (
    SELECT market_id, obs_month, price,
           LAG(obs_month) OVER w AS prev_month, LAG(price) OVER w AS prev_price
    FROM   monthly
    WINDOW w AS (PARTITION BY market_id ORDER BY obs_month)
)
SELECT m.market_name, l.prev_month, l.obs_month, l.prev_price, l.price,
       round(100 * (l.price - l.prev_price) / l.prev_price, 2) AS pct_change
FROM   lagged l JOIN market m ON m.market_id = l.market_id
WHERE  l.prev_month = (l.obs_month - interval '1 month')::date
  AND  l.prev_price > 0
  AND  abs(100 * (l.price - l.prev_price) / l.prev_price) >= {threshold}
ORDER  BY m.market_name, l.obs_month"""

# A query where a sequential scan is the right plan even though the index exists:
# 86 % of the table qualifies, so reading every row once is cheaper than 57,000 index lookups.
BROAD_QUERY = "SELECT count(*), round(avg(price), 2) FROM price_observation WHERE pricetype = 'Retail'"


def render(query: str) -> sql.Composed:
    return sql.SQL(query).format(**{k: sql.Literal(v) for k, v in PARAMS.items()})


def explain(conn, query: sql.Composed | str) -> tuple[str, float]:
    """Return (plan text, execution time in ms) from EXPLAIN (ANALYZE, BUFFERS)."""
    statement = sql.SQL("EXPLAIN (ANALYZE, BUFFERS) ") + (query if isinstance(query, sql.Composed) else sql.SQL(query))
    plan = "\n".join(row[0] for row in conn.execute(statement).fetchall())
    ms = float(re.search(r"Execution Time: ([\d.]+) ms", plan).group(1))
    return plan, ms


def result_fingerprint(conn) -> tuple[str, int]:
    rows = conn.execute(render(REPORT_QUERY)).fetchall()
    text = "\n".join(repr(r) for r in rows)
    return hashlib.sha256(text.encode()).hexdigest(), len(rows)


def index_exists(conn) -> bool:
    return conn.execute("SELECT to_regclass(%s)", (f"public.{INDEX_NAME}",)).fetchone()[0] is not None


def measure(conn, query, repeats: int) -> dict:
    conn.execute("ANALYZE price_observation")
    explain(conn, query)                                   # warm-up run (fills the cache), not reported
    runs = [explain(conn, query) for _ in range(repeats)]
    plan = runs[-1][0]
    times = [t for _, t in runs]
    return {"plan": plan, "times_ms": times, "median_ms": statistics.median(times), "min_ms": min(times)}


def run(dbname: str | None = None, repeats: int = 7) -> dict:
    """Run the whole experiment on one database; the index is restored at the end."""
    with db.connect_admin(dbname, autocommit=True) as conn:
        try:
            conn.execute(f"DROP INDEX IF EXISTS {INDEX_NAME}")
            conn.execute("ANALYZE price_observation")
            fingerprint_before = result_fingerprint(conn)
            before = measure(conn, render(REPORT_QUERY), repeats)

            conn.execute(CREATE_INDEX)
            conn.execute("ANALYZE price_observation")
            fingerprint_after = result_fingerprint(conn)
            after = measure(conn, render(REPORT_QUERY), repeats)

            broad = measure(conn, BROAD_QUERY, repeats)      # index present, still a sequential scan

            function_rows = conn.execute(
                "SELECT market_name, prev_month, curr_month, prev_price, curr_price, pct_change "
                "FROM rpt_large_changes(NULL, 67, '100 KG', 'Retail', 'ETB', ARRAY['actual'], '2025-01-01', '2025-12-01', 20) "
                "ORDER BY market_name, curr_month").fetchall()
            plain_rows = conn.execute(render(REPORT_QUERY)).fetchall()
            sizes = conn.execute("SELECT pg_size_pretty(pg_relation_size('price_observation')), "
                                 "pg_size_pretty(pg_relation_size(%s)), (SELECT count(*) FROM price_observation)",
                                 (INDEX_NAME,)).fetchone()
        finally:
            # Always leave the database with the index in place, even if a step above failed.
            conn.execute(f"DROP INDEX IF EXISTS {INDEX_NAME}")
            conn.execute(CREATE_INDEX)
            conn.execute("ANALYZE price_observation")
    return {"before": before, "after": after, "broad": broad,
            "fingerprint_before": fingerprint_before, "fingerprint_after": fingerprint_after,
            "report_function_matches": [tuple(r) for r in function_rows] == [tuple(r) for r in plain_rows],
            "table_size": sizes[0], "index_size": sizes[1], "rows": sizes[2], "repeats": repeats}


def format_evidence(result: dict) -> str:
    b, a, w = result["before"], result["after"], result["broad"]
    lines = [
        "EXPLAIN (ANALYZE, BUFFERS) comparison - report 3 'Changes to review' core query",
        f"Parameters (fixed): {PARAMS}",
        f"price_observation: {result['rows']} rows, table {result['table_size']}, index {result['index_size']}",
        "",
        "=== BEFORE: no idx_obs_series_date ===", b["plan"], "",
        "=== AFTER: idx_obs_series_date created, ANALYZE run ===", a["plan"], "",
        f"Execution times over {result['repeats']} runs after one warm-up (ms):",
        f"  before: median {b['median_ms']:.3f}  min {b['min_ms']:.3f}  all {[round(t, 3) for t in b['times_ms']]}",
        f"  after : median {a['median_ms']:.3f}  min {a['min_ms']:.3f}  all {[round(t, 3) for t in a['times_ms']]}",
        "",
        f"Result rows before: {result['fingerprint_before'][1]}  after: {result['fingerprint_after'][1]}",
        f"Result SHA-256 before: {result['fingerprint_before'][0]}",
        f"Result SHA-256 after : {result['fingerprint_after'][0]}",
        f"Identical results: {result['fingerprint_before'] == result['fingerprint_after']}",
        f"Same rows as the stored report function rpt_large_changes: {result['report_function_matches']}",
        "",
        "=== Index present, but a sequential scan is still chosen (86 % of the rows qualify) ===",
        w["plan"],
    ]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", default=None, help="database name (default: EMI_DB_NAME)")
    parser.add_argument("--write", action="store_true", help="save the output to docs/evidence/performance_plans.txt")
    args = parser.parse_args()
    text = format_evidence(run(args.db))
    print(text)
    if args.write:
        target = config.PROJECT_ROOT / "docs" / "evidence" / "performance_plans.txt"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text + "\n", encoding="utf-8")
        print(f"\nSaved to {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
