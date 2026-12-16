"""Import (or re-import) the two WFP CSV files as the 'importer' database role.

    python scripts/import_data.py
    python scripts/import_data.py --markets path/to/markets.csv --prices path/to/prices.csv

The import is repeatable: running it twice does not duplicate observations and
does not touch review cases, decisions or audit records.
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import psycopg

from src import config, db, importer


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--markets", type=Path, default=config.MARKETS_CSV)
    parser.add_argument("--prices", type=Path, default=config.PRICES_CSV)
    parser.add_argument("--no-checksum", action="store_true",
                        help="skip the SHA-256 check against the course snapshot (not recommended)")
    args = parser.parse_args()
    try:
        with db.connect("importer") as conn:
            for report in importer.run_full_import(conn, args.markets, args.prices,
                                                   verify_checksum=not args.no_checksum):
                print(importer.format_report(report))
    except (RuntimeError, psycopg.Error, importer.ImportFailure, OSError) as exc:
        print(f"IMPORT FAILED (nothing was saved): {db.describe_error(exc)}", file=sys.stderr)
        return 1
    print("Import finished; materialized view refreshed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
