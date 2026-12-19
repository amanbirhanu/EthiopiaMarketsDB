"""Performance tests: EXPLAIN ANALYZE before and after adding an index, with identical results."""

import re

import pytest

from scripts import performance_demo


@pytest.fixture(scope="module")
def experiment(db_full):
    return performance_demo.run(db_full, repeats=5)


def test_plans_before_and_after_the_index(experiment, evidence):
    """T-PERF-01 Execution plan before and after adding idx_obs_series_date
    Expected: without the index the planner scans all of price_observation sequentially; with it, it uses idx_obs_series_date (bitmap index scan). The join with market is unaffected: the filtered result is tiny (36 rows), so both plans join it with the same method (observed: Nested Loop with a primary-key index scan on market).
    """
    before, after = experiment["before"]["plan"], experiment["after"]["plan"]
    pick = lambda plan, pattern: [ln.strip() for ln in plan.splitlines() if re.search(pattern, ln)]   # noqa: E731
    joins = lambda plan: re.findall(r"(Nested Loop|Hash Join|Merge Join)", plan)   # noqa: E731
    evidence("BEFORE (no index): " + " | ".join(pick(before, r"Seq Scan on price_observation|Nested Loop|Hash Join|Merge Join|GroupAggregate|HashAggregate|Rows Removed by Filter|Execution Time")[:7])
             + "\nAFTER  (index)   : " + " | ".join(pick(after, r"Bitmap|Nested Loop|Hash Join|Merge Join|HashAggregate|Execution Time")[:7])
             + f"\njoin methods: before={joins(before)} after={joins(after)}")
    assert "Seq Scan on price_observation" in before and "idx_obs_series_date" not in before
    assert "idx_obs_series_date" in after and "Seq Scan on price_observation" not in after
    # a join with market exists in both plans and the planner picked the same method for it
    assert joins(before) and joins(after) and joins(before) == joins(after)
    # the aggregation strategy changes together with the access path (sorted GroupAggregate -> HashAggregate)
    assert "GroupAggregate" in before and "HashAggregate" in after


def test_identical_results_before_and_after(experiment, evidence):
    """T-PERF-02 The query returns identical results before and after the index
    Expected: same number of rows and same SHA-256 of the result; the result also equals the stored report function rpt_large_changes.
    """
    b, a = experiment["fingerprint_before"], experiment["fingerprint_after"]
    evidence(f"rows before={b[1]} after={a[1]}\nSHA-256 before={b[0]}\nSHA-256 after ={a[0]}\n"
             f"equals rpt_large_changes output: {experiment['report_function_matches']}")
    assert b == a and b[1] > 0
    assert experiment["report_function_matches"]


def test_timing_and_cost_comparison(experiment, evidence):
    """T-PERF-03 Cost estimates and actual execution are compared and the sequential scan that remains reasonable is explained
    Expected: buffers read drop with the index; for a query that matches 86 % of the table the planner keeps a sequential scan even though the index exists.
    """
    def buffers(plan):
        return int(re.search(r"Buffers: shared hit=(\d+)", plan).group(1))

    def top_cost(plan):
        return re.search(r"cost=([\d.]+)\.\.([\d.]+)", plan).group(2)
    b, a, w = experiment["before"], experiment["after"], experiment["broad"]
    evidence(f"total estimated cost: before={top_cost(b['plan'])} after={top_cost(a['plan'])}\n"
             f"buffers (8 kB pages) touched: before={buffers(b['plan'])} after={buffers(a['plan'])}\n"
             f"execution time median over {experiment['repeats']} runs: before={b['median_ms']:.2f} ms after={a['median_ms']:.2f} ms "
             f"(timings vary from run to run; the plan and buffer counts are the stable evidence)\n"
             f"broad query with the index present: {'Seq Scan' if 'Seq Scan on price_observation' in w['plan'] else 'index'} chosen; "
             f"table {experiment['table_size']}, index {experiment['index_size']}")
    assert buffers(a["plan"]) < buffers(b["plan"])
    assert "Seq Scan on price_observation" in w["plan"] and "idx_obs_series_date" not in w["plan"]


def test_index_is_restored(experiment, db_full, conns, evidence):
    """T-PERF-04 The experiment leaves the database with the index in place
    Expected: idx_obs_series_date exists after the experiment.
    """
    admin = conns("admin", db_full)
    exists = admin.execute("SELECT to_regclass('public.idx_obs_series_date') IS NOT NULL").fetchone()[0]
    evidence(f"idx_obs_series_date exists: {exists}")
    assert exists
