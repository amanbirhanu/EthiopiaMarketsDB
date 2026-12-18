"""Helpers shared by the tests, including INDEPENDENT calculations.

The 'expected' values of the group-rule tests are computed here in plain Python
from the CSV file or from the scenario dictionaries, with logic that is
deliberately different from the SQL (a list of consecutive calendar months
instead of LAG and date arithmetic).
"""

import csv
import datetime as dt
from decimal import Decimal

from src import config, reports

HARAR, SHASHEMENE, MAIZE_WHITE = 3075, 488, 67
UNIT, PRICETYPE, CURRENCY = "100 KG", "Retail", "ETB"


# ----------------------------------------------------------------------
# Reading the source CSV directly (no database, no pandas)
# ----------------------------------------------------------------------
def csv_rows(path=config.PRICES_CSV):
    with open(path, newline="", encoding="utf-8") as handle:
        for number, row in enumerate(csv.DictReader(handle), start=1):
            yield number, row


def snapshot_series(market_ids=(HARAR, SHASHEMENE), commodity_id=MAIZE_WHITE, unit=UNIT,
                    pricetype=PRICETYPE, currency=CURRENCY, flag="actual", year="2025"):
    """{market_id: {(year, month): (price, csv_row_number)}} for the qualifying CSV rows."""
    wanted = {str(m) for m in market_ids}
    result: dict[int, dict] = {int(m): {} for m in wanted}
    for number, row in csv_rows():
        if (row["market_id"] in wanted and row["commodity_id"] == str(commodity_id) and row["unit"] == unit
                and row["pricetype"] == pricetype and row["currency"] == currency
                and row["priceflag"] == flag and row["date"].startswith(year)):
            key = (int(row["date"][:4]), int(row["date"][5:7]))
            assert key not in result[int(row["market_id"])], "duplicate month in the snapshot"
            result[int(row["market_id"])][key] = (Decimal(row["price"]), number)
    return result


# ----------------------------------------------------------------------
# Independent expected results for the group rule
# ----------------------------------------------------------------------
def month_list(first, last):
    """[(2025, 1), (2025, 2), ...] from first to last, inclusive."""
    months, (y, m) = [], first
    while (y, m) <= last:
        months.append((y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return months


def expected_monthly(first, last, harar: dict, shash: dict):
    """[(month, status, cheaper)] using plain if/else on the two price dictionaries."""
    out = []
    for month in month_list(first, last):
        h, s = harar.get(month), shash.get(month)
        if h is None and s is None:
            out.append((month, "MISSING_BOTH", None))
        elif h is None:
            out.append((month, "MISSING_MARKET1", None))
        elif s is None:
            out.append((month, "MISSING_MARKET2", None))
        elif h == s:
            out.append((month, "EQUAL", None))
        else:
            out.append((month, "COMPARED", "Harar" if h < s else "Shashemene"))
    return out


def expected_changes(first, last, harar: dict, shash: dict):
    """[(prev_month, curr_month, prev_cheaper, curr_cheaper)].

    Walks pairs of neighbours in the list of calendar months, so a pair is by construction
    exactly one month apart; the pair counts only if BOTH months are COMPARED (prices at both
    markets, no tie) and the cheaper market differs.
    """
    monthly = expected_monthly(first, last, harar, shash)
    changes = []
    for (m1, st1, c1), (m2, st2, c2) in zip(monthly, monthly[1:]):
        if st1 == "COMPARED" and st2 == "COMPARED" and c1 != c2:
            changes.append((m1, m2, c1, c2))
    return changes


def expected_counts(first, last, harar, shash):
    monthly = expected_monthly(first, last, harar, shash)
    return {
        "matched": sum(1 for _, st, _ in monthly if st in ("COMPARED", "EQUAL")),
        "equal": sum(1 for _, st, _ in monthly if st == "EQUAL"),
        "missing": sum(1 for _, st, _ in monthly if st.startswith("MISSING")),
        "changes": len(expected_changes(first, last, harar, shash)),
    }


def ym(value: dt.date):
    return (value.year, value.month)


# ----------------------------------------------------------------------
# TEST rows (origin = 'TEST'; never present in the real database)
# ----------------------------------------------------------------------
def clear_test_rows(admin):
    admin.execute("DELETE FROM price_observation WHERE origin = 'TEST'")
    admin.commit()


def add_test_prices(admin, market_id, prices: dict, *, flag="actual", unit=UNIT, pricetype=PRICETYPE,
                    currency=CURRENCY, commodity_id=MAIZE_WHITE, day=15):
    """prices = {(year, month): price}.  Returns {(year, month): observation_id}."""
    ids = {}
    with admin.cursor() as cur:
        for (year, month), price in sorted(prices.items()):
            if price is None:
                continue
            cur.execute("""INSERT INTO price_observation
                             (origin, obs_date, market_id, commodity_id, unit, priceflag, pricetype, currency, price)
                           VALUES ('TEST', %s, %s, %s, %s, %s, %s, %s, %s) RETURNING observation_id""",
                        (dt.date(year, month, day), market_id, commodity_id, unit, flag, pricetype,
                         currency, Decimal(str(price))))
            ids[(year, month)] = cur.fetchone()[0]
    admin.commit()
    return ids


def make_series(first, last, flags=("actual",)):
    return reports.Series(first_month=dt.date(*first, 1), last_month=dt.date(*last, 1),
                          flags=list(flags), origin="TEST")


def run_rule(analyst, first, last, flags=("actual",)):
    """Run the three group-rule SQL reports on TEST rows; return (monthly, changes, summary)."""
    series = make_series(first, last, flags)
    _, monthly = reports.cheaper_market_monthly(analyst, HARAR, SHASHEMENE, series)
    _, changes = reports.cheaper_market_changes(analyst, HARAR, SHASHEMENE, series)
    _, summary = reports.cheaper_market_summary(analyst, HARAR, SHASHEMENE, series)
    analyst.rollback()
    return monthly, changes, summary[0]


def changes_as_tuples(changes):
    """SQL change rows -> [(prev_month, curr_month, prev_cheaper, curr_cheaper)] like expected_changes."""
    return [(ym(r[0]), ym(r[1]), r[4], r[5]) for r in changes]
