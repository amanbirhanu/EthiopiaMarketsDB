"""Group rule (Section A, Group 1): consecutive months in which the cheaper market changes.

Every expected value is computed INDEPENDENTLY of the SQL (see helpers.py), from the CSV file or
from the scenario data, and the ten edge cases required by the project are checked explicitly.
"""

import pytest

import helpers
from helpers import (HARAR, SHASHEMENE, add_test_prices, changes_as_tuples, clear_test_rows,
                     expected_changes, expected_counts, expected_monthly, run_rule, ym)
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


def m(month, year=2025):
    return (year, month)


# ----------------------------------------------------------------------
# The assigned data
# ----------------------------------------------------------------------
def test_real_data_matches_independent_calculation(analyst, evidence):
    """T-GR-01 Group rule on the real Maize (white) 100 KG data equals an independent calculation from the CSV
    Expected: 24 qualifying observations (12 per market); ties in May and July; changes Sep>Oct (Shashemene>Harar) and Nov>Dec (Harar>Shashemene); 12 matched, 2 equal, 0 missing, 2 changes.
    """
    csv = helpers.snapshot_series()
    harar = {k: v[0] for k, v in csv[HARAR].items()}
    shash = {k: v[0] for k, v in csv[SHASHEMENE].items()}
    assert len(harar) == len(shash) == 12                         # 24 qualifying observations

    series = reports.Series()
    _, monthly = reports.cheaper_market_monthly(analyst, HARAR, SHASHEMENE, series)
    _, changes = reports.cheaper_market_changes(analyst, HARAR, SHASHEMENE, series)
    _, summary = reports.cheaper_market_summary(analyst, HARAR, SHASHEMENE, series)
    analyst.rollback()

    first, last = m(1), m(12)
    assert [(ym(r[0]), r[6], r[5]) for r in monthly] == expected_monthly(first, last, harar, shash)
    assert changes_as_tuples(changes) == expected_changes(first, last, harar, shash)
    counts = expected_counts(first, last, harar, shash)
    s = summary[0]
    assert (s[1], s[3], s[4], s[6]) == (counts["matched"], counts["equal"], counts["missing"], counts["changes"])

    # Reference from the project brief (a validation expectation, not an application input)
    ties = [ym(r[0]) for r in monthly if r[6] == "EQUAL"]
    assert ties == [m(5), m(7)]
    assert changes_as_tuples(changes) == [(m(9), m(10), "Shashemene", "Harar"), (m(11), m(12), "Harar", "Shashemene")]
    evidence("month   Harar  Shashemene  cheaper      status\n" + "\n".join(
        f"{r[0]:%Y-%m}  {r[1]:>5}  {r[2]:>9}   {r[5] or '(none)':<11}  {r[6]}" for r in monthly)
        + "\nchanges: " + "; ".join(f"{r[0]:%Y-%m} -> {r[1]:%Y-%m} {r[4]} -> {r[5]}" for r in changes)
        + f"\nsummary: matched={s[1]} equal={s[3]} missing={s[4]} changes={s[6]} flags={s[7]}")


def test_real_data_is_traceable(analyst, db_full, conns, evidence):
    """T-GR-02 Every detected change can be traced to its source observations and CSV rows
    Expected: each change row names 4 observation ids; their stored prices equal the prices shown and their CSV rows match.
    """
    csv = helpers.snapshot_series()
    by_row = {n: r for n, r in helpers.csv_rows()}
    admin = conns("admin", db_full)
    _, changes = reports.cheaper_market_changes(analyst, HARAR, SHASHEMENE, reports.Series())
    analyst.rollback()
    lines = []
    for r in changes:
        prev_m, curr_m = r[0], r[1]
        shown = {r[10]: r[6], r[11]: r[7], r[12]: r[8], r[13]: r[9]}   # observation id -> price shown
        for obs_id, price in shown.items():
            stored = admin.execute("SELECT price, source_row, market_id, obs_date FROM price_observation WHERE observation_id = %s",
                                   (obs_id,)).fetchone()
            assert stored[0] == price
            line = by_row[stored[1]]
            assert (line["date"], line["market_id"], line["price"]) == (str(stored[3]), str(stored[2]), str(price)) or \
                   (line["date"], line["market_id"]) == (str(stored[3]), str(stored[2]))
            assert csv[stored[2]][ym(stored[3])][1] == stored[1]       # same CSV row number as the independent reader
            lines.append(f"{stored[3]:%Y-%m} market {stored[2]} price {price} = obs {obs_id} = CSV row {stored[1]}")
    evidence("\n".join(lines))
    assert len(lines) == 8


# ----------------------------------------------------------------------
# The ten required edge cases (TEST rows; expected results written out AND computed independently)
# ----------------------------------------------------------------------
def H(*values):       # helper to read scenarios: {month: price}
    return {m(i + 1): v for i, v in enumerate(values) if v is not None}


SCENARIOS = {
    "E01 normal change Harar -> Shashemene": dict(
        harar=H(4000, 5000), shash=H(4500, 4500), first=m(1), last=m(2),
        changes=[(m(1), m(2), "Harar", "Shashemene")]),
    "E02 normal change Shashemene -> Harar": dict(
        harar=H(5000, 4000), shash=H(4500, 4500), first=m(1), last=m(2),
        changes=[(m(1), m(2), "Shashemene", "Harar")]),
    "E03 equal prices in the current month": dict(
        harar=H(4000, 4500), shash=H(4500, 4500), first=m(1), last=m(2), changes=[]),
    "E04 equal prices in the previous month": dict(
        harar=H(4500, 5000), shash=H(4500, 4500), first=m(1), last=m(2), changes=[]),
    "E05 missing Harar price (no bridge Jan>Mar)": dict(
        harar=H(4000, None, 5000), shash=H(4500, 4500, 4500), first=m(1), last=m(3), changes=[]),
    "E06 missing Shashemene price (no bridge Jan>Mar)": dict(
        harar=H(4000, 4000, 5000), shash=H(4500, None, 4500), first=m(1), last=m(3), changes=[]),
    "E07 both prices missing (no bridge Jan>Mar)": dict(
        harar=H(4000, None, 5000), shash=H(4500, None, 4500), first=m(1), last=m(3), changes=[]),
    "E08 an additional missing month between two changes": dict(
        harar=H(4000, 5000, None, 4000, 5000), shash=H(4500, 4500, None, 4500, 4500), first=m(1), last=m(5),
        changes=[(m(1), m(2), "Harar", "Shashemene"), (m(4), m(5), "Harar", "Shashemene")]),
    "E09 a tie between two changes": dict(
        harar=H(4000, 5000, 4500, 4000, 5000), shash=H(4500, 4500, 4500, 4500, 4500), first=m(1), last=m(5),
        changes=[(m(1), m(2), "Harar", "Shashemene"), (m(4), m(5), "Harar", "Shashemene")]),
    "E10a January has no preceding month in the range": dict(
        harar={(2024, 12): 4000, m(1): 5000, m(2): 5000}, shash={(2024, 12): 4500, m(1): 4500, m(2): 4500},
        first=m(1), last=m(3), changes=[]),
    "E10b the same data starting in December would report the change": dict(
        harar={(2024, 12): 4000, m(1): 5000, m(2): 5000}, shash={(2024, 12): 4500, m(1): 4500, m(2): 4500},
        first=(2024, 12), last=m(3), changes=[((2024, 12), m(1), "Harar", "Shashemene")]),
}


@pytest.mark.parametrize("name", list(SCENARIOS), ids=[n.split(" ")[0] for n in SCENARIOS])
def test_edge_cases(name, admin, analyst, evidence):
    """T-GR-03 Required edge cases of the group rule (E01-E10)
    Expected: SQL reports exactly the listed changes; this equals the independent calculation; a tie or missing month is never bridged.
    """
    s = SCENARIOS[name]
    add_test_prices(admin, HARAR, s["harar"])
    add_test_prices(admin, SHASHEMENE, s["shash"])
    monthly, changes, summary = run_rule(analyst, s["first"], s["last"])

    got = changes_as_tuples(changes)
    independent = expected_changes(s["first"], s["last"], s["harar"], s["shash"])
    assert got == s["changes"], f"SQL gave {got}, scenario expects {s['changes']}"
    assert got == independent
    assert [(ym(r[0]), r[6], r[5]) for r in monthly] == expected_monthly(s["first"], s["last"], s["harar"], s["shash"])
    counts = expected_counts(s["first"], s["last"], s["harar"], s["shash"])
    assert (summary[1], summary[3], summary[4], summary[6]) == (counts["matched"], counts["equal"], counts["missing"], counts["changes"])
    evidence(name + "\n" + "\n".join(f"{r[0]:%Y-%m} H={r[1]} S={r[2]} -> {r[6]} cheaper={r[5]}" for r in monthly)
             + f"\nchanges reported: {[(f'{c[0]:%Y-%m}', f'{c[1]:%Y-%m}', c[4], c[5]) for c in changes] or 'none'}")


# ----------------------------------------------------------------------
# More rules from the assignment text
# ----------------------------------------------------------------------
def test_equal_and_missing_are_different_states(admin, analyst, evidence):
    """T-GR-04 A tie and a missing price both give no cheaper market but stay distinguishable
    Expected: February is EQUAL with difference 0; March is MISSING_MARKET2 with difference NULL (not 0); both have no cheaper market.
    """
    add_test_prices(admin, HARAR, H(4000, 4500, 4800))
    add_test_prices(admin, SHASHEMENE, H(4500, 4500, None))
    monthly, _, summary = run_rule(analyst, m(1), m(3))
    feb, mar = monthly[1], monthly[2]
    evidence(f"Feb: status={feb[6]} difference={feb[3]} cheaper={feb[5]}\nMar: status={mar[6]} "
             f"difference={mar[3]} cheaper={mar[5]} shashemene price={mar[2]}\nsummary equal={summary[3]} missing={summary[4]}")
    assert (feb[6], feb[3], feb[5]) == ("EQUAL", 0, None)
    assert (mar[6], mar[3], mar[5], mar[2]) == ("MISSING_MARKET2", None, None, None)
    assert (summary[3], summary[4]) == (1, 1)


def test_only_selected_flags_are_used(admin, analyst, evidence):
    """T-GR-05 Only the selected price flag is included
    Expected: with flag 'actual', an 'aggregate' price in February is ignored, so February is MISSING_MARKET1 and no change is reported through it.
    """
    add_test_prices(admin, HARAR, H(4000, None, 5000))
    add_test_prices(admin, HARAR, {m(2): 3000}, flag="aggregate")
    add_test_prices(admin, SHASHEMENE, H(4500, 4500, 4500))
    monthly, changes, _ = run_rule(analyst, m(1), m(3))
    evidence(f"February status = {monthly[1][6]}; changes = {len(changes)}")
    assert monthly[1][6] == "MISSING_MARKET1" and changes == []


def test_ambiguous_month_is_not_compared(admin, analyst, evidence):
    """T-GR-06 Two qualifying observations in one month make that month ambiguous, never compared
    Expected: with flags 'actual' + 'actual,aggregate' February has two Harar prices: status AMBIGUOUS, no change reported; with flag 'actual' only, the Jan>Feb change appears.
    """
    add_test_prices(admin, HARAR, H(4000, 5000, 4000))
    add_test_prices(admin, HARAR, {m(2): 5100}, flag="actual,aggregate")
    add_test_prices(admin, SHASHEMENE, H(4500, 4500, 4500))
    both_monthly, both_changes, both_summary = run_rule(analyst, m(1), m(3), flags=("actual", "actual,aggregate"))
    one_monthly, one_changes, _ = run_rule(analyst, m(1), m(3), flags=("actual",))
    evidence(f"both flags: Feb status={both_monthly[1][6]}, changes={len(both_changes)}, ambiguous months={both_summary[5]}\n"
             f"flag actual only: Feb status={one_monthly[1][6]}, changes={[(c[4], c[5]) for c in one_changes]}")
    assert both_monthly[1][6] == "AMBIGUOUS" and both_changes == [] and both_summary[5] == 1
    assert changes_as_tuples(one_changes)[0][2:] == ("Harar", "Shashemene")


def test_range_limits_the_comparison(admin, analyst, evidence):
    """T-GR-07 Months outside the selected range are never used
    Expected: December 2024 (data exists) is not compared with January 2025 when the range starts in January; the report has no row for December 2024.
    """
    add_test_prices(admin, HARAR, {(2024, 12): 4000, m(1): 5000})
    add_test_prices(admin, SHASHEMENE, {(2024, 12): 4500, m(1): 4500})
    monthly, changes, summary = run_rule(analyst, m(1), m(1))
    evidence(f"rows={[(f'{r[0]:%Y-%m}', r[6]) for r in monthly]}, changes={len(changes)}, months in range={summary[0]}")
    assert [ym(r[0]) for r in monthly] == [m(1)] and changes == [] and summary[0] == 1


def test_group_rule_inside_market_comparison_report(analyst, evidence):
    """T-GR-08 The group rule is integrated in report 2: the comparison report agrees with it
    Expected: months where report 2 shows a cheaper market, the rule's monthly step shows the same market; equal months have none.
    """
    _, comparison = reports.market_comparison(analyst, HARAR, SHASHEMENE, reports.Series())
    _, monthly = reports.cheaper_market_monthly(analyst, HARAR, SHASHEMENE, reports.Series())
    analyst.rollback()
    left = {(r[0], r[5]) for r in comparison}
    right = {(r[0], r[5]) for r in monthly}
    evidence(f"{len(left)} month/cheaper-market pairs identical: {left == right}")
    assert left == right
