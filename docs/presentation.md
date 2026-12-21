# Presentation and demonstration guide

Target length: **20 minutes** talk and live demo plus questions. Everything below was run during development; the commands and menu answers are the real ones.
Before the class: start PostgreSQL, activate the virtual environment, make sure `.env` is filled, and run the whole demonstration once. Keep `docs/evidence/` open as a fallback in case the live system fails.

## The 20 demonstration steps

| # | Minutes | Show | Command / menu | What to say and what to point at |
|---|---|---|---|---|
| 1 | 0:30 | Assignment | README top | Maize (white) 67, 100 KG; Harar 3075 vs Shashemene 488; Jan-Dec 2025; Retail, ETB, `actual`; group rule text |
| 2 | 1:00 | The data | `docs/dataset_investigation.md` | 66,125 price rows, 327 markets but only 129 with prices; mixed units and flags; WFP CC BY 3.0 IGO; checksums |
| 3 | 1:30 | Design | `docs/er_diagram.png` | 7 tables, the relationships and the "one open case per observation" rule; why decision lives in the case row |
| 4 | 1:00 | Normalization | `docs/normalization.md` | 3 functional dependencies, the key, why the flat file violates 2NF, decomposition into BCNF, lossless (test T-SCH-11) |
| 5 | 1:00 | Build from nothing | `python scripts/setup_database.py --reset --import` | credentials come from `.env`, the 8 SQL files run, import prints 327 / 66,125 inserted, 0 rejected |
| 6 | 0:30 | Repeatable import | `python -m src.main` -> `1`, `y` | second import: 0 inserted, 66,125 existing |
| 7 | 1:00 | **Report 1** price history | `2`, Enter (Harar), `y`, `n` ... then `2`, `490`, `y`, `n` | recursive CTE; Amaro (490) shows `MISSING` in Feb, Nov, Dec: a missing month is shown and is never 0 |
| 8 | 1:00 | **Report 2** market comparison | `3`, Enter, Enter, `y`, `n` | matched months with difference and cheaper market; excluded months by `EXCEPT` (none for our series, 12 matched) |
| 9 | 2:00 | **Group rule** | `4`, Enter, Enter, `y`, `y` | ties in May and July; changes Sep->Oct (S->H) and Nov->Dec (H->S); the trace shows obs ids and CSV rows; explain why Apr->Jun is not a change |
| 10 | 1:00 | **Report 3** changes to review | `6`, Enter, `y`, `20`, `n` | `LAG`, threshold 20 % inclusive, only consecutive months: Shashemene Apr->May +25 % |
| 11 | 1:00 | **Report 4** coverage | `5`, Enter, `y` | `LEFT JOIN`: markets with 0 months are listed; 4 of Axum's 12 months, Amaro 9 |
| 12 | 1:00 | Open a case | `7`, Enter, `Harar`, `2025-10`, then the observation id, name, reason, priority `2` (High) | the case is linked to the source observation |
| 13 | 0:30 | Duplicate filing | `7` again for the same observation | the existing open case is returned, no second case |
| 14 | 0:30 | Queue | `8` | High first, then oldest |
| 15 | 1:00 | Resolve | `9`, case number, decision `2` (Follow up), reason, name, `y` | decision and the price is unchanged; try `9` again: "already resolved" |
| 16 | 1:00 | Audit and status | `10`, `11` | audit row written by a trigger, with the database login `emi_reviewer` |
| 17 | 1:30 | Concurrency | `python -m pytest tests/test_concurrency.py -k "concurrent_resolution or many_simultaneous" -v` or show T-TXN-07/09 in `docs/test_results.md` | two connections, one waits (`wait_event_type=Lock`), one commit, one audit row; READ COMMITTED + `FOR UPDATE` |
| 18 | 1:00 | Permissions | `docs/test_results.md` T-SEC-01..03, or `PGPASSWORD=... psql -U emi_analyst -d ethiomarket -c "DELETE FROM price_observation"` | analyst reads only; reviewer limited columns; importer cannot read reviews |
| 19 | 1:30 | Performance and backup | `python scripts/performance_demo.py`, then `bash scripts/backup_restore.sh` | Seq Scan 878 buffers/6.9 ms -> Bitmap Index Scan 184 buffers/1.5 ms, same SHA-256; 21 restore checks PASS, "BACKUP AND RESTORE VERIFIED"; WAL vs logical backup (show `docs/evidence/crash_recovery.txt`) |
| 20 | 1:30 | Tests, ethics, close | `python scripts/run_tests.py`, `docs/test_results.md`, `docs/data_ethics.md` | 134 test cases, all PASS (35 s); mutation check; a missing month is not 0; coverage limits; star-schema assessment; limitations |

Time check: the table adds up to about 22 minutes if everything is run live. Skip steps 7's second run, 11 or 17 live and show the saved evidence instead if time is short.
If the live import is slow or the database is not reachable, say so, and show `docs/evidence/demo_workflow.txt`, which is real output of the same steps.

## Speaking guide by member

| Member | Steps | Main points | Questions to be ready for |
|---|---|---|---|
| **Ahlam Abate Mohammed** | 1-4 | assignment, data profile, ER, FDs, key, BCNF, constraints | Why a separate `commodity` table? Why is `market_name` not unique? What is the candidate key and how do you know it is the only one? Is the decomposition lossless? |
| **Amanuel Gizachew** | 5-6 | build and import, rejections, repeatability, checksums | What if the same file is imported twice? What if a row is invalid? How are duplicates detected? What happens to review cases on re-import? |
| **Beki Damtew Gudure** | 7-11 | the four reports, the group rule, EXCEPT, LAG, missing vs tie | Why is Apr->Jun not a change? What if both prices are missing? What does `EQUAL` mean compared with `MISSING`? Show the relational-algebra form. How do you know the result is right? (independent CSV calculation, edge cases, mutation checks) |
| **Saron Fiseha Tadesse** | 12-17 | review workflow, trigger, atomicity, locking | What does the partial unique index do? What happens when two reviewers resolve the same case at once? Why READ COMMITTED and `FOR UPDATE`? What if the audit insert fails? |
| **Suud Abrar Gelan** | 18-19 | roles, column privileges, plans, backup, WAL | What can each role do? Why did the restored database let outsiders connect (and how was it fixed)? Why is a Seq Scan sometimes right? What does WAL protect that `pg_dump` does not? |
| **Amanuel Birhanu Hadgu** | 20 and tests | CLI, input validation, tests, reproducibility, limitations | How do you know the tests are not vacuous (mutation check)? Where are the passwords? How can someone else run everything from an empty database? What is not tested? |

## Questions that anyone may get

* *Which tests cover your area, and where are the results?* `docs/test_results.md`, section per area; README section 13.
* *What would you change next?* Per-person database logins instead of typed reviewer names, WAL archiving for point-in-time recovery, a star schema only if the scope grows (see `docs/data_ethics.md`).
* *What did you not verify?* Other operating systems and PostgreSQL versions (see `docs/acceptance_checklist.md`).
* *Who wrote what?* Answer honestly from the team's actual work. README section 13 is a responsibility map, and the code and documents were produced with an AI assistant (README section 11); every member must be able to run and explain their part.
