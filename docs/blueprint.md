# Project blueprint: requirements, design plan and roadmap

## 1. Requirements and where they are met

| # | Requirement (course brief) | Implementation | Test / evidence |
|---|---|---|---|
| R1 | Assigned series: Maize (white) 67, `100 KG`, Harar 3075 / Shashemene 488, Jan-Dec 2025, Retail, ETB, `actual`, original `price`, source ids | default `Series` in `src/reports.py`, every report function takes these as parameters | T-SCH-09, T-RPT-05, T-GR-01 |
| R2 | Group rule: consecutive months with a change of the cheaper market; both prices needed; ties have no cheaper market; gaps and ties interrupt | `rpt_cheaper_market_monthly/changes/summary` in `database/07_reports.sql` | T-GR-01..08 (E01-E10), mutation checks M2, M3 |
| R3 | Report 1: price history with recursive CTE, missing months shown | `rpt_price_history`, `fn_monthly_series_price` | T-RPT-01/02, T-APP-06 |
| R4 | Report 2: market comparison with `EXCEPT` for excluded months and a matched count | `rpt_market_comparison` | T-RPT-03/04/15, T-GR-08 |
| R5 | Report 3: changes to review with `LAG`, explicit threshold, no comparison across missing months | `rpt_large_changes` | T-RPT-06..08, mutation M1 |
| R6 | Report 4: coverage with `LEFT JOIN`, markets with zero coverage, count per price flag | `rpt_coverage` | T-RPT-09/10 |
| R7 | JOIN, aggregation, subquery, window, recursive CTE, set operation, view, materialized view (refreshed after import) | `database/04_views.sql`, `05_materialized_views.sql`, `07_reports.sql` | T-RPT-12/13/14, T-IMP-12 |
| R8 | Relational algebra for report 2 | `docs/relational_algebra.md` | T-RPT-15 |
| R9 | Repeatable import with `ON CONFLICT`, rejection reasons, review history survives re-import | `src/importer.py` | T-IMP-01..13 |
| R10 | Review workflow: priority, three decisions, one open case per observation, queue order | `src/review.py`, partial unique index | T-REV-01..14 |
| R11 | Audit trigger, atomic resolution, real concurrency test, rollback test | `database/06_triggers.sql`, `FOR UPDATE` | T-TXN-01..09 |
| R12 | Three roles tested with real permissions | `database/08_roles.sql` | T-SEC-01..09 |
| R13 | Credentials outside the repository | `.env` (ignored), `.env.example` (placeholders) | T-SEC-09, T-APP-10 |
| R14 | `EXPLAIN ANALYZE` before and after an index, identical results | `scripts/performance_demo.py` | T-PERF-01..04, `docs/performance.md` |
| R15 | `pg_dump` / `pg_restore` into a second database, counts and review history compared; WAL explained | `scripts/backup_restore.sh`, `crash_recovery_demo.sh` | T-REC-01..06, `docs/evidence/` |
| R16 | Data ethics and later-course technology assessment | `docs/data_ethics.md` | - |
| R17 | Structured tests with results; no invented results | `scripts/run_tests.py` -> `docs/test_results.md` | generated from pytest |
| R18 | README, 3-5 page report, member contributions, presentation guide, acceptance checklist | `README.md`, `reports/final_report.pdf`, `docs/` | page count checked (5) |
| R19 | Verification from an empty database | `docs/acceptance_checklist.md` section B | recorded run |

## 2. Design plan

1. **Investigate the data first** (`docs/dataset_investigation.md`), then derive keys, units and flags from facts, not guesses.
2. **Normalise** into `market`, `commodity`, `price_observation` and keep provenance columns (`batch_id`, `source_row`) so every figure can be traced.
3. **Put rules in the database**: named constraints, one partial unique index, triggers for the audit trail and for protecting source and audit rows. The application adds convenience and messages, not the only protection.
4. **Keep the group rule in SQL** (report 2 family) and compute it only from data; the expected results of the brief are used as validation only.
5. **Least privilege**: three roles with column-level privileges; the application opens a connection with the role it needs.
6. **Test against independent calculations**: expected values come from plain Python on the CSV, never from the SQL under test; deliberate mutations prove the tests can fail.
7. **Reproducibility**: all test databases are built from the schema scripts and the CSV files; results documents are generated.

## 3. Roadmap (order in which the work was done)

| Phase | Work | Result |
|---|---|---|
| 1 | read the brief and both CSV files, verify checksums | dataset facts, 24 qualifying rows, expected ties and changes |
| 2 | install and start PostgreSQL 16, virtual environment | working local cluster |
| 3 | schema, constraints, indexes, views | `database/01-05` |
| 4 | importer, repeatable import, rejection handling | `src/importer.py`, T-IMP |
| 5 | reports, group rule, relational algebra | `database/07`, `src/reports.py`, T-RPT, T-GR |
| 6 | review workflow, triggers, concurrency | `src/review.py`, `database/06`, T-REV, T-TXN |
| 7 | roles and permissions | `database/08`, T-SEC |
| 8 | CLI | `src/main.py`, T-APP |
| 9 | performance, backup, restore, WAL demonstration | scripts, T-PERF, T-REC, evidence |
| 10 | mutation checks, full test run, results document | `docs/test_results.md` |
| 11 | documentation, report, presentation guide, acceptance checklist | `docs/`, `reports/` |
| 12 | final verification from an empty database | `docs/acceptance_checklist.md` |

Defects found by our own tests during the work (kept as evidence that testing is useful): a float parameter that PostgreSQL could not match to the report function signature (fixed with explicit casts);
the missing database `CONNECT` privilege after `pg_restore` (fixed with `grant_database_access()`); a test that blocked for ten minutes because an administrator connection kept a read transaction on the materialized view during `REFRESH` (test connections now autocommit and use a lock timeout);
an audit-trigger check that could not run on an empty audit table (now uses `TRUNCATE`); and a security test that contained a real password (removed, and T-SEC-09 now scans the repository for it).
