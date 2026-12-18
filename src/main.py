"""EthioMarket Insight - command line interface.

    python -m src.main

Every menu action uses the database role that is allowed to do it:
  analyst  -> reports and case status (read only)
  reviewer -> open and resolve review cases
  importer -> load the CSV files
The connection for a role is opened the first time it is needed.
"""

import datetime as dt
import sys
from decimal import Decimal

import psycopg

from . import config, db, importer, reports, review
from .formatting import format_table, format_value, month_label

TITLE = """
ETHIOMARKET INSIGHT
Ethiopian Food Price Monitoring System
"""

MENU = """
 1. Import and validate data
 2. View price history
 3. Compare markets
 4. Detect cheaper-market changes (group rule)
 5. View missing-data coverage
 6. View large price changes
 7. Open a review case
 8. View review queue
 9. Resolve a review case
10. View audit history
11. View case status and decisions
 0. Exit
"""


class QuitProgram(Exception):
    """Raised when input ends (Ctrl-D) so the program leaves cleanly."""


class App:
    def __init__(self, dbname: str | None = None, input_fn=input, output_fn=print):
        self.dbname = dbname
        self._input = input_fn
        self.say = output_fn
        self._connections: dict[str, psycopg.Connection] = {}

    # ----- connections -------------------------------------------------
    def conn(self, role: str) -> psycopg.Connection:
        if role not in self._connections or self._connections[role].closed:
            self._connections[role] = db.connect(role, self.dbname)
        return self._connections[role]

    def end_transactions(self) -> None:
        """Close any open read transaction so no session stays 'idle in transaction'."""
        for connection in self._connections.values():
            if not connection.closed:
                connection.rollback()

    def close(self) -> None:
        for connection in self._connections.values():
            if not connection.closed:
                connection.close()
        self._connections.clear()

    # ----- input helpers (all input is validated before it reaches SQL) --
    def ask(self, prompt: str, default: str | None = None) -> str:
        suffix = f" [{default}]" if default not in (None, "") else ""
        try:
            answer = self._input(f"{prompt}{suffix}: ").strip()
        except EOFError:
            raise QuitProgram from None
        return answer if answer else (default or "")

    def ask_yes_no(self, prompt: str, default: bool = False) -> bool:
        while True:
            answer = self.ask(f"{prompt} ({'Y/n' if default else 'y/N'})", "").lower()
            if not answer:
                return default
            if answer in ("y", "yes"):
                return True
            if answer in ("n", "no"):
                return False
            self.say("Please answer y or n.")

    def ask_int(self, prompt: str, minimum: int = 1) -> int:
        for _ in range(5):
            text = self.ask(prompt)
            if text.isdigit() and int(text) >= minimum:
                return int(text)
            self.say(f"Please enter a whole number (at least {minimum}).")
        raise ValueError("Too many invalid entries.")

    def ask_choice(self, prompt: str, options: list[str]) -> str:
        for _ in range(5):
            self.say(prompt)
            for number, option in enumerate(options, start=1):
                self.say(f"  {number}. {option}")
            text = self.ask("Choice")
            if text.isdigit() and 1 <= int(text) <= len(options):
                return options[int(text) - 1]
            self.say("Not a valid choice.")
        raise ValueError("Too many invalid entries.")

    def ask_month(self, prompt: str, default: str) -> dt.date:
        for _ in range(5):
            try:
                return reports.parse_month(self.ask(prompt, default))
            except ValueError as exc:
                self.say(str(exc))
        raise ValueError("Too many invalid entries.")

    def ask_market(self, prompt: str, default: str | None = None, allow_blank: bool = False):
        """Find a market by WFP id or name; returns (market_id, name) or None when blank is allowed."""
        for _ in range(5):
            text = self.ask(prompt, default)
            if not text and allow_blank:
                return None
            matches = reports.find_markets(self.conn("analyst"), text)
            if not matches:
                self.say(f"No market matches '{text}'. Type a WFP market id or part of a name.")
                continue
            if len(matches) == 1:
                return matches[0][0], matches[0][1]
            exact = [m for m in matches if m[1].lower() == text.lower()]
            if len(exact) == 1:
                return exact[0][0], exact[0][1]
            self.say(f"{len(matches)} markets match '{text}':")
            self.say(format_table(["market_id", "market", "admin1", "admin2"], matches[:15]))
            self.say("Type the market_id of the one you want.")
        raise ValueError("Too many invalid entries.")

    def ask_series(self) -> reports.Series:
        """Choose the price series, flags and months.  Enter accepts the group assignment."""
        group = reports.Series()
        self.say("")
        self.say("Series: " + group.describe())
        if self.ask_yes_no("Use our group series (Maize (white), 100 KG, Retail, ETB, flag actual, 2025)?", True):
            return group
        conn = self.conn("analyst")
        for _ in range(5):
            matches = reports.find_commodities(conn, self.ask("Commodity (WFP id or part of the name)", "Maize (white)"))
            exact = matches if len(matches) <= 1 else [m for m in matches if m[2] is not None][:15]
            if len(matches) == 1:
                break
            if matches:
                self.say(format_table(["commodity_id", "commodity", "category"], exact))
                self.say("Several commodities match; type the commodity_id.")
            else:
                self.say("No commodity found.")
        else:
            raise ValueError("Too many invalid entries.")
        commodity_id = matches[0][0]
        units = reports.list_units(conn, commodity_id)
        self.say(f"Selected: {matches[0][1]} (id {commodity_id}).  Units in the data: {', '.join(units) or 'none'}")
        series = reports.Series(
            commodity_id=commodity_id,
            unit=self.ask("Unit", units[0] if units else "100 KG"),
            pricetype=self.ask_choice("Price type:", ["Retail", "Wholesale"]),
            currency=self.ask("Currency", "ETB").upper(),
            flags=reports.parse_flags(self.ask("Price flags to include, separated by ';'", "actual")),
            first_month=self.ask_month("First month (YYYY-MM)", "2025-01"),
            last_month=self.ask_month("Last month (YYYY-MM)", "2025-12"),
        )
        reports.validate_series(series)
        return series

    # ----- output helpers ----------------------------------------------
    def show(self, headers, rows, none_text="-") -> None:
        self.say(format_table(headers, rows, none_text))

    def show_trace(self, observation_ids) -> None:
        """Source observations (with CSV file and row) behind a report result."""
        columns, rows = reports.observation_details(self.conn("analyst"), observation_ids)
        self.say("\nSource observations behind this result:")
        self.show(["obs_id", "date", "market_id", "market", "commodity", "unit", "type", "flag",
                   "price", "cur", "csv file", "csv row"], rows)
        self.say("Use menu 7 with an obs_id to open a review case on one of them.")

    def confirm_trace(self, observation_ids) -> None:
        ids = [i for i in observation_ids if i is not None]
        if ids and self.ask_yes_no("Show the source observations behind these results?", False):
            self.show_trace(ids)


# ----------------------------------------------------------------------
# Menu actions
# ----------------------------------------------------------------------
def do_import(app: App) -> None:
    app.say("Import the course snapshot (data/wfp_markets_eth.csv and data/wfp_food_prices_eth.csv).")
    app.say("Rows already loaded are kept; review cases and audit history are never touched.")
    if not app.ask_yes_no("Run the import now?", False):
        return
    for report in importer.run_full_import(app.conn("importer")):
        app.say(importer.format_report(report))
    app.say("Import committed and the monthly summary (materialized view) was refreshed.")


def do_price_history(app: App) -> None:
    market = app.ask_market("Market (WFP id or name)", "Harar")
    series = app.ask_series()
    columns, rows = reports.price_history(app.conn("analyst"), market[0], series)
    app.say(f"\nPRICE HISTORY - {market[1]}   ({series.describe()})")
    shown = [(month_label(r[0]), r[2], r[4], "MISSING" if r[5] is None else r[5],
              r[6] or "-", r[8], r[7]) for r in rows]
    app.show(["Month", "Market", "Commodity", "Price", "Flag", "Availability", "obs_id"], shown)
    missing = sum(1 for r in rows if r[5] is None)
    app.say(f"{len(rows)} rows, {missing} month(s) with a missing price (a missing price is not zero).")
    app.confirm_trace([r[7] for r in rows])


def do_market_comparison(app: App) -> None:
    first = app.ask_market("First market (WFP id or name)", "Harar")
    second = app.ask_market("Second market (WFP id or name)", "Shashemene")
    series = app.ask_series()
    columns, rows = reports.market_comparison(app.conn("analyst"), first[0], second[0], series)
    app.say(f"\nMARKET COMPARISON - {first[1]} minus {second[1]}   ({series.describe()})")
    matched = [(month_label(r[0]), r[2], r[3], r[4], r[5] or "(equal prices)", r[6], r[8], r[9])
               for r in rows if r[1] == "MATCHED"]
    app.say("Matched months (price difference = first market minus second market):")
    app.show(["Month", first[1], second[1], "Difference", "Cheaper market", "Result", "obs 1", "obs 2"], matched)
    excluded = [(month_label(r[0]), r[6]) for r in rows if r[1] == "EXCLUDED"]
    app.say("\nExcluded months (all months EXCEPT matched months):")
    app.show(["Month", "Reason"], excluded)
    count = rows[0][7] if rows else 0
    app.say(f"\nNumber of matched months: {count}")
    app.confirm_trace([r[8] for r in rows] + [r[9] for r in rows])


def do_cheaper_market_changes(app: App) -> None:
    app.say("Group rule (Section A, Group 1): consecutive months in which the cheaper market changes.")
    first = app.ask_market("First market (WFP id or name)", "Harar")
    second = app.ask_market("Second market (WFP id or name)", "Shashemene")
    series = app.ask_series()
    conn = app.conn("analyst")
    _, monthly = reports.cheaper_market_monthly(conn, first[0], second[0], series)
    _, changes = reports.cheaper_market_changes(conn, first[0], second[0], series)
    _, summary = reports.cheaper_market_summary(conn, first[0], second[0], series)

    app.say(f"\nMONTHLY COMPARISON - {first[1]} vs {second[1]}   ({series.describe()})")
    rows = []
    for month, p1, p2, diff, _cid, cheaper, status, _o1, _o2 in monthly:
        cheaper_text = cheaper if cheaper else ("(equal prices)" if status == "EQUAL" else "(not available)")
        rows.append((month_label(month), "MISSING" if p1 is None else p1, "MISSING" if p2 is None else p2,
                     "-" if diff is None else diff, cheaper_text, status))
    app.show(["Month", first[1], second[1], "Difference", "Cheaper market", "Status"], rows)

    app.say("\nCHEAPER-MARKET CHANGES BETWEEN CONSECUTIVE MONTHS")
    if not changes:
        app.say("No change of the cheaper market was found in this selection.")
    else:
        shown = [(month_label(r[0]), month_label(r[1]), r[4], r[5],
                  f"{r[2]} {format_value(r[6])} / {r[3]} {format_value(r[7])}",
                  f"{r[2]} {format_value(r[8])} / {r[3]} {format_value(r[9])}") for r in changes]
        app.show(["Previous month", "Current month", "Previous cheaper market",
                  "Current cheaper market", "Previous prices", "Current prices"], shown)

    s = summary[0]
    app.say("\nSUMMARY")
    app.say(f"  Months in range            : {s[0]}")
    app.say(f"  Matched months (both prices): {s[1]}   ({s[2]} with a cheaper market + {s[3]} equal)")
    app.say(f"  Equal-price months         : {s[3]}")
    app.say(f"  Missing-price months       : {s[4]}")
    if s[5]:
        app.say(f"  Ambiguous months           : {s[5]}  (more than one qualifying observation; not compared)")
    app.say(f"  Detected changes           : {s[6]}")
    app.say(f"  Price flags included       : {s[7]}")
    app.say("A missing month or an equal-price month interrupts the comparison; it is never bridged.")

    ids = [r[7] for r in monthly] + [r[8] for r in monthly]
    app.confirm_trace(ids)


def do_coverage(app: App) -> None:
    conn = app.conn("analyst")
    areas = reports.list_areas(conn)
    app.say("Administrative areas (admin1): " + ", ".join(f"{a} ({n})" for a, n in areas))
    admin1 = app.ask("Area (admin1) - blank for all markets", "")
    if admin1 and admin1.lower() not in [a.lower() for a, _ in areas]:
        raise ValueError(f"Unknown area '{admin1}'.")
    admin1 = next((a for a, _ in areas if a.lower() == admin1.lower()), None) if admin1 else None
    series = app.ask_series()
    _, rows = reports.coverage(conn, admin1, None, series)
    app.say(f"\nCOVERAGE - {admin1 or 'all markets'}   ({series.describe()})")
    shown = [(r[0], r[1], r[3], r[4], f"{r[5]} of {r[6]}") for r in rows]
    limit = 100
    app.show(["market_id", "Market", "admin2", "Flag", "Months with price"], shown[:limit])
    if len(shown) > limit:
        app.say(f"(showing the first {limit} of {len(shown)} rows; choose an area to narrow the report)")
    zero = len({r[0] for r in rows if r[5] == 0 and r[4] != "(any selected flag)"})
    app.say(f"Markets with zero qualifying months are included (flag rows with 0): {zero} market(s).")


def do_large_changes(app: App) -> None:
    market = app.ask_market("Market (blank = all markets)", "", allow_blank=True)
    series = app.ask_series()
    threshold = reports.parse_threshold(app.ask("Large-change threshold in percent (|change| >=)", "20"))
    _, rows = reports.large_changes(app.conn("analyst"), [market[0]] if market else None, series, threshold)
    app.say(f"\nLARGE PRICE CHANGES - {market[1] if market else 'all markets'}   ({series.describe()})")
    app.say(f"Threshold: absolute percentage change >= {format_value(Decimal(str(threshold)))} %; "
            "only consecutive calendar months are compared.")
    shown = [(r[1], month_label(r[2]), month_label(r[3]), r[4], r[5], r[6], f"{r[7]} %", r[8], f"{r[9]} %")
             for r in rows]
    app.show(["Market", "Previous month", "Current month", "Previous price", "Current price",
              "Abs change", "% change", "Direction", "Threshold"], shown)
    app.say(f"{len(rows)} change(s) found.")
    app.confirm_trace([r[10] for r in rows] + [r[11] for r in rows])


def do_open_case(app: App) -> None:
    analyst = app.conn("analyst")
    app.say("Open a review case on a source observation.")
    text = app.ask("Observation id (blank to search by market and month)", "")
    if text:
        if not text.isdigit():
            raise ValueError("The observation id must be a whole number.")
        observation_id = int(text)
    else:
        market = app.ask_market("Market (WFP id or name)", "Harar")
        month = app.ask_month("Month (YYYY-MM)", "2025-10")
        series = reports.Series()
        _, found = reports.find_observations(analyst, market[0], month, series)
        if not found:
            app.say(f"No observation of the group series at {market[1]} in {month_label(month)}.")
            return
        app.show(["obs_id", "date", "market", "commodity", "unit", "type", "flag", "price", "cur"], found)
        observation_id = app.ask_int("Observation id to review")
    reviewer = app.ask("Your name (reviewer)")
    reason = app.ask("Reason for the review")
    priority = app.ask_choice("Priority:", list(review.PRIORITIES))
    result = review.open_case(app.conn("reviewer"), observation_id, reason, priority, reviewer)
    if result.created:
        app.say(f"Review case #{result.case_id} opened on observation {observation_id} "
                f"(priority {result.priority}).")
    else:
        app.say(f"Observation {observation_id} already has an open case: #{result.case_id} "
                f"(priority {result.priority}, opened by {result.opened_by} on {result.created_at:%Y-%m-%d %H:%M}).")
        app.say(f"Reason on file: {result.reason}")
        app.say("No new case was created.")


def do_review_queue(app: App) -> None:
    _, rows = review.review_queue(app.conn("reviewer"))
    app.say("\nREVIEW QUEUE (open cases: High priority first, then oldest first)")
    shown = [(r[0], r[1], format_value(r[2]), r[3], r[4], month_label(r[5]), r[6], r[7], r[8]) for r in rows]
    app.show(["Case", "Priority", "Created", "obs_id", "Market", "Month", "Price", "Reason", "Opened by"], shown)
    app.say(f"{len(rows)} open case(s).")


def do_resolve_case(app: App) -> None:
    do_review_queue(app)
    case_id = app.ask_int("Case number to resolve")
    decision = app.ask_choice("Decision:", list(review.DECISIONS))
    reason = app.ask("Reason for the decision")
    reviewer = app.ask("Your name (reviewer)")
    if not app.ask_yes_no(f"Resolve case #{case_id} as '{decision}'?", True):
        app.say("Cancelled; nothing was changed.")
        return
    try:
        result = review.resolve_case(app.conn("reviewer"), case_id, decision, reason, reviewer)
    except review.AlreadyResolved as exc:
        app.say(f"Not resolved again: {exc} No second audit record was written.")
        return
    app.say(f"Case #{result['case_id']} resolved: '{result['decision']}' by {result['resolved_by']} "
            f"at {result['resolved_at']:%Y-%m-%d %H:%M:%S}. The audit record was written in the same transaction.")


def do_audit_history(app: App) -> None:
    _, rows = review.audit_history(app.conn("analyst"))
    app.say("\nAUDIT HISTORY (written by a database trigger)")
    shown = [(r[0], r[1], r[2], r[3], r[4], r[5], format_value(r[6]), r[7], month_label(r[8])) for r in rows]
    app.show(["Audit", "Case", "Action", "Decision", "Reviewer", "DB login", "Time", "Market", "Month"], shown)


def do_case_status(app: App) -> None:
    _, rows = review.case_history(app.conn("analyst"))
    app.say("\nREVIEW CASES - status and decision")
    shown = [(r[0], r[1], r[2], r[3], r[4], month_label(r[5]), r[6], r[7] or "-", r[8] or "-",
              r[9] or "-", format_value(r[10])) for r in rows]
    app.show(["Case", "Status", "Priority", "obs_id", "Market", "Month", "Price", "Decision",
              "Decision reason", "Resolved by", "Resolved at"], shown)


ACTIONS = {
    "1": do_import, "2": do_price_history, "3": do_market_comparison, "4": do_cheaper_market_changes,
    "5": do_coverage, "6": do_large_changes, "7": do_open_case, "8": do_review_queue,
    "9": do_resolve_case, "10": do_audit_history, "11": do_case_status,
}


def run_action(app: App, action) -> None:
    """Run one menu action; show understandable messages instead of tracebacks."""
    try:
        action(app)
    except QuitProgram:
        raise
    except (ValueError, review.CaseNotFound, review.ObservationNotFound) as exc:
        app.say(f"Input problem: {exc}")
    except importer.ImportFailure as exc:
        app.say(f"Import failed (nothing was saved): {exc}")
    except (psycopg.Error, RuntimeError, OSError) as exc:
        app.say(f"Problem: {db.describe_error(exc)}")
    finally:
        try:
            app.end_transactions()
        except psycopg.Error:
            pass


def main_loop(app: App) -> None:
    app.say(TITLE)
    while True:
        app.say(MENU)
        choice = app.ask("Choose an option")
        if choice == "0":
            app.say("Goodbye.")
            return
        action = ACTIONS.get(choice)
        if action is None:
            app.say("Please choose a number from the menu.")
            continue
        run_action(app, action)


def main() -> int:
    app = App(config.server_settings()["dbname"])
    try:
        main_loop(app)
    except (QuitProgram, KeyboardInterrupt):
        print("\nGoodbye.")
    finally:
        app.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
