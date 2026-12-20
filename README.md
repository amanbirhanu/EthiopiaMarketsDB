# EthioMarket Insight

A PostgreSQL database and Python command-line application for monitoring Ethiopian food prices from the World Food Programme (WFP) price data.
It imports the WFP CSV files, produces four price reports (including our group's cheaper-market rule), and runs a small, audited review workflow for doubtful prices.

* **University / course:** Shaggar Institute of Technology, Department of Artificial Intelligence, **CS2030 Database Systems**, Fall 2026. Instructor: Hana L. Goshu.
* **Section A, Group 1**
* **Members:** Ahlam Abate Mohammed (SIT-ST-2029-00078), Amanuel Gizachew (SIT-ST-2029-00124), Beki Damtew Gudure (SIT-ST-2029-00218),
  Saron Fiseha Tadesse (SIT-ST-2029-00179), Suud Abrar Gelan (SIT-ST-2029-00090), Amanuel Birhanu Hadgu (SIT-ST-2029-00145)

## Our assignment

| | |
|---|---|
| Commodity | Maize (white), WFP `commodity_id` **67**, unit `100 KG` |
| Markets | Harar (`market_id` **3075**) and Shashemene (**488**) |
| Period | January to December 2025 |
| Series | price type Retail, currency ETB, price flag `actual`, the original `price` column (no USD value, no unit conversion) |
| Group rule | *Find consecutive months in which the cheaper market changes. Require both prices in each month. A month with equal prices has no cheaper market.* |
| **Result** (computed from the data, not hard-coded) | 12 matched months, **2 equal-price months (May, July)**, no missing month, **2 changes: Sep→Oct 2025 (Shashemene→Harar) and Nov→Dec 2025 (Harar→Shashemene)** |

## 1. Features and reports

| Menu | Feature | SQL techniques |
|---|---|---|
| 1 | Import and validate the CSV files (repeatable) | `ON CONFLICT DO NOTHING`, staging table, rejection table, checksums, one transaction |
| 2 | **Report 1 - Price history**, every month of the range, missing months shown as `MISSING` | recursive CTE (calendar), `LEFT JOIN` |
| 3 | **Report 2 - Market comparison**: matched months with price difference and cheaper market, excluded months, matched count | `JOIN`, `EXCEPT`, scalar and correlated subqueries, window count |
| 4 | **Group rule** (part of report 2): monthly comparison, detected changes, summary, trace to source rows | recursive CTE, `LEFT JOIN`, `LAG` |
| 5 | **Report 4 - Coverage**: months with a qualifying price per market and flag, markets with zero coverage included | `LEFT JOIN`, `COUNT(DISTINCT ...)`, aggregation |
| 6 | **Report 3 - Changes to review**: month-to-month price changes above a threshold (default 20 %), consecutive months only | `LAG` window function, explicit threshold |
| 7 / 8 / 9 | Open a review case, show the queue (High first, then oldest), resolve a case (Keep / Follow up / Insufficient evidence) | partial unique index, `SELECT ... FOR UPDATE`, trigger |
| 10 / 11 | Audit history (written by a trigger), case status and decisions | views |
| (database) | views `v_*`, materialized view `mv_series_monthly_summary` refreshed after every import | `CREATE VIEW`, `CREATE MATERIALIZED VIEW` |

Every report can show the **source observations** behind its numbers (observation id, CSV file and CSV row).
The relational-algebra form of report 2 and the group rule is in `docs/relational_algebra.md`.

## 2. Technologies

PostgreSQL 16 (database, SQL, PL/pgSQL triggers) - Python 3 (psycopg 3 driver, standard library only otherwise) - pytest - `pg_dump` / `pg_restore` / `psql` - Mermaid (diagram source).

## 3. Prerequisites

* **PostgreSQL 16** server and client tools (`psql`, `pg_dump`, `pg_restore`). Developed and tested with **PostgreSQL 16.15**; versions 14 and 15 should work (nothing 16-specific is used) but were **not tested**.
* **Python 3.10 or newer** (tested with 3.13.18).
* A PostgreSQL account that may create databases and roles (the default superuser `postgres` is fine for a course machine).
* About 100 MB of disk space (the database is 23 MB, plus test copies).

### PostgreSQL installation

* Ubuntu / Debian: `sudo apt install postgresql postgresql-client`, then `sudo -u postgres psql -c "ALTER USER postgres PASSWORD 'choose-a-password'"`.
* macOS: `brew install postgresql@16 && brew services start postgresql@16` (then set a password for your administrator role).
* Windows: use the installer from https://www.postgresql.org/download/windows/ (it asks for the `postgres` password; keep the port, usually 5432, and add the `bin` folder to `PATH`).

Check: `psql --version` and `pg_isready`.

## 4. Setup from an empty database (copy and paste)

```bash
# 1. Python environment and dependencies
python3 -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt      # psycopg[binary] and pytest

# 2. Credentials (never committed: .env is in .gitignore)
cp .env.example .env                 # Windows: copy .env.example .env
#    edit .env: host, port, administrator password, and a password for each of the three application roles

# 3. Create the database, run all schema scripts, create the roles and import the CSV files
python scripts/setup_database.py --import
#    add --reset to DROP AND RECREATE the database (destroys all data in it)

# 4. Start the application
python -m src.main
```

What step 3 does, in the order of the numbered requirements:

* **Database creation** - `CREATE DATABASE ethiomarket` (name from `EMI_DB_NAME`).
* **Environment variable configuration** - `src/config.py` reads real environment variables first and the untracked `.env` file second. The passwords are only ever in `.env` or the environment.
* **Schema execution** - runs `database/01_schema.sql` ... `08_roles.sql` in order:

  | File | Content |
  |---|---|
  | `01_schema.sql` | tables, primary keys, NOT NULL, DEFAULT |
  | `02_constraints.sql` | foreign keys, UNIQUE, CHECK (all named), the partial unique index (one open case per observation) |
  | `03_indexes.sql` | performance indexes |
  | `04_views.sql` | views |
  | `05_materialized_views.sql` | monthly summary and `refresh_series_summary()` |
  | `06_triggers.sql` | audit trigger, review-case guard, append-only and source-data protection |
  | `07_reports.sql` | report functions and the group rule |
  | `08_roles.sql` | the three roles and their privileges (the course template named reports and roles the other way round; the content is the same) |

  Then it sets the role passwords from `.env`.
* **CSV import** (`--import`, or `python scripts/import_data.py` later) - checks the SHA-256 of both files, loads 327 markets and 66,125 observations, prints a report with counts of inserted / already existing / rejected rows, and refreshes the materialized view.
  Expected output: `Inserted: 327` and `Inserted: 66125`, `Rejected: 0`, `New commodities: 96`. Running it again prints `Inserted: 0`, `Already existing: 66125`.

If `.env` is missing a password the program says which variable is missing and does not start; no password is ever printed.

## 5. Using the application

```
python -m src.main
```
A numbered menu appears (items 1-11, 0 = exit). Press Enter at a prompt to accept the default in square brackets; the defaults are our group assignment
(Harar, Shashemene, Maize (white), 100 KG, Retail, ETB, `actual`, 2025). Typical session for the group rule: `4`, Enter, Enter, `y` (use group series), `y` (show source rows).
A scripted example with real output is in `docs/evidence/demo_workflow.txt`; the demonstration script for the class is `docs/presentation.md`.

The actions use the least-privilege database role they need (analyst for reports, reviewer for cases, importer for imports); a role connection is only opened when its menu item is used.

## 6. Running the tests

```bash
python scripts/run_tests.py          # runs every test and writes docs/test_results.md (about 35 seconds)
python -m pytest -q                  # the same tests with plain pytest output
python -m pytest tests/test_group_rule.py -v        # one area
```
* The tests build **their own databases from nothing** (schema scripts + the course CSVs, as in section 4) in throw-away copies named `emi_t_*` and `emi_tpl_*`, and drop them at the end. They never touch the `ethiomarket` database. The administrator account in `.env` must therefore be allowed to create databases.
* The test results with expected result, actual result, PASS/FAIL and evidence for every test are in **`docs/test_results.md`**, generated by the runner from the real pytest run (nothing typed by hand).
  Last run: see the header of that file (134 test cases, all PASS, 0 NOT RUN).
* `python scripts/mutation_check.py --write` inserts four deliberate bugs into the report SQL one at a time and shows that the tests detect each (`docs/evidence/mutation_check.txt`).

## 7. Backup and restore

```bash
bash scripts/backup_restore.sh
```
1. `pg_dump -Fc` writes the populated database to `backups/<name>_<timestamp>.dump` (the folder is git-ignored).
2. A second database `<name>_restored` is created and `pg_restore` loads the dump into it.
3. The script compares, between both databases: the row count of every table and the materialized view, the output of the review-history and audit-history queries (md5), the constraint names, index definitions, trigger definitions, number of views / functions, table grants and the database `CONNECT` privileges.
4. It checks that the restored database still *enforces* its rules (modifying a source observation, truncating or deleting audit rows are all refused).

It prints `PASS`/`FAIL` for every check and `BACKUP AND RESTORE VERIFIED` (exit code 0). Evidence: `docs/evidence/backup_restore.txt`, tests T-REC-01..06.
Note: a plain `pg_restore` into an existing database does not recreate database-level privileges; the script calls `SELECT grant_database_access()` (a function that is part of the dump) afterwards. This was found by our own test (see the report).

This is a **logical** backup. It is not what protects a committed resolution after a server crash; that is the write-ahead log (WAL). The difference and a live demonstration
(`scripts/crash_recovery_demo.sh`, which crashes and restarts a PostgreSQL server that you own) are explained in `reports/final_report.md`; evidence in `docs/evidence/crash_recovery.txt`.

## 8. Database roles and permissions

| Role | May do | May **not** do |
|---|---|---|
| `emi_analyst` | `SELECT` on all tables and views (prices, cases, audit); execute report functions | any `INSERT`/`UPDATE`/`DELETE` |
| `emi_reviewer` | everything the analyst can read; `INSERT` the columns `observation_id, reason, priority, opened_by` of `review_case`; `UPDATE` only `status, decision, decision_reason, resolved_by` of `review_case` | change observations, import batches or audit rows; delete anything; edit the reason, priority or target of a case |
| `emi_importer` | `INSERT` markets, commodities, observations and rejections; create/update `import_batch`; refresh the materialized view | read or change review cases or audit records; update or delete loaded observations |

Further protection by triggers, valid even for the database owner and administrator: WFP source observations cannot be updated or deleted, audit rows cannot be updated, deleted or truncated,
review cases cannot be deleted, `resolved_at` is set by the database and not by the caller. A login that is none of the three roles cannot connect to the database. Tests: T-SEC-01..09.

## 9. Repository layout

```
README.md  .env.example  .gitignore  requirements.txt
data/        the two WFP CSV files (unmodified), checksums, data/README.md (attribution)
database/    01_schema.sql ... 08_roles.sql
src/         main.py (CLI) config.py db.py importer.py reports.py review.py formatting.py
tests/       test_schema, test_import, test_reports, test_group_rule, test_reviews, test_concurrency,
             test_security, test_performance, test_recovery, test_app, conftest.py, helpers.py
scripts/     setup_database.py import_data.py run_tests.py backup_restore.sh crash_recovery_demo.sh
             performance_demo.py demo_workflow.py mutation_check.py
docs/        dataset_investigation, er_diagram (+ .png), normalization, relational_algebra, performance,
             data_ethics, presentation, blueprint, acceptance_checklist, test_results, evidence/
reports/     final_report.md (+ .pdf)
```
Additions to the suggested structure: `test_performance.py` and `test_app.py`, the demo and mutation scripts, `blueprint.md` and `acceptance_checklist.md`.

## 10. Dataset attribution

Data: **World Food Programme (WFP)**, *Ethiopia - Food Prices* (price file) and the Ethiopian market directory, via the **Humanitarian Data Exchange**:
https://data.humdata.org/dataset/wfp-food-prices-for-ethiopia
License: **Creative Commons Attribution 3.0 IGO (CC BY 3.0 IGO)**: https://creativecommons.org/licenses/by/3.0/igo/legalcode
The course copies (retrieved 28 November 2026) are used **unmodified**. The online resources can change; use the supplied copies to reproduce our results. Details: `data/README.md`.

## 11. External libraries, tools and sources

| Item | Use | License / origin |
|---|---|---|
| PostgreSQL 16 (`psql`, `pg_dump`, `pg_restore`, `pg_ctl`) | database and backup tools | PostgreSQL License |
| psycopg 3 (`psycopg[binary]`) | Python driver | LGPL-3.0 |
| pytest | test runner | MIT |
| Mermaid / `mermaid-cli` (`mmdc`) | draws `docs/er_diagram.png` from `docs/er_diagram.mmd` (documentation only) | MIT |
| pandoc and a PDF engine | produce `reports/final_report.pdf` from the Markdown (documentation only) | GPL / various |
| WFP price data and market directory | the data set | CC BY 3.0 IGO |
| Course documents `Term_Project.md`, `Data_Source.txt` | requirements and data notes | Shaggar Institute of Technology |
| PostgreSQL manual (EXPLAIN, `pg_dump`, WAL, row locking) | design decisions | https://www.postgresql.org/docs/16/ |
| Claude (Anthropic AI assistant) | the implementation, tests and documentation in this repository were generated with this assistant from the course brief; the team must review, run and be able to explain all of it (see the note on contributions) | - |

The Python code uses only the standard library plus psycopg; pandas is not required.

## 12. Limitations

* The application is a command-line tool for one snapshot of the data. It does not download new data; changed source prices in a later file are **reported as conflicts and the stored price is kept** (T-IMP-11), not updated.
* The reviewer name is typed in and is **not authenticated**. The audit trigger therefore also stores the real PostgreSQL login (`session_user`); if all reviewers share the `emi_reviewer` login, the two names cannot tell them apart. A production system would use one database login (or application login) per person.
* Only the 2025 series of two markets is analysed by default. The results say nothing about other markets (198 of the 327 listed markets have no prices) or about days other than the 15th (see `docs/data_ethics.md`).
* Case numbers are not guaranteed to be contiguous: an `INSERT ... ON CONFLICT DO NOTHING` that finds an existing open case still consumes an identity value. Likewise, `observation_id` equals the CSV row number in a fresh import only because rows are loaded in file order; the stored `source_row` is the reliable trace.
* Tested on **Linux with PostgreSQL 16.15 and Python 3.13 only**. Windows, macOS and other PostgreSQL versions are **NOT RUN**.
* `scripts/crash_recovery_demo.sh` needs control of the server process (`pg_ctl`, the data directory, a restart); it cannot be used on a managed or shared PostgreSQL server. In that case the WAL explanation in the report applies, but the demonstration is **NOT RUN** (a documented run on our own cluster is in `docs/evidence/crash_recovery.txt`).
* Connections are plain TCP on localhost; TLS, password rotation and network access control are not configured.
* Timings in `docs/performance.md` come from one machine with a warm cache; plans and buffer counts are the repeatable part.
* The materialized view is refreshed after every import, not on a schedule or on each case change (it holds only price summaries, which do not change with reviews).
* Printed tables are limited to the first 100 rows for the coverage report and truncate very long text cells.

## 13. Individual member contributions and corresponding tests

The allocation below is the **initial responsibility allocation of the course brief**. It maps each member's responsibility to the files that implement it and the tests that prove it. **It is not a log of who typed what**:
no commit history is claimed here, and the team should adjust the table to what each member really did before submission. Every member should be able to run the tests of their area and explain the design decisions listed.

| Member (student id) | Responsibility | Main implementation artifacts | Tests (see `docs/test_results.md`) | Design decisions to be able to explain |
|---|---|---|---|---|
| **Ahlam Abate Mohammed** (00078) | architecture, ER diagram, normalization, constraints | `database/01_schema.sql`, `02_constraints.sql`, `docs/er_diagram.md/.png`, `docs/normalization.md` | **T-SCH-01..11** (`test_schema.py`) | commodity split from the price file; surrogate key + natural-key `UNIQUE`; decision stored in the case row; FD closure and key; lossless and dependency-preserving decomposition |
| **Amanuel Gizachew** (00124) | CSV import, validation, repeatable loading | `src/importer.py`, `scripts/import_data.py`, `docs/dataset_investigation.md`, `data/` | **T-IMP-01..13** (`test_import.py`) | staging table + `ON CONFLICT DO NOTHING`; rejection table with reasons; checksum; all-or-nothing transaction; second import keeps reviews; NULL for missing |
| **Beki Damtew Gudure** (00218) | SQL reports, group rule, query verification | `database/04_views.sql`, `05_materialized_views.sql`, `07_reports.sql`, `src/reports.py`, `docs/relational_algebra.md`, `scripts/mutation_check.py` | **T-RPT-01..15**, **T-GR-01..08** (`test_reports.py`, `test_group_rule.py`) | recursive calendar; `EXCEPT` for excluded months; `LAG` and the consecutive-month test; tie vs missing statuses; independent expected values; mutation checks |
| **Saron Fiseha Tadesse** (00179) | review workflow, triggers, transactions, concurrency | `src/review.py`, `database/06_triggers.sql`, review part of `02_constraints.sql` | **T-REV-01..14**, **T-TXN-01..09** (`test_reviews.py`, `test_concurrency.py`) | partial unique index; return-existing-case; `FOR UPDATE` + guard trigger; audit trigger in the same transaction; READ COMMITTED vs REPEATABLE READ; rollback and concurrency tests |
| **Suud Abrar Gelan** (00090) | permissions, indexes, query plans, backup and recovery | `database/08_roles.sql`, `03_indexes.sql`, `scripts/performance_demo.py`, `backup_restore.sh`, `crash_recovery_demo.sh`, `docs/performance.md` | **T-SEC-01..09**, **T-PERF-01..04**, **T-REC-01..06** (`test_security.py`, `test_performance.py`, `test_recovery.py`) | column-level grants; database `CONNECT` privilege found missing after restore; index column order; why a seq scan can be right; logical backup vs WAL |
| **Amanuel Birhanu Hadgu** (00145) | Python CLI, application integration, automated testing, reproducibility | `src/main.py`, `config.py`, `db.py`, `formatting.py`, `tests/conftest.py`, `scripts/setup_database.py`, `run_tests.py`, this README | **T-APP-01..10** (`test_app.py`) and the test infrastructure | bound parameters only; input validation; error messages; credentials outside the repo; tests that build databases from nothing; `docs/test_results.md` generated, not typed |

## 14. More documentation

`docs/blueprint.md` (requirements, design and roadmap) - `docs/acceptance_checklist.md` (what was verified and what was not) - `docs/presentation.md` (20-step demonstration and speaking guide) -
`reports/final_report.md` / `.pdf` (3-5 page technical report).
