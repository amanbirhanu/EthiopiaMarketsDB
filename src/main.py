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
