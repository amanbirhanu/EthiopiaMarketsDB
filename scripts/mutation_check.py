"""Mutation check: prove that the tests can fail.

Temporarily breaks the report SQL in four ways (one at a time), runs the report and group-rule
tests, and shows which tests turn red.  database/07_reports.sql is ALWAYS restored afterwards.

    python scripts/mutation_check.py            # prints the table; --write saves docs/evidence/mutation_check.txt
"""

import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TARGET = ROOT / "database" / "07_reports.sql"

MUTATIONS = {
    "M1 large changes: drop the consecutive-month check": (
        "    WHERE   l.prev_month = (l.obs_month - interval '1 month')::date        -- consecutive calendar months only\n      AND   l.prev_price > 0",
        "    WHERE   l.prev_month IS NOT NULL\n      AND   l.prev_price > 0"),
    "M2 group rule: report a change when the cheaper market is the SAME": (
        "      AND   l.cheaper_market_id <> l.prev_cheaper_id                 -- the cheaper market changed",
        "      AND   l.cheaper_market_id = l.prev_cheaper_id"),
    "M3 group rule: ignore ties (equal prices counted as a normal comparison)": (
        "                     WHEN a.price = b.price                   THEN 'EQUAL'\n", ""),
    "M4 price history: INNER JOIN instead of LEFT JOIN (drops missing months)": (
        "    LEFT JOIN price_observation o\n            ON  o.market_id    = mk.market_id",
        "    JOIN price_observation o\n            ON  o.market_id    = mk.market_id"),
}


def main() -> int:
    original = TARGET.read_text(encoding="utf-8")
    backup = Path(tempfile.mkdtemp()) / "07_reports.sql.orig"
    shutil.copyfile(TARGET, backup)
    lines = ["Mutation check: each deliberate bug in database/07_reports.sql must make tests fail", ""]
    try:
        for name, (old, new) in MUTATIONS.items():
            if old not in original:
                lines.append(f"{name}\n   -> SKIPPED: the SQL text to mutate was not found (file changed?)")
                continue
            TARGET.write_text(original.replace(old, new, 1), encoding="utf-8")
            run = subprocess.run([sys.executable, "-m", "pytest", "tests/test_group_rule.py", "tests/test_reports.py",
                                  "-q", "--no-header", "-p", "no:cacheprovider"], cwd=ROOT, capture_output=True, text=True)
            failed = sorted(set(re.findall(r"FAILED tests/\S+::(\S+)", run.stdout)))
            lines.append(f"{name}\n   -> {len(failed)} test(s) failed: {', '.join(failed)}")
    finally:
        shutil.copyfile(backup, TARGET)
    restored = TARGET.read_text(encoding="utf-8") == original
    lines += ["", f"database/07_reports.sql restored byte-for-byte: {restored}"]
    text = "\n".join(lines)
    print(text)
    if "--write" in sys.argv:
        out = ROOT / "docs" / "evidence" / "mutation_check.txt"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text + "\n", encoding="utf-8")
    return 0 if restored else 1


if __name__ == "__main__":
    sys.exit(main())
