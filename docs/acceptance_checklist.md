# Final acceptance checklist

Legend: **VERIFIED** = checked by an executed test or run, with the evidence named. **NOT VERIFIED** = not executed or not possible in our environment; the team must do it or accept the risk.
Environment of all runs: Linux, PostgreSQL 16.15, Python 3.13, psycopg 3.3, pytest 9. Last full run: 20 December 2026.

## A. Functional requirements

| Item | Status | Evidence |
|---|---|---|
| Assigned series uses source ids 67 / 3075 / 488, unit `100 KG`, Retail, ETB, `actual`, 2025, original `price` | VERIFIED | T-SCH-09, T-RPT-05; `docs/dataset_investigation.md` |
| Group rule result computed from the data: ties May and July, changes Sep->Oct and Nov->Dec | VERIFIED | T-GR-01 (independent CSV calculation), menu 4 output in the clean-copy run |
| Group-rule edge cases E01-E10 (ties, each missing price, no bridging, January vs December) | VERIFIED | T-GR-03 |
| Report 1 price history (recursive CTE, missing months shown) | VERIFIED | T-RPT-01/02, menu 2 with market 490 |
| Report 2 market comparison (`EXCEPT`, matched count) | VERIFIED | T-RPT-03/04, T-RPT-15, T-GR-08 |
| Report 3 changes to review (`LAG`, threshold, consecutive months only) | VERIFIED | T-RPT-06..08, mutation M1 |
| Report 4 coverage (`LEFT JOIN`, zero-coverage markets, per-flag counts) | VERIFIED | T-RPT-09/10 |
| JOIN, aggregation, subquery, window, recursive CTE, set operation, view, materialized view | VERIFIED | T-RPT-14, T-RPT-12/13 |
| Materialized view refreshed after every import | VERIFIED | T-IMP-12 |
| Relational algebra document matches the SQL | VERIFIED (matched months) | T-RPT-15, `docs/relational_algebra.md` |
| Repeatable import: `ON CONFLICT`, rejections with reasons, review history kept | VERIFIED | T-IMP-01..13 |
| Review workflow: priority, decisions, one open case per observation, queue order | VERIFIED | T-REV-01..14, T-APP-07 |
| Audit trigger, atomic resolution, rollback, real concurrent test | VERIFIED | T-TXN-01..09 (two and eight connections, lock wait shown in `pg_stat_activity`) |
| Three roles tested with real permissions | VERIFIED | T-SEC-01..08 |
| No real credentials in the repository; `.env` ignored; `.env.example` placeholders | VERIFIED | T-SEC-09, T-APP-10, scan of all files for the four configured password values: 0 hits outside `.env` |
| `EXPLAIN ANALYZE` before / after an index, identical results | VERIFIED | T-PERF-01..04, `docs/evidence/performance_plans.txt` |
| `pg_dump` / `pg_restore` into a second database, counts and review history equal | VERIFIED | T-REC-01..06, `docs/evidence/backup_restore.txt` (21 checks, all PASS) |
| WAL crash-recovery demonstration | VERIFIED on our own cluster | `docs/evidence/crash_recovery.txt` (log shows automatic recovery and redo; resolution and audit row survived) |
| Normalization: FDs, closure, key, BCNF, lossless, dependency preserving | VERIFIED (FDs hold in the data; lossless join recomputed over all 66,125 rows) | T-SCH-10, T-SCH-11 |
| Data ethics and later-course technology assessment | Written; not testable | `docs/data_ethics.md` |
| Structured test results, nothing invented | VERIFIED | `docs/test_results.md` is generated from pytest: 134 test cases, 134 PASS, 0 FAIL, 0 NOT RUN |
| README (setup, run, tests, backup, roles, attribution, libraries, limitations, contributions) | Written; setup commands executed in the clean-copy run | `README.md` |
| 3-5 page report | VERIFIED | `reports/final_report.pdf`, 5 pages (pdfinfo); pages checked visually |
| Presentation guide with 20 steps and a speaker guide | Written; menu answers and commands tried, **not rehearsed with a timer** | `docs/presentation.md` |

## B. Verification from an empty database (recorded run, 20 December 2026)

Performed in a clean copy of the repository (no `.env`, no `backups/`, no caches), a new virtual environment, the credentials supplied only as environment variables, and a database name that did not exist (`emi_fresh_check`):

| Step | Result |
|---|---|
| `python3 -m venv .venv` and `pip install -r requirements.txt` | psycopg 3.3.10 and pytest installed; no other package needed |
| `sha256sum -c checksums.sha256` in `data/` | both files OK |
| `python scripts/setup_database.py` without `EMI_ADMIN_PASSWORD` | stops with "EMI_ADMIN_PASSWORD is not set" (no traceback, no password shown) |
| `python scripts/setup_database.py --import` | database created, scripts 01-08 run, role passwords set; 327 markets and 66,125 observations inserted, 0 rejected, 96 commodities |
| Menu 4 (group rule) | 12 matched months, 2 equal-price months, 0 missing, **2 detected changes**: 2025-09->2025-10 Shashemene->Harar and 2025-11->2025-12 Harar->Shashemene |
| Menu 1 (second import) | 0 inserted, 327 and 66,125 already existing |
| `bash scripts/backup_restore.sh` | all checks PASS, "BACKUP AND RESTORE VERIFIED" |
| `python scripts/run_tests.py` | 134 passed in 35 s; `docs/test_results.md` regenerated |
| Clean up | the temporary databases were dropped |

## C. Not verified or open (to be handled by the team)

| Item | Why it matters |
|---|---|
| Windows, macOS and other PostgreSQL versions (13, 14, 15, 17) | only Linux with PostgreSQL 16.15 was available. The README says so. |
| Git repository and commit history | no repository was created and **no commits were made**; no history is claimed anywhere. Before submission: `git init`, check with `git status` that `.env`, `backups/` and `.venv/` are **not** listed, commit. |
| Who wrote which part | the implementation and documents were generated with an AI assistant. README section 13 is a responsibility map, not authorship; adjust it to the truth. Every member should run the tests of their area and read the code they present. |
| Names and student ids | copied from the course brief; check them. |
| Course-specific grading details | the brief was followed as given; the instructor's own rubric was not available. |
| Presentation timing | the guide adds up to about 22 minutes if everything is run live; it was not rehearsed. |
| Crash demo on another server | `scripts/crash_recovery_demo.sh` needs control of the server process; it was run only on our own local cluster. It must not be run on a shared server. |
| Evidence files in `docs/evidence/` | they are output of specific runs (ids, timestamps, WAL positions differ on every run). Re-generate them on the machine used for the presentation if exact numbers matter: `python scripts/setup_database.py --reset --import`, `python scripts/demo_workflow.py`, `bash scripts/backup_restore.sh`. |
| Reviewer identity | the typed reviewer name is not authenticated (see Limitations in the README). |
| Concurrency under heavier load | tested with up to eight simultaneous connections on one row, not with a load test. |

## D. Files that must not be submitted or pushed

`.env`, `backups/*.dump`, `.venv/`, `__pycache__/`, `.pytest_cache/`. All are in `.gitignore`.
