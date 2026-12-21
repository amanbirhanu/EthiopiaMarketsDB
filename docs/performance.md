# Query performance: EXPLAIN ANALYZE before and after an index

Everything here was produced by `python scripts/performance_demo.py --write` on the real database (`ethiomarket`, 66,125 observations, table 6,448 kB).
The complete plans are saved in `docs/evidence/performance_plans.txt`; tests T-PERF-01..04 repeat the experiment in a private database copy on every test run.
Exact times change from run to run; the **plans, buffer counts and results are the stable evidence**.

## The query

The core of report 3 ("Changes to review"): the monthly price of every market for Maize (white), `100 KG`, Retail, ETB, flag `actual`, January to December 2025,
the previous month's price with `LAG`, a join to `market`, and the 20 % filter. Data and parameters are identical in both runs
(`commodity_id = 67`, `unit = '100 KG'`, `pricetype = 'Retail'`, `currency = 'ETB'`, `priceflag = 'actual'`, `obs_date` in 2025, threshold 20).

The only change between the runs is the index:

```sql
CREATE INDEX idx_obs_series_date ON price_observation
    (commodity_id, unit, pricetype, currency, priceflag, obs_date);   -- 872 kB
```
Its columns are the equality filters of every report first (the series), then the date, which is the range filter. That order lets one index range scan find the rows.

## Before (no index) and after

| | Before | After |
|---|---|---|
| Access path to `price_observation` | **Seq Scan** (reads every row: 65,455 removed by the filter, 670 kept) | **Bitmap Index Scan** on `idx_obs_series_date` + Bitmap Heap Scan (109 heap blocks) |
| Buffers (8 kB pages) touched | 878 (806 for the scan) | 184 (112 for the scan, 3 of them index pages) |
| Estimated total cost | 2839.96 | 809.79 |
| Aggregation | Sort + GroupAggregate | HashAggregate (the rows arrive unsorted, so hashing is cheaper) |
| Join to `market` | Nested Loop, Index Scan on `pk_market` (36 loops) | the same |
| Actual execution time, median of 7 runs | 6.9 ms | 1.5 ms |
| Result | 36 rows | the same 36 rows |
| SHA-256 of the result | `f70d1cdf...3bf7` | `f70d1cdf...3bf7` (**identical**) |

Also verified: the 36 rows equal the output of the stored report function `rpt_large_changes` (T-PERF-02).

## What the important operations are

* **Sequential scan.** Without an index PostgreSQL has no other way to find the 670 matching rows than to read all 66,125 (806 pages) and test each one.
* **Bitmap index scan.** With the index it finds the 670 matching row positions in 3 index pages, builds a bitmap, and visits only the 109 heap pages that hold them
  (a plain Index Scan would jump back and forth between pages; the bitmap sorts the visits by page). It is chosen because about 1 % of the table matches.
* **Join method.** The join to `market` is a *Nested Loop* in both plans: only 36 rows reach the join, and each one probes the primary-key index of `market` (36 loops, 2 buffers each).
  For so few outer rows this is cheaper than building a hash table, so a Hash Join is not used. The index does not change the join; it changes how the input is read.
* **Window function.** `LAG` needs its input sorted by market and month. This sort is on 670 rows (26-51 kB), so it is cheap in both plans.

## Cost estimates against actual execution

* The estimated cost drops from 2839.96 to 809.79 (a factor 3.5); the buffers drop from 878 to 184 (4.8x) and the measured median time from 6.9 ms to 1.5 ms (4.7x).
  The three numbers move in the same direction, so the estimates are a reasonable guide here. They are in *arbitrary cost units*, not milliseconds.
* The planner estimates `rows=1` for the top nodes but the actual result is 36 rows (`actual ... rows=36`). The estimate for the `price_observation` scan, however, is close (554 or 531
  estimated against 670 actual). The window/filter expressions are the part that cannot be estimated well. It does not matter for the choice here, and it is a reminder to
  compare *estimated* rows with *actual* rows when reading a plan.
* All buffers are `shared hit` (already in PostgreSQL's cache), so these timings show CPU work, not disk reads. On a cold cache the sequential scan would be relatively even more expensive.

## An index does not always help

A second query (`SELECT count(*), avg(price) ... WHERE pricetype = 'Retail'`) was run **with the index present**. It still uses a **Seq Scan** (806 buffers, about 14 ms),
because 56,971 of the 66,125 rows (86 %) match: reading nearly the whole table through an index would mean visiting almost every page anyway, plus the index pages, and random page order.
Reading the table once, in order, is cheaper, so the planner is right to ignore the index.
(This is the evidence for "do not claim that an index always makes a query faster"; T-PERF-03 asserts it.)

## Other indexes and why

| Index | Purpose |
|---|---|
| `pk_*`, `uq_obs_natural_key` | created by the constraints; `uq_obs_natural_key` also serves the import's `ON CONFLICT` check |
| `uq_one_open_case_per_observation` (partial unique) | business rule: one open case per observation |
| `idx_case_open_queue` (partial, on open cases) | queue order: High first, then oldest |
| `idx_case_observation` | join from observation to its cases |
| `idx_market_admin` | coverage report by area |
| `idx_obs_series_date` | the experiment above |

A *covering* index (adding `market_id`, `price`, `observation_id` as included columns) could make the scan index-only. It was not added: the table is small, the gain is already large, and a wider
index costs more on every import.

## Reproduce

```bash
python scripts/performance_demo.py            # prints both plans, timings and the result comparison
python scripts/performance_demo.py --write    # also saves docs/evidence/performance_plans.txt
python -m pytest tests/test_performance.py -v
```
The script drops and re-creates `idx_obs_series_date` and always restores it (T-PERF-04).
