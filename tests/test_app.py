"""Command line application tests (T-APP).

The CLI is driven through its real `main_loop` with scripted input.  A `Script` checks that
every prompt the program shows contains the text the test expects, so a changed menu or a
missing question fails the test instead of silently shifting the answers.
"""

import ast
import os
import re
from pathlib import Path

import pytest

import helpers
from src import db, importer
from src.main import App, main_loop

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class Script:
    """Scripted keyboard: each step is (text the prompt must contain, answer).

    An answer may be a function; it is called at the moment of the prompt (used for ids that
    only exist after an earlier step).
    """

    def __init__(self, steps):
        self.steps = list(steps)
        self.lines: list[str] = []

    def input(self, prompt):
        if not self.steps:
            raise AssertionError(f"the script is exhausted but the program asked: {prompt!r}")
        expected, answer = self.steps.pop(0)
        assert expected in prompt, f"expected a prompt containing {expected!r}, got {prompt!r}"
        answer = answer() if callable(answer) else answer
        self.lines.append(prompt + answer)
        return answer

    def say(self, text=""):
        self.lines.append(str(text))

    @property
    def text(self):
        return "\n".join(self.lines)


def run_session(dbname, steps, *, finish=True):
    """Run the menu loop; returns the Script (transcript in .text).  Ends with option 0 when finish."""
    script = Script(list(steps) + ([("Choose an option", "0")] if finish else []))
    app = App(dbname, input_fn=script.input, output_fn=script.say)
    try:
        main_loop(app)
    finally:
        app.close()
    assert not script.steps, f"unused script steps: {script.steps}"
    return script


MENU = "Choose an option"
GROUP = ("Use our group series", "y")
NO_TRACE = ("Show the source observations", "n")


def count(admin, table):
    return admin.execute(f"SELECT count(*) FROM {table}").fetchone()[0]   # table names are test constants


def observation_id(admin, market_id=helpers.HARAR, month="2025-10-01"):
    return admin.execute("""SELECT observation_id FROM price_observation
                            WHERE market_id = %s AND commodity_id = 67 AND unit = '100 KG' AND pricetype = 'Retail'
                              AND priceflag = 'actual' AND origin = 'WFP' AND date_trunc('month', obs_date) = %s::date""",
                         (market_id, month)).fetchone()[0]


def secrets():
    values = [os.environ.get(f"EMI_{n}_PASSWORD") for n in ("ADMIN", "ANALYST", "REVIEWER", "IMPORTER")]
    return [v for v in values if v]


# ----------------------------------------------------------------------
def test_menu_navigation_reaches_every_item(make_db, conns, evidence):
    """T-APP-01 Every menu item 1-11 can be reached and exit works
    Expected: each item shows its own heading, the program returns to the menu after each one, '0' says Goodbye and the loop ends without an exception.
    """
    name = make_db("full")
    admin = conns("admin", name)
    obs = observation_id(admin)
    case_id = lambda: str(admin.execute("SELECT max(case_id) FROM review_case").fetchone()[0])   # noqa: E731
    steps = [
        (MENU, "1"), ("Run the import now?", "n"),
        (MENU, "2"), ("Market (WFP id or name)", "Harar"), GROUP, NO_TRACE,
        (MENU, "3"), ("First market", "Harar"), ("Second market", "Shashemene"), GROUP, NO_TRACE,
        (MENU, "4"), ("First market", "Harar"), ("Second market", "Shashemene"), GROUP, NO_TRACE,
        (MENU, "5"), ("Area (admin1)", ""), GROUP,
        (MENU, "6"), ("Market (blank = all markets)", ""), GROUP, ("Large-change threshold", "20"), NO_TRACE,
        (MENU, "7"), ("Observation id (blank", str(obs)), ("Your name", "Test Reviewer"),
        ("Reason for the review", "Large drop in October"), ("Choice", "2"),
        (MENU, "8"),
        (MENU, "9"), ("Case number to resolve", case_id), ("Choice", "2"), ("Reason for the decision", "Checked with the source"),
        ("Your name", "Test Reviewer"), ("Resolve case", "y"),
        (MENU, "10"),
        (MENU, "11"),
    ]
    script = run_session(name, steps)
    headings = ["Import the course snapshot", "PRICE HISTORY - Harar", "MARKET COMPARISON", "MONTHLY COMPARISON",
                "COVERAGE - all markets", "LARGE PRICE CHANGES", "opened on observation", "REVIEW QUEUE",
                "resolved:", "AUDIT HISTORY", "REVIEW CASES - status and decision", "Goodbye."]
    missing = [h for h in headings if h not in script.text]
    evidence(f"{len(steps) + 1} scripted answers consumed; headings found: {len(headings) - len(missing)} of {len(headings)}; "
             f"menu shown {script.text.count('11. View case status')} times")
    assert not missing, missing
    assert "Traceback" not in script.text
    assert script.text.count("11. View case status and decisions") == 12     # menu shown before each of the 11 actions and before exit


def test_group_rule_output_through_the_menu(db_full, evidence):
    """T-APP-02 Menu 4 prints the group-rule result with the trace to source rows
    Expected: ties in 2025-05 and 2025-07, two detected changes (2025-09 to 2025-10 Shashemene to Harar and 2025-11 to 2025-12 Harar to Shashemene) equal to the independent CSV calculation, and a trace with obs_id, csv file and csv row.
    """
    snapshot = helpers.snapshot_series()
    harar_s = {m: p for m, (p, _) in snapshot[helpers.HARAR].items()}
    shash_s = {m: p for m, (p, _) in snapshot[helpers.SHASHEMENE].items()}
    expected = helpers.expected_changes((2025, 1), (2025, 12), harar_s, shash_s)
    script = run_session(db_full, [
        (MENU, "4"), ("First market", ""), ("Second market", ""), GROUP,
        ("Show the source observations", "y")])
    text = script.text
    evidence("detected changes line: " + re.search(r"Detected changes\s+: \d+", text).group(0)
             + "; tie rows: " + ", ".join(re.findall(r"\| (2025-0[57]) .*\(equal prices\)", text))
             + f"; expected from CSV: {[(f'{a[0]}-{a[1]:02d}', f'{b[0]}-{b[1]:02d}', c, d) for a, b, c, d in expected]}")
    assert re.search(r"Detected changes\s+: 2\b", text)
    assert re.search(r"Equal-price months\s+: 2\b", text)
    assert re.search(r"Missing-price months\s+: 0\b", text)
    assert re.search(r"Matched months \(both prices\): 12\b", text)
    assert len(re.findall(r"\(equal prices\)", text)) == 2
    for (y1, m1), (y2, m2), before, after in expected:
        pattern = rf"\| {y1}-{m1:02d}\s+\| {y2}-{m2:02d}\s+\| {before}\s+\| {after}\s+\|"
        assert re.search(pattern, text), pattern
    assert "Source observations behind this result" in text and "wfp_food_prices_eth.csv" in text
    assert "A missing month or an equal-price month interrupts the comparison" in text


def test_input_validation_and_sql_injection(make_db, conns, evidence):
    """T-APP-03 Invalid input is rejected with a clear message and cannot reach the SQL
    Expected: bad menu numbers, bad months, thresholds, ids and empty text give messages (no traceback); market text and reason text containing SQL are treated as plain text; all tables still exist with the same row counts.
    """
    name = make_db("full")
    admin = conns("admin", name)
    before = {t: count(admin, t) for t in ("market", "price_observation", "review_case", "review_audit")}
    injection = "x'; DROP TABLE market; --"
    reason = "'); DROP TABLE review_case; --"
    obs = observation_id(admin)
    steps = [
        (MENU, "abc"), (MENU, ""), (MENU, "12"), (MENU, "-1"), (MENU, "1; DROP TABLE market"),
        # menu 2: SQL text as the market, then a real market, then the custom-series questions with bad answers
        (MENU, "2"), ("Market (WFP id or name)", injection), ("Market (WFP id or name)", "Harar"),
        ("Use our group series", "n"), ("Commodity", "Maize (white)"), ("Unit", "100 KG"),
        ("Choice", "9"), ("Choice", "1"), ("Currency", "ETB"), ("Price flags", "actual"),
        ("First month", "2025-13"), ("First month", "2025-01"),
        ("Last month", "twenty"), ("Last month", "2024-12"),            # first month after last month -> message
        # menu 6: bad thresholds
        (MENU, "6"), ("Market (blank = all markets)", ""), GROUP, ("Large-change threshold", "abc"),
        (MENU, "6"), ("Market (blank = all markets)", ""), GROUP, ("Large-change threshold", "-5"),
        # menu 7: bad observation id, empty reviewer name, SQL text as the reason (accepted as plain text)
        (MENU, "7"), ("Observation id (blank", "12ab"),
        (MENU, "7"), ("Observation id (blank", str(obs)), ("Your name", "   "), ("Reason for the review", "x"), ("Choice", "1"),
        (MENU, "7"), ("Observation id (blank", str(obs)), ("Your name", "Test Reviewer"), ("Reason for the review", reason),
        ("Choice", "7"), ("Choice", "1"),
        # menu 9: non-numeric case number, invalid decision number, then the user cancels
        (MENU, "9"), ("Case number to resolve", "first"), ("Case number to resolve", "1"),
        ("Choice", "0"), ("Choice", "2"), ("Reason for the decision", "ok"), ("Your name", "Test Reviewer"),
        ("Resolve case", "n"),
    ]
    script = run_session(name, steps)
    text = script.text
    after = {t: count(admin, t) for t in before}
    stored = admin.execute("SELECT reason FROM review_case").fetchall()
    pattern = (r"Please choose a number from the menu\.|No market matches|is not a month|is not a valid month|is not a number|"
               r"threshold must be|must be a whole number|must not be empty|first month must not be after|"
               r"Not a valid choice|Cancelled; nothing was changed")
    shown = sorted(set(re.findall(pattern, text)))
    evidence(f"messages shown: {shown}\nrow counts before={before} after={after}; stored reason={stored}")
    assert text.count("Please choose a number from the menu.") == 5
    assert "No market matches 'x'; DROP TABLE market; --'" in text
    assert "is not a valid month" in text and "is not a month" in text
    assert "is not a number" in text and "must be greater than 0" in text
    assert "The first month must not be after the last month." in text
    assert "The observation id must be a whole number." in text
    assert "Reviewer name must not be empty." in text
    assert "Not a valid choice." in text and "Cancelled; nothing was changed" in text
    assert "Traceback" not in text
    # nothing was dropped, and only the one valid case exists with the text kept verbatim
    assert after["market"] == before["market"] and after["price_observation"] == before["price_observation"]
    assert after["review_case"] == 1 and after["review_audit"] == 0
    assert stored == [(reason,)]


def test_connection_errors_are_explained_and_secret_free(monkeypatch, db_full, evidence):
    """T-APP-04 Missing password, wrong password and unreachable server give clear messages without leaking secrets
    Expected: a 'Problem:' / 'Cannot reach the database' message for each case, the program stays usable and exits normally, and no password value appears anywhere in the output.
    """
    known = secrets()
    outputs = {}

    def attempt(label, env):
        for key, value in env.items():
            if value is None:
                monkeypatch.delenv(key, raising=False)
            else:
                monkeypatch.setenv(key, value)
        outputs[label] = run_session(db_full, [(MENU, "8")]).text

    attempt("missing password", {"EMI_REVIEWER_PASSWORD": None})
    monkeypatch.undo()
    attempt("wrong password", {"EMI_REVIEWER_PASSWORD": "definitely-wrong-password"})
    monkeypatch.undo()
    attempt("unreachable server", {"EMI_DB_PORT": "1"})
    monkeypatch.undo()
    summary = {k: re.search(r"(Problem: .*)", v).group(1)[:150] for k, v in outputs.items()}
    evidence("\n".join(f"{k}: {v}" for k, v in summary.items()))
    assert "EMI_REVIEWER_PASSWORD is not set" in outputs["missing password"]
    assert "Cannot reach the database" in outputs["wrong password"] and "password authentication failed" in outputs["wrong password"]
    assert "Cannot reach the database" in outputs["unreachable server"]
    for label, text in outputs.items():
        assert "Traceback" not in text, label
        assert "Goodbye." in text, label
        for value in known + ["definitely-wrong-password"]:
            assert value not in text, f"a password value was printed in the '{label}' session"


def test_error_handling_in_the_menus(monkeypatch, make_db, conns, evidence):
    """T-APP-05 Database and workflow errors become readable messages and leave the data unchanged
    Expected: unknown case and unknown observation are reported, a wrong database role gets 'Permission denied by PostgreSQL', a failed import (checksum) prints 'Import failed (nothing was saved)' and leaves the empty database empty.
    """
    name = make_db("full")
    admin = conns("admin", name)
    obs = observation_id(admin)
    # 1) unknown case and unknown observation
    script = run_session(name, [
        (MENU, "9"), ("Case number to resolve", "999999"), ("Choice", "1"), ("Reason for the decision", "x"),
        ("Your name", "Test Reviewer"), ("Resolve case", "y"),
        (MENU, "7"), ("Observation id (blank", "999999999"), ("Your name", "Test Reviewer"),
        ("Reason for the review", "x"), ("Choice", "1")])
    assert "Input problem: Case 999999 does not exist." in script.text
    assert "Input problem: Observation 999999999 does not exist." in script.text
    # 2) the analyst login used for a reviewer action: PostgreSQL refuses and the message says so
    steps = [(MENU, "7"), ("Observation id (blank", str(obs)), ("Your name", "Test Reviewer"),
             ("Reason for the review", "x"), ("Choice", "1")]
    script2 = Script(steps + [(MENU, "0")])
    app = App(name, input_fn=script2.input, output_fn=script2.say)
    app._connections["reviewer"] = db.connect("analyst", name)      # deliberately the wrong role
    try:
        main_loop(app)
    finally:
        app.close()
    assert "Problem: Permission denied by PostgreSQL" in script2.text
    assert count(admin, "review_case") == 0
    # 3) a failed import is atomic: the checksum check fails, nothing is stored
    empty = make_db("empty")
    monkeypatch.setattr(importer, "expected_checksums", lambda: {"wfp_markets_eth.csv": "0" * 64})
    script3 = run_session(empty, [(MENU, "1"), ("Run the import now?", "y")])
    admin_e = conns("admin", empty)
    evidence("unknown case -> " + re.search(r"Input problem: Case \d+ does not exist\.", script.text).group(0)
             + "\nunknown observation -> " + re.search(r"Input problem: Observation \d+ does not exist\.", script.text).group(0)
             + "\nwrong role -> " + re.search(r"Problem: Permission denied by PostgreSQL[^\n]{0,90}", script2.text).group(0)
             + "\nfailed import -> " + re.search(r"Import failed \(nothing was saved\)[^\n]{0,90}", script3.text).group(0)
             + f"\nrows after failed import: markets={count(admin_e, 'market')} observations={count(admin_e, 'price_observation')}")
    assert "Import failed (nothing was saved)" in script3.text and "does not match the course snapshot" in script3.text
    assert count(admin_e, "market") == 0 and count(admin_e, "price_observation") == 0
    assert "Traceback" not in script.text + script2.text + script3.text


def test_empty_and_no_data_results(db_empty, db_full, conns, evidence):
    """T-APP-06 Empty results are explained, not shown as blanks or zeros
    Expected: an empty database shows '(no rows)' and '0 open case(s)'; a market without prices shows 12 MISSING months and no change, never a price of 0.
    """
    script = run_session(db_empty, [
        (MENU, "5"), ("Area (admin1)", ""), GROUP,
        (MENU, "8"), (MENU, "10"), (MENU, "11")])
    assert script.text.count("(no rows)") >= 4 and "0 open case(s)." in script.text
    admin = conns("admin", db_full)
    quiet = admin.execute("""SELECT market_id FROM market m
                             WHERE NOT EXISTS (SELECT 1 FROM price_observation o WHERE o.market_id = m.market_id)
                             ORDER BY market_id LIMIT 1""").fetchone()[0]
    script2 = run_session(db_full, [
        (MENU, "4"), ("First market", str(quiet)), ("Second market", "Shashemene"), GROUP, NO_TRACE,
        # nothing to trace for a market without prices, so no 'show the source observations' question is asked
        (MENU, "2"), ("Market (WFP id or name)", str(quiet)), GROUP,
        (MENU, "6"), ("Market (blank = all markets)", str(quiet)), GROUP, ("Large-change threshold", "20")])
    t = script2.text
    evidence(f"empty database: {script.text.count('(no rows)')} x '(no rows)', '0 open case(s).' shown\n"
             f"market {quiet} has no prices: " + re.search(r"12 rows, \d+ month[^\n]*", t).group(0) + "; "
             + re.search(r"No change of the cheaper market[^\n]*", t).group(0) + "; "
             + re.search(r"\d+ change\(s\) found\.", t).group(0))
    assert "No change of the cheaper market was found in this selection." in t
    assert re.search(r"Detected changes\s+: 0\b", t) and re.search(r"Missing-price months\s+: 12\b", t)
    assert "12 rows, 12 month(s) with a missing price" in t
    assert "0 change(s) found." in t
    assert not re.search(r"\|\s+0\s+\|", t.split("PRICE HISTORY")[1].split("LARGE PRICE CHANGES")[0])   # no zero price shown


def test_review_workflow_through_the_menus(make_db, conns, evidence):
    """T-APP-07 The review workflow works end to end from the menus, including duplicates and a second resolution
    Expected: a High case is opened by searching market and month, a duplicate returns the same open case without creating another, the queue lists it, it is resolved once with one audit row, a second attempt says it is already resolved, and menus 10 and 11 show the audit and the decision.
    """
    name = make_db("full")
    admin = conns("admin", name)
    obs = observation_id(admin)
    open_steps = [(MENU, "7"), ("Observation id (blank", ""), ("Market (WFP id or name)", "Harar"), ("Month (YYYY-MM)", "2025-10"),
                  ("Observation id to review", str(obs)), ("Your name", "Saron"), ("Reason for the review", "Price fell from 5000 to 4500"),
                  ("Choice", "2")]
    dup_steps = [(MENU, "7"), ("Observation id (blank", str(obs)), ("Your name", "Someone Else"),
                 ("Reason for the review", "second report"), ("Choice", "1")]
    resolve = [(MENU, "9"), ("Case number to resolve", "1"), ("Choice", "2"), ("Reason for the decision", "Confirmed with the market report"),
               ("Your name", "Saron"), ("Resolve case", "y")]
    script = run_session(name, open_steps + dup_steps + [(MENU, "8")] + resolve + resolve + [(MENU, "10"), (MENU, "11")])
    t = script.text
    cases = admin.execute("SELECT case_id, status, priority, decision, resolved_by FROM review_case").fetchall()
    audits = admin.execute("SELECT case_id, action, decision, reviewer, db_user FROM review_audit").fetchall()
    evidence(f"cases in DB: {cases}\naudit rows in DB: {audits}\n"
             + re.search(r"Observation \d+ already has an open case[^\n]*", t).group(0) + "\n"
             + re.search(r"Not resolved again[^\n]*", t).group(0))
    assert "Review case #1 opened on observation" in t and "priority High" in t
    assert f"Observation {obs} already has an open case: #1" in t and "No new case was created." in t
    assert "1 open case(s)." in t
    assert "Case #1 resolved: 'Follow up' by Saron" in t
    assert "Not resolved again" in t and "No second audit record was written." in t
    assert [(c[0], c[1], c[2], c[3], c[4]) for c in cases] == [(1, "Resolved", "High", "Follow up", "Saron")]
    assert len(audits) == 1 and audits[0][:4] == (1, "RESOLVED", "Follow up", "Saron") and audits[0][4] == "emi_reviewer"
    audit_section = t.split("AUDIT HISTORY")[1].split("REVIEW CASES")[0]
    status_section = t.split("REVIEW CASES - status and decision")[1]
    assert "Follow up" in audit_section and "emi_reviewer" in audit_section
    assert "Resolved" in status_section and "Follow up" in status_section and "Confirmed with the market report" in status_section
    # the price observation itself was not touched by the review
    assert admin.execute("SELECT price FROM price_observation WHERE observation_id = %s", (obs,)).fetchone()[0] == 4500


def test_import_through_the_menu_is_repeatable(make_db, conns, evidence):
    """T-APP-08 Menu 1 imports into an empty database and a second run changes nothing
    Expected: declining imports nothing; the first run inserts 327 markets and 66125 observations (0 rejected) and refreshes the summary; the second run inserts 0, reports 66125 existing and keeps the review case and audit history.
    """
    name = make_db("empty")
    admin = conns("admin", name)
    run_session(name, [(MENU, "1"), ("Run the import now?", "n")])
    assert count(admin, "market") == 0
    first = run_session(name, [(MENU, "1"), ("Run the import now?", "y")]).text
    assert count(admin, "market") == 327 and count(admin, "price_observation") == 66125
    summary_rows = count(admin, "mv_series_monthly_summary")
    assert summary_rows > 0 and "monthly summary (materialized view) was refreshed" in first
    obs = observation_id(admin)
    run_session(name, [(MENU, "7"), ("Observation id (blank", str(obs)), ("Your name", "Saron"), ("Reason for the review", "keep me"),
                       ("Choice", "1"), (MENU, "9"), ("Case number to resolve", "1"), ("Choice", "1"), ("Reason for the decision", "fine"),
                       ("Your name", "Saron"), ("Resolve case", "y")])
    second = run_session(name, [(MENU, "1"), ("Run the import now?", "y")]).text
    evidence("first run : " + " | ".join(re.findall(r"(Inserted\s+: \d+|Rejected\s+: \d+)", first))
             + "\nsecond run: " + " | ".join(re.findall(r"(Inserted\s+: \d+|Already existing\s+: \d+|Rejected\s+: \d+)", second))
             + f"\nafter second run: observations={count(admin, 'price_observation')} cases={count(admin, 'review_case')} "
               f"audit rows={count(admin, 'review_audit')} summary rows={count(admin, 'mv_series_monthly_summary')}")
    assert re.search(r"Inserted\s+: 66125", first) and re.search(r"Rejected\s+: 0", first)
    assert re.search(r"Inserted\s+: 0", second) and re.search(r"Already existing\s+: 66125", second)
    assert count(admin, "price_observation") == 66125 and count(admin, "review_case") == 1 and count(admin, "review_audit") == 1
    assert count(admin, "mv_series_monthly_summary") == summary_rows


def test_sql_is_always_parameterised(evidence):
    """T-APP-09 Static check: no SQL text in src/ is built from user input
    Expected: every execute/query call in src/ receives a plain string literal as its SQL (no f-string, concatenation, % or .format), and the only pass-through is db.query itself.
    """
    problems, calls = [], 0
    for path in sorted((PROJECT_ROOT / "src").glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            name = node.func.attr
            if not node.args:
                continue                                                        # e.g. dict.copy()
            if name in ("execute", "copy"):
                sql_arg = node.args[0]
            elif name == "query":
                sql_arg = node.args[1] if len(node.args) > 1 else None       # query(conn, sql, params)
            else:
                continue
            calls += 1
            if isinstance(sql_arg, ast.Constant) and isinstance(sql_arg.value, str):
                continue
            if path.name == "db.py" and isinstance(sql_arg, ast.Name) and sql_arg.id == "sql":
                continue                                                        # db.query passes its own argument on
            problems.append(f"{path.name}:{node.lineno} {ast.unparse(node)[:80]}")
    evidence(f"{calls} SQL call sites checked in src/*.py; non-literal SQL: {problems or 'none'}")
    assert calls > 20, "the check found suspiciously few call sites"
    assert not problems, problems


def test_no_secrets_in_cli_output_or_example_file(db_full, evidence):
    """T-APP-10 The program never prints credentials and .env.example only holds placeholders
    Expected: the transcript of a full session contains none of the configured passwords; .env.example has no real password; .env is ignored by git.
    """
    known = secrets()
    text = run_session(db_full, [(MENU, "2"), ("Market (WFP id or name)", "Harar"), GROUP, NO_TRACE,
                                 (MENU, "8"), (MENU, "10")]).text
    example = (PROJECT_ROOT / ".env.example").read_text(encoding="utf-8")
    gitignore = (PROJECT_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    leaked = [v for v in known if v in text or v in example]
    passwords = re.findall(r"^EMI_\w*PASSWORD\s*=\s*(.*)$", example, flags=re.M)
    evidence(f"{len(known)} configured passwords checked against a {len(text)}-character transcript and .env.example: leaked={len(leaked)}\n"
             f".env.example password values: {passwords}\n.env ignored: {'.env' in gitignore}")
    assert known and not leaked
    assert passwords and all(p.startswith("change-me") for p in passwords)
    assert ".env" in gitignore
