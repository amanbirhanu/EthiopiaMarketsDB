"""SQL report tests: price history, market comparison (EXCEPT), large changes (LAG), coverage,
views, materialized view and the required SQL techniques."""

import datetime as dt
from decimal import Decimal

import pytest

import helpers
from helpers import HARAR, SHASHEMENE, add_test_prices, clear_test_rows, make_series, ym
from src import reports


@pytest.fixture
def admin(db_full, conns):
    connection = conns("admin", db_full)
    clear_test_rows(connection)
    yield connection
    clear_test_rows(connection)


@pytest.fixture
def analyst(db_full, conns):
    return conns("analyst", db_full)


def test_price_history_includes_missing_months(admin, analyst, evidence):
    """T-RPT-01 Price history shows every month of the range, with missing months as MISSING
    Expected: 6 rows for Jan-Jun; March and May have NULL price (not 0) and availability 'Missing'; the other months show their price.
    """
    add_test_prices(admin, HARAR, {(2025, 1): 100, (2025, 2): 110, (2025, 4): 120, (2025, 6): 130})
    _, rows = reports.price_history(analyst, HARAR, make_series((2025, 1), (2025, 6)))
    table = [(r[0].strftime("%Y-%m"), r[5], r[8]) for r in rows]
    evidence("\n".join(f"{m}  price={p}  {a}" for m, p, a in table))
    assert [t[0] for t in table] == ["2025-01", "2025-02", "2025-03", "2025-04", "2025-05", "2025-06"]
    assert [t[2] for t in table] == ["Available", "Available", "Missing", "Available", "Missing", "Available"]
    assert table[2][1] is None and table[4][1] is None            # missing is NULL, never 0
    assert [t[1] for t in table if t[1] is not None] == [100, 110, 120, 130]


def test_price_history_recursive_calendar(admin, analyst, evidence):
    """T-RPT-02 The recursive calendar covers the whole range, across years and for partial-month dates
    Expected: 2024-11..2025-02 gives 4 months; a single month gives 1; 2025-01-20..2025-03-05 gives Jan, Feb, Mar.
    """
    def months(first, last):
        _, rows = reports.price_history(analyst, HARAR,
                                        reports.Series(first_month=first, last_month=last, origin="TEST"))
        return [r[0].strftime("%Y-%m") for r in rows]
    across = months(dt.date(2024, 11, 1), dt.date(2025, 2, 1))
    single = months(dt.date(2025, 5, 1), dt.date(2025, 5, 1))
    # dates in the middle of a month: the calendar still starts and ends on whole months
    _, mid = reports.price_history(analyst, HARAR, reports.Series(
        first_month=dt.date(2025, 1, 20), last_month=dt.date(2025, 3, 5), origin="TEST"))
    partial = [r[0].strftime("%Y-%m") for r in mid]
    evidence(f"across years: {across}\nsingle month: {single}\npartial-month dates: {partial}")
    assert across == ["2024-11", "2024-12", "2025-01", "2025-02"]
    assert single == ["2025-05"]
    assert partial == ["2025-01", "2025-02", "2025-03"]


def test_market_comparison_real_data(analyst, evidence):
    """T-RPT-03 Market comparison returns the matched months with price difference and cheaper market
    Expected: 12 matched months; every difference equals (Harar price - Shashemene price) from the CSV; no excluded months; equal months have no cheaper market.
    """
    csv = helpers.snapshot_series()
    _, rows = reports.market_comparison(analyst, HARAR, SHASHEMENE, reports.Series())
    lines = []
    for month, row_type, p1, p2, diff, cheaper, detail, matched, o1, o2 in rows:
        h, s = csv[HARAR][ym(month)][0], csv[SHASHEMENE][ym(month)][0]
        assert row_type == "MATCHED" and (p1, p2) == (h, s) and diff == h - s
        assert cheaper == ("Harar" if h < s else "Shashemene" if s < h else None)
        assert matched == 12
        lines.append(f"{month:%Y-%m} {p1} {p2} diff={diff} cheaper={cheaper} {detail}")
    evidence("\n".join(lines))
    assert len(rows) == 12


def test_except_lists_excluded_months(admin, analyst, evidence):
    """T-RPT-04 EXCEPT lists the months that are not matched, with the reason
    Expected: matched = Feb, Mar; excluded = Jan (market 2 missing), Apr (market 1 missing), May (both), Jun (market 2 missing); matched count 2.
    """
    add_test_prices(admin, HARAR, {(2025, 1): 100, (2025, 2): 110, (2025, 3): 120, (2025, 6): 130})
    add_test_prices(admin, SHASHEMENE, {(2025, 2): 90, (2025, 3): 125, (2025, 4): 95})
    _, rows = reports.market_comparison(analyst, HARAR, SHASHEMENE, make_series((2025, 1), (2025, 6)))
    got = [(r[0].strftime("%Y-%m"), r[1], r[6], r[7]) for r in rows]
    evidence("\n".join(map(str, got)))
    assert got == [("2025-01", "EXCLUDED", "MISSING_MARKET2", 2), ("2025-02", "MATCHED", "MARKET2_CHEAPER", 2),
                   ("2025-03", "MATCHED", "MARKET1_CHEAPER", 2), ("2025-04", "EXCLUDED", "MISSING_MARKET1", 2),
                   ("2025-05", "EXCLUDED", "MISSING_BOTH", 2), ("2025-06", "EXCLUDED", "MISSING_MARKET2", 2)]
    matched = {r[0].strftime("%Y-%m"): r[4] for r in rows if r[1] == "MATCHED"}
    assert matched == {"2025-02": 20, "2025-03": -5}               # market 1 minus market 2


def test_reports_use_consistent_filters(admin, analyst, evidence):
    """T-RPT-05 Only observations of the selected series, flag and currency are used
    Expected: extreme noise rows (Wholesale, unit KG, flag aggregate, currency USD) change neither the comparison nor the history.
    """
    clean = {(2025, 1): 100, (2025, 2): 110}
    add_test_prices(admin, HARAR, clean)
    add_test_prices(admin, SHASHEMENE, {(2025, 1): 90, (2025, 2): 95})
    series = make_series((2025, 1), (2025, 2))
    before = reports.market_comparison(analyst, HARAR, SHASHEMENE, series)[1]
    noise = {(2025, 1): 1, (2025, 2): 99999}
    for kwargs in ({"pricetype": "Wholesale"}, {"unit": "KG"}, {"flag": "aggregate"}, {"currency": "USD"}):
        for market in (HARAR, SHASHEMENE):
            add_test_prices(admin, market, noise, **kwargs)
    add_test_prices(admin, HARAR, noise, commodity_id=136)            # another commodity (Maize (yellow))
    after = reports.market_comparison(analyst, HARAR, SHASHEMENE, series)[1]
    history = reports.price_history(analyst, HARAR, series)[1]
    evidence(f"comparison identical with 10 noise rows added: {before == after}; history prices: {[r[5] for r in history]}")
    assert [r[:7] for r in before] == [r[:7] for r in after]
    assert [r[5] for r in history] == [100, 110]


def test_large_change_detection(admin, analyst, evidence):
    """T-RPT-06 Large changes are detected between consecutive months only
    Expected: 20 % threshold flags Jan>Feb +30 %, Feb>Mar -23.08 %, Jun>Jul -50 %; Mar>Apr (+5 %) is below the threshold and Apr>Jun (+281 %) is NOT compared because May is missing.
    """
    add_test_prices(admin, HARAR, {(2025, 1): 100, (2025, 2): 130, (2025, 3): 100, (2025, 4): 105,
                                   (2025, 6): 400, (2025, 7): 200})
    _, rows = reports.large_changes(analyst, [HARAR], make_series((2025, 1), (2025, 7)), 20)
    got = [(r[2].strftime("%Y-%m"), r[3].strftime("%Y-%m"), r[4], r[5], r[6], r[7], r[8], r[9]) for r in rows]
    evidence("\n".join(f"{g[0]} -> {g[1]}: {g[2]} -> {g[3]}  abs={g[4]}  pct={g[5]} %  {g[6]}  threshold={g[7]} %" for g in got))
    assert got == [("2025-01", "2025-02", 100, 130, 30, Decimal("30.00"), "Increase", 20),
                   ("2025-02", "2025-03", 130, 100, -30, Decimal("-23.08"), "Decrease", 20),
                   ("2025-06", "2025-07", 400, 200, -200, Decimal("-50.00"), "Decrease", 20)]
    assert all(g[0] != "2025-04" for g in got)                       # nothing computed across the missing May


def test_threshold_is_inclusive(admin, analyst, evidence):
    """T-RPT-07 A change exactly at the threshold is reported; a smaller one is not
    Expected: 100 -> 120 (exactly 20 %) is reported at threshold 20; 100 -> 119.99 is not; at threshold 10 both are.
    """
    add_test_prices(admin, HARAR, {(2025, 1): 100, (2025, 2): 120, (2025, 4): 100, (2025, 5): Decimal("119.99")})
    series = make_series((2025, 1), (2025, 5))
    at20 = [(r[2].month, r[3].month) for r in reports.large_changes(analyst, [HARAR], series, 20)[1]]
    at10 = [(r[2].month, r[3].month) for r in reports.large_changes(analyst, [HARAR], series, 10)[1]]
    evidence(f"threshold 20 -> {at20}; threshold 10 -> {at10}")
    assert at20 == [(1, 2)] and at10 == [(1, 2), (4, 5)]


def test_large_changes_never_cross_markets(admin, analyst, evidence):
    """T-RPT-08 LAG is partitioned by market: the last month of one market is never compared with the first of another
    Expected: Harar only has January and Shashemene only February (prices 100 and 300): no change is reported for all markets.
    """
    add_test_prices(admin, HARAR, {(2025, 1): 100})
    add_test_prices(admin, SHASHEMENE, {(2025, 2): 300})
    _, rows = reports.large_changes(analyst, None, make_series((2025, 1), (2025, 2)), 20)
    evidence(f"changes reported: {len(rows)}")
    assert rows == []


def test_coverage_includes_zero_coverage_markets(analyst, conns, db_full, evidence):
    """T-RPT-09 Coverage lists every market of the area, including markets with no qualifying month
    Expected: all Somali-region markets of the directory appear; markets without maize prices show 0 months; Harar shows 12 of 12.
    """
    admin = conns("admin", db_full)
    directory = admin.execute("SELECT count(*) FROM market WHERE admin1 = 'Somali'").fetchone()[0]
    _, rows = reports.coverage(analyst, "Somali", None, reports.Series())
    markets = {r[0] for r in rows}
    zero = sorted({r[1] for r in rows if r[5] == 0})
    harar = reports.coverage(analyst, "Harari", None, reports.Series())[1]
    evidence(f"markets in the directory (Somali)={directory}; markets in report={len(markets)}; markets with 0 months={len(zero)} "
             f"e.g. {zero[:4]}\nHarari area: {[(r[1], r[4], f'{r[5]} of {r[6]}') for r in harar]}")
    assert len(markets) == directory > 50
    assert len(zero) > 0 and len(rows) == directory           # one row per market (one flag)
    assert [(r[1], r[5], r[6]) for r in harar] == [("Harar", 12, 12)]


def test_coverage_counts_each_flag(admin, analyst, evidence):
    """T-RPT-10 With several flags selected, coverage gives a count for each flag
    Expected: actual 3 months, aggregate 2 months, any selected flag 4 distinct months (Mar has both flags).
    """
    add_test_prices(admin, HARAR, {(2025, 1): 100, (2025, 2): 100, (2025, 3): 100})
    add_test_prices(admin, HARAR, {(2025, 3): 101, (2025, 4): 101}, flag="aggregate")
    series = make_series((2025, 1), (2025, 12), flags=("actual", "aggregate"))
    _, rows = reports.coverage(analyst, "Harari", None, series)
    got = [(r[4], r[5]) for r in rows]
    evidence("\n".join(f"{r[1]} | {r[4]} | {r[5]} of {r[6]} months" for r in rows))
    assert dict(got) == {"(any selected flag)": 4, "actual": 3, "aggregate": 2} and len(got) == 3


def test_observation_view_traces_to_csv(db_full, conns, evidence):
    """T-RPT-11 Every result observation can be traced to its CSV row
    Expected: the 24 qualifying observations have source_file 'wfp_food_prices_eth.csv' and a source_row whose CSV line has the same date, market and price.
    """
    admin = conns("admin", db_full)
    rows = admin.execute("""SELECT observation_id, obs_date, market_id, price, source_file, source_row
                            FROM v_observation_detail
                            WHERE commodity_id = 67 AND unit = '100 KG' AND pricetype = 'Retail' AND currency = 'ETB'
                              AND priceflag = 'actual' AND market_id IN (3075, 488)
                              AND obs_date BETWEEN '2025-01-01' AND '2025-12-31' ORDER BY obs_date, market_id""").fetchall()
    csv_by_row = {n: r for n, r in helpers.csv_rows()}
    for _, date, market_id, price, source_file, source_row in rows:
        line = csv_by_row[source_row]
        assert source_file == "wfp_food_prices_eth.csv"
        assert (line["date"], line["market_id"], Decimal(line["price"])) == (str(date), str(market_id), price)
    evidence(f"{len(rows)} observations traced, e.g. observation {rows[0][0]} = CSV row {rows[0][5]} "
             f"({csv_by_row[rows[0][5]]['date']}, {csv_by_row[rows[0][5]]['market']}, {csv_by_row[rows[0][5]]['price']})")
    assert len(rows) == 24


def test_materialized_view_summaries_are_correct(db_full, conns, evidence):
    """T-RPT-12 The materialized view holds the right monthly summary
    Expected: it equals a fresh GROUP BY over the observations in both directions (no row differs); Maize (white) Jun 2025 matches an independent CSV calculation.
    """
    admin = conns("admin", db_full)
    direct = """SELECT o.origin, o.commodity_id, c.commodity_name, o.unit, o.pricetype, o.currency, o.priceflag,
                       date_trunc('month', o.obs_date::timestamp)::date, count(*), count(DISTINCT o.market_id),
                       min(o.price), max(o.price), round(avg(o.price), 2)
                FROM price_observation o JOIN commodity c USING (commodity_id)
                GROUP BY 1,2,3,4,5,6,7,8"""
    only_view = admin.execute(f"SELECT * FROM mv_series_monthly_summary EXCEPT ({direct})").fetchall()
    only_direct = admin.execute(f"({direct}) EXCEPT SELECT * FROM mv_series_monthly_summary").fetchall()
    row = admin.execute("""SELECT n_observations, n_markets, min_price, max_price, avg_price FROM mv_series_monthly_summary
                           WHERE commodity_id = 67 AND unit = '100 KG' AND pricetype = 'Retail' AND currency = 'ETB'
                             AND priceflag = 'actual' AND obs_month = '2025-06-01'""").fetchone()
    prices = [Decimal(r["price"]) for _, r in helpers.csv_rows()
              if r["commodity_id"] == "67" and r["unit"] == "100 KG" and r["pricetype"] == "Retail"
              and r["currency"] == "ETB" and r["priceflag"] == "actual" and r["date"].startswith("2025-06")]
    expected_row = (len(prices), min(prices), max(prices), round(sum(prices) / len(prices), 2))
    evidence(f"rows only in view={len(only_view)}, rows only in direct query={len(only_direct)}\n"
             f"Maize (white) 2025-06: view={row}, independent CSV calculation={expected_row}")
    assert only_view == [] and only_direct == []
    assert (row[0], row[2], row[3], row[4]) == expected_row
    assert row[1] == row[0]                      # one observation per market and month


def test_materialized_view_refresh(admin, conns, db_full, evidence):
    """T-RPT-13 The materialized view is stale until refreshed, then shows new data
    Expected: a TEST observation is absent from the view before refresh_series_summary() and present afterwards.
    """
    add_test_prices(admin, HARAR, {(2025, 1): 100})
    count = "SELECT count(*) FROM mv_series_monthly_summary WHERE origin = 'TEST'"
    before = admin.execute(count).fetchone()[0]
    importer = conns("importer", db_full)
    importer.execute("SELECT refresh_series_summary()")
    importer.commit()
    after = admin.execute(count).fetchone()[0]
    evidence(f"TEST rows in view: before refresh={before}, after refresh={after}")
    assert (before, after) == (0, 1)
    clear_test_rows(admin)
    importer.execute("SELECT refresh_series_summary()")
    importer.commit()
    assert admin.execute(count).fetchone()[0] == 0


def test_required_sql_techniques_present(db_full, conns, evidence):
    """T-RPT-14 The reports use the required SQL techniques
    Expected: recursive CTE, window function (LAG), set operation (EXCEPT), subquery, joins (incl. LEFT JOIN), aggregation, a view and a materialized view all exist in the stored reports.
    """
    admin = conns("admin", db_full)
    def source(name):
        return admin.execute("SELECT prosrc FROM pg_proc WHERE proname = %s", (name,)).fetchone()[0]
    found = {
        "recursive CTE (rpt_price_history)": "WITH RECURSIVE" in source("rpt_price_history"),
        "window function LAG (rpt_large_changes)": "LAG(" in source("rpt_large_changes"),
        "window function LAG (rpt_cheaper_market_changes)": "LAG(" in source("rpt_cheaper_market_changes"),
        "set operation EXCEPT (rpt_market_comparison)": "EXCEPT" in source("rpt_market_comparison"),
        "subquery (rpt_market_comparison)": "EXISTS (SELECT" in source("rpt_market_comparison"),
        "JOIN (rpt_market_comparison)": " JOIN " in source("rpt_market_comparison"),
        "LEFT JOIN (rpt_coverage)": "LEFT JOIN" in source("rpt_coverage"),
        "aggregation GROUP BY (fn_monthly_series_price)": "GROUP BY" in source("fn_monthly_series_price"),
        "COUNT(DISTINCT) (rpt_coverage)": "count(DISTINCT" in source("rpt_coverage"),
        "view": admin.execute("SELECT count(*) FROM pg_views WHERE schemaname='public'").fetchone()[0] == 4,
        "materialized view": admin.execute("SELECT count(*) FROM pg_matviews WHERE schemaname='public'").fetchone()[0] == 1,
    }
    evidence("\n".join(f"{k}: {'yes' if v else 'NO'}" for k, v in found.items()))
    assert all(found.values()), [k for k, v in found.items() if not v]


def test_relational_algebra_matches_sql(db_full, conns, analyst, evidence):
    """T-RPT-15 The relational-algebra form of the comparison gives the same matched months as the report
    Expected: pi(month, p1, p2)(sigma_Harar(O) JOIN_month sigma_Shashemene(O)) returns the same 12 rows as rpt_market_comparison.
    """
    admin = conns("admin", db_full)
    # selection (WHERE), projection (SELECT list), join on the month (JOIN ... ON), as in docs/relational_algebra.md
    ra = admin.execute("""
        SELECT a.obs_date, a.price AS p1, b.price AS p2
        FROM   (SELECT * FROM price_observation WHERE market_id = 3075 AND commodity_id = 67 AND unit = '100 KG'
                  AND pricetype = 'Retail' AND currency = 'ETB' AND priceflag = 'actual' AND origin = 'WFP'
                  AND obs_date >= '2025-01-01' AND obs_date < '2026-01-01') a
        JOIN   (SELECT * FROM price_observation WHERE market_id = 488 AND commodity_id = 67 AND unit = '100 KG'
                  AND pricetype = 'Retail' AND currency = 'ETB' AND priceflag = 'actual' AND origin = 'WFP'
                  AND obs_date >= '2025-01-01' AND obs_date < '2026-01-01') b
          ON   date_trunc('month', a.obs_date::timestamp) = date_trunc('month', b.obs_date::timestamp)""").fetchall()
    _, report = reports.market_comparison(analyst, HARAR, SHASHEMENE, reports.Series())
    ra_set = {(d.month, p1, p2) for d, p1, p2 in ra}
    report_set = {(r[0].month, r[2], r[3]) for r in report if r[1] == "MATCHED"}
    evidence(f"relational algebra query rows={len(ra)}, report matched rows={len(report_set)}, identical={ra_set == report_set}")
    assert ra_set == report_set and len(ra_set) == 12
