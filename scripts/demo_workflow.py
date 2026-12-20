"""Workflow demonstration: from a group-rule result to a recorded decision.

    python scripts/demo_workflow.py

Uses the real database and the application modules, each step as the database role that
is allowed to do it (analyst reads, reviewer writes).  It is the "evidence for a case"
required by the project and the live demo for the presentation:

  1. run the group rule (analyst)
  2. pick a result: the change Sep -> Oct 2025 and the tie in May 2025
  3. open review cases on the source observations behind them (reviewer)
  4. file a second case on the same observation -> the existing case is returned
  5. show the review queue (High first)
  6. resolve the High case -> audit record written by the trigger
  7. show what an analyst sees afterwards: status, decision, audit history

Safe to run again: existing open cases are returned instead of duplicated, and a case that
is already resolved is reported, not changed.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src import db, reports, review
from src.formatting import format_table, month_label


def show(title, headers, rows):
    print(f"\n--- {title}")
    print(format_table(headers, rows))


def main() -> int:
    analyst, reviewer = db.connect("analyst"), db.connect("reviewer")
    series = reports.Series()

    # 1. group rule result
    _, changes = reports.cheaper_market_changes(analyst, reports.GROUP_MARKET1_ID, reports.GROUP_MARKET2_ID, series)
    show("1. Group rule: months in which the cheaper market changes (Harar vs Shashemene)",
         ["Previous", "Current", "Previous cheaper", "Current cheaper", "Prev Harar", "Prev Shash.", "Curr Harar", "Curr Shash."],
         [(month_label(r[0]), month_label(r[1]), r[4], r[5], r[6], r[7], r[8], r[9]) for r in changes])
    change = next(r for r in changes if month_label(r[1]) == "2025-10")           # Sep -> Oct, Shashemene -> Harar
    harar_oct_obs = change[12]                                                    # curr_obs1 = Harar, Oct 2025
    shash_oct_obs = change[13]

    _, monthly = reports.cheaper_market_monthly(analyst, reports.GROUP_MARKET1_ID, reports.GROUP_MARKET2_ID, series)
    may = next(r for r in monthly if month_label(r[0]) == "2025-05")              # equal prices, no cheaper market
    harar_may_obs = may[7]

    # 2. trace to the source observations
    _, detail = reports.observation_details(analyst, [harar_oct_obs, shash_oct_obs, harar_may_obs])
    show("2. Source observations behind the chosen results",
         ["obs_id", "date", "market", "commodity", "unit", "type", "flag", "price", "csv row"],
         [(r[0], r[1], r[3], r[4], r[5], r[6], r[7], r[8], r[11]) for r in detail])

    # 3. open cases
    c1 = review.open_case(reviewer, harar_oct_obs, "Harar price fell from 5000 to 4500 ETB (2025-09 to 2025-10) and made "
                          "Harar the cheaper market. Related observation: Shashemene 2025-10 = 4600 "
                          f"(observation {shash_oct_obs}). Confirm before publishing the comparison.", "High", "Saron Fiseha Tadesse")
    c2 = review.open_case(reviewer, harar_may_obs, "Equal prices in 2025-05 (Harar 5000 = Shashemene 5000): no cheaper "
                          "market. Check that the Harar entry was not copied from April.", "Normal", "Saron Fiseha Tadesse")
    print(f"\n3. Case #{c1.case_id} ({'opened' if c1.created else 'already existed'}, {c1.priority}) on observation {harar_oct_obs}; "
          f"case #{c2.case_id} ({'opened' if c2.created else 'already existed'}, {c2.priority}) on observation {harar_may_obs}")

    # 4. duplicate filing
    again = review.open_case(reviewer, harar_oct_obs, "second filing for the same observation", "Normal", "Someone Else")
    print(f"4. Second filing on observation {harar_oct_obs}: created={again.created}; existing open case is #{again.case_id} "
          f"(priority {again.priority}, opened by {again.opened_by})")

    # 5. queue
    _, queue = review.review_queue(reviewer)
    show("5. Review queue (High first, then oldest first)", ["Case", "Priority", "Created", "obs_id", "Market", "Month", "Price"],
         [(r[0], r[1], r[2].strftime("%Y-%m-%d %H:%M:%S"), r[3], r[4], month_label(r[5]), r[6]) for r in queue])
    reviewer.rollback()

    # 6. resolve
    try:
        out = review.resolve_case(reviewer, c1.case_id, "Follow up",
                                  "Price change is plausible after the harvest but needs a call to the enumerator.",
                                  "Saron Fiseha Tadesse")
        print(f"\n6. Case #{c1.case_id} resolved: {out['decision']} at {out['resolved_at']:%Y-%m-%d %H:%M:%S}")
    except review.AlreadyResolved as exc:
        print(f"\n6. {exc}")

    # 7. analyst view
    _, history = review.case_history(analyst)
    show("7a. What the analyst sees: case status and decision",
         ["Case", "Status", "Priority", "Market", "Month", "Price", "Decision", "Decision reason", "Resolved by"],
         [(r[0], r[1], r[2], r[4], month_label(r[5]), r[6], r[7] or "-", (r[8] or "-")[:40], r[9] or "-") for r in history])
    _, audit = review.audit_history(analyst)
    show("7b. Audit history (written by the database trigger)",
         ["Audit", "Case", "Action", "Decision", "Reviewer", "DB login", "Time"],
         [(r[0], r[1], r[2], r[3], r[4], r[5], r[6].strftime("%Y-%m-%d %H:%M:%S")) for r in audit])
    analyst.rollback()
    analyst.close(); reviewer.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
