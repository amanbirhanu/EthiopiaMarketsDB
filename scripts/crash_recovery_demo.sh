#!/usr/bin/env bash
# WAL crash-recovery demonstration (NOT a backup/restore: compare scripts/backup_restore.sh).
#
# What it does, on a throw-away copy of the database:
#   1. CHECKPOINT, so everything written so far is safely in the data files.
#   2. Resolve a review case and COMMIT (the audit row is written in the same transaction).
#   3. Crash the server:  pg_ctl stop -m immediate  (no shutdown checkpoint, like a power cut).
#   4. Start it again.  PostgreSQL replays the write-ahead log (WAL) from the last checkpoint.
#   5. Show that the committed resolution and its audit record are still there.
#
# This needs control of the PostgreSQL server process, so it only works on a server you run yourself:
#   PGDATA=/path/to/data PG_LOG=/path/to/server.log [PG_RUN_AS="runuser -u postgres --"] \
#       bash scripts/crash_recovery_demo.sh
# It restarts the whole cluster: do not run it on a server other people are using.
set -euo pipefail

cd "$(dirname "$0")/.."
# Load .env, but let variables that are already set in the environment win.
if [ -f .env ]; then
    while IFS='=' read -r key value; do
        case "$key" in ''|\#*) continue ;; esac
        if [ -z "${!key+x}" ]; then export "$key=$value"; fi
    done < .env
fi

export PYTHONPATH="$PWD${PYTHONPATH:+:$PYTHONPATH}"     # so the embedded Python can import src/
PGDATA="${PGDATA:?set PGDATA to the data directory of your local PostgreSQL cluster}"
PG_LOG="${PG_LOG:?set PG_LOG to the server log file}"
PG_RUN_AS="${PG_RUN_AS:-}"                      # e.g. "runuser -u postgres --" when the cluster belongs to another OS user
PG_BIN="${PG_BIN:-$(dirname "$(command -v pg_ctl 2>/dev/null || echo /usr/lib/postgresql/16/bin/pg_ctl)")}"

HOST="${EMI_DB_HOST:-localhost}"; PORT="${EMI_DB_PORT:-5432}"; ADMIN="${EMI_ADMIN_USER:-postgres}"
SRC="${EMI_DB_NAME:-ethiomarket}"; DEMO="emi_crash_demo"
export PGPASSWORD="${EMI_ADMIN_PASSWORD:?EMI_ADMIN_PASSWORD is not set}"
PSQL=(psql -h "$HOST" -p "$PORT" -U "$ADMIN" -v ON_ERROR_STOP=1 -X -q)

echo "== 0. throw-away copy of '$SRC' -> '$DEMO'"
"${PSQL[@]}" -d postgres -c "DROP DATABASE IF EXISTS $DEMO WITH (FORCE)" -c "CREATE DATABASE $DEMO TEMPLATE $SRC"

echo "== 1. CHECKPOINT, then note the log position"
"${PSQL[@]}" -d "$DEMO" -c "CHECKPOINT"
$PG_RUN_AS "$PG_BIN/pg_controldata" "$PGDATA" | grep -E "Latest checkpoint's REDO location|Database cluster state"

echo "== 2. resolve a case through the application code and COMMIT"
python3 - "$DEMO" <<'PY'
import sys
from src import db, review
dbname = sys.argv[1]
with db.connect("reviewer", dbname) as conn:
    obs = conn.execute("SELECT observation_id FROM price_observation WHERE market_id = 488 AND obs_date = '2025-03-15' AND commodity_id = 67").fetchone()[0]
    case = review.open_case(conn, obs, "crash-recovery demonstration", "High", "Demo Reviewer")
    review.resolve_case(conn, case.case_id, "Keep", "resolved just before the simulated crash", "Demo Reviewer")
    print(f"committed: case #{case.case_id} resolved; WAL position now:",
          conn.execute("SELECT pg_current_wal_lsn()").fetchone()[0])
PY

echo "== 3. CRASH: pg_ctl stop -m immediate (no shutdown checkpoint)"
$PG_RUN_AS "$PG_BIN/pg_ctl" -D "$PGDATA" stop -m immediate
$PG_RUN_AS "$PG_BIN/pg_controldata" "$PGDATA" | grep -E "Database cluster state"

echo "== 4. start the server again: automatic recovery replays the WAL"
LINES_BEFORE=$(wc -l < "$PG_LOG")
$PG_RUN_AS "$PG_BIN/pg_ctl" -D "$PGDATA" -l "$PG_LOG" -w start
tail -n +"$((LINES_BEFORE + 1))" "$PG_LOG" | grep -E "not properly shut down|automatic recovery|redo starts|redo done|ready to accept" || true

echo "== 5. the committed resolution and its audit record survived"
"${PSQL[@]}" -d "$DEMO" -c "SELECT case_id, status, decision, resolved_by FROM review_case ORDER BY case_id DESC LIMIT 1" \
                          -c "SELECT audit_id, case_id, action, decision, reviewer, db_user FROM review_audit ORDER BY audit_id DESC LIMIT 1"
SURVIVED=$("${PSQL[@]}" -d "$DEMO" -At -c "SELECT count(*) FROM review_case c JOIN review_audit a USING (case_id) WHERE c.reason = 'crash-recovery demonstration' AND c.status = 'Resolved'")
"${PSQL[@]}" -d postgres -c "DROP DATABASE $DEMO WITH (FORCE)"
if [ "$SURVIVED" = "1" ]; then echo "CRASH RECOVERY VERIFIED: resolution and audit record present after the crash"; else echo "FAILED"; exit 1; fi
