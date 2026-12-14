"""Plain-text table formatting for the command line interface."""

import datetime as dt
from decimal import Decimal

MISSING = "MISSING"   # shown instead of a price that does not exist (never 0)


def format_value(value, none_text: str = "-") -> str:
    """Format one cell: dates, months, numbers and NULLs."""
    if value is None:
        return none_text
    if isinstance(value, Decimal):
        # 5000.00 -> 5000, 120.75 -> 120.75
        text = format(value, "f")
        if "." in text:
            text = text.rstrip("0").rstrip(".")
        return text
    if isinstance(value, dt.datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, dt.date):
        return value.isoformat()
    return str(value)


def month_label(value: dt.date | None) -> str:
    """2025-03-01 -> '2025-03'."""
    return value.strftime("%Y-%m") if value else "-"


def format_table(headers: list[str], rows: list[tuple], none_text: str = "-", max_width: int = 48) -> str:
    """Return an aligned text table.  Empty results get a clear message."""
    if not rows:
        return "(no rows)"
    cells = [[format_value(v, none_text) for v in row] for row in rows]
    cells = [[c if len(c) <= max_width else c[: max_width - 3] + "..." for c in row] for row in cells]
    widths = [max(len(h), *(len(r[i]) for r in cells)) for i, h in enumerate(headers)]
    line = "+-" + "-+-".join("-" * w for w in widths) + "-+"
    out = [line, "| " + " | ".join(h.ljust(w) for h, w in zip(headers, widths)) + " |", line]
    for r in cells:
        out.append("| " + " | ".join(c.ljust(w) for c, w in zip(r, widths)) + " |")
    out.append(line)
    return "\n".join(out)


def print_table(headers: list[str], rows: list[tuple], none_text: str = "-", out=print) -> None:
    out(format_table(headers, rows, none_text))
