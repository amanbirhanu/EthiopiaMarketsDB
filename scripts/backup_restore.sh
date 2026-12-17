#!/usr/bin/env bash
# Logical backup (pg_dump) and restore (pg_restore) into a SECOND database, then verification.
#
#   bash scripts/backup_restore.sh
#
# Reads the connection settings from .env (or the environment). Exit code 0 = every check passed.
# This is a LOGICAL backup: it stores SQL objects and rows. It is not WAL-based crash recovery
# (see docs/final report section "Recovery" and scripts/crash_recovery_demo.sh).
set -euo pipefail

cd "$(dirname "$0")/.."
# Load .env, but let variables that are already set in the environment win.
if [ -f .env ]; then
    while IFS='=' read -r key value; do
        case "$key" in ''|\#*) continue ;; esac
        if [ -z "${!key+x}" ]; then export "$key=$value"; fi
    done < .env
fi

HOST="${EMI_DB_HOST:-localhost}"; PORT="${EMI_DB_PORT:-5432}"
ADMIN="${EMI_ADMIN_USER:-postgres}"
SRC="${EMI_DB_NAME:-ethiomarket}"
DST="${SRC}_restored"
DUMP="backups/${SRC}_$(date +%Y%m%d_%H%M%S).dump"
export PGPASSWORD="${EMI_ADMIN_PASSWORD:?EMI_ADMIN_PASSWORD is not set}"

PSQL=(psql -h "$HOST" -p "$PORT" -U "$ADMIN" -v ON_ERROR_STOP=1 -X -q -At)
FAILED=0
check() {   # check "description" "value in source" "value in restored copy"
    if [ "$2" == "$3" ]; then echo "PASS  $1 (source=$2, restored=$3)"; else echo "FAIL  $1 (source=$2, restored=$3)"; FAILED=1; fi
}

mkdir -p backups
echo "== 1. pg_dump (custom format) of '$SRC' -> $DUMP"
pg_dump -h "$HOST" -p "$PORT" -U "$ADMIN" -Fc -f "$DUMP" "$SRC"
ls -l "$DUMP"

echo "== 2. create the second database '$DST' and pg_restore into it"
"${PSQL[@]}" -d postgres -c "DROP DATABASE IF EXISTS \"$DST\" WITH (FORCE)" -c "CREATE DATABASE \"$DST\""
pg_restore -h "$HOST" -p "$PORT" -U "$ADMIN" -d "$DST" --exit-on-error "$DUMP"
# A plain pg_restore into an existing database does not restore database-level privileges (CONNECT).
# They are kept in a function that is part of the dump; re-apply them:
"${PSQL[@]}" -d "$DST" -c "SELECT grant_database_access()" >/dev/null

echo "== 3. compare row counts"
for t in market commodity import_batch import_rejection price_observation review_case review_audit mv_series_monthly_summary; do
    check "rows in $t" "$("${PSQL[@]}" -d "$SRC" -c "SELECT count(*) FROM $t")" "$("${PSQL[@]}" -d "$DST" -c "SELECT count(*) FROM $t")"
done

echo "== 4. compare the review history query output"
HISTORY="SELECT case_id, status, priority, observation_id, reason, decision, decision_reason, resolved_by, resolved_at FROM v_review_history ORDER BY case_id"
AUDIT="SELECT audit_id, case_id, action, decision, reviewer, db_user, action_at FROM v_audit_history ORDER BY audit_id"
check "review history (md5 of output)" "$("${PSQL[@]}" -d "$SRC" -c "$HISTORY" | md5sum | cut -d' ' -f1)" "$("${PSQL[@]}" -d "$DST" -c "$HISTORY" | md5sum | cut -d' ' -f1)"
check "audit history (md5 of output)"  "$("${PSQL[@]}" -d "$SRC" -c "$AUDIT"   | md5sum | cut -d' ' -f1)" "$("${PSQL[@]}" -d "$DST" -c "$AUDIT"   | md5sum | cut -d' ' -f1)"
echo "-- review history in the restored database:"
"${PSQL[@]}" -d "$DST" -F ' | ' -c "$HISTORY"

echo "== 5. important constraints and database objects were restored"
check "constraints (PK/FK/UNIQUE/CHECK)" "$("${PSQL[@]}" -d "$SRC" -c "SELECT count(*) FROM pg_constraint WHERE connamespace='public'::regnamespace")" "$("${PSQL[@]}" -d "$DST" -c "SELECT count(*) FROM pg_constraint WHERE connamespace='public'::regnamespace")"
check "constraint names"                 "$("${PSQL[@]}" -d "$SRC" -c "SELECT string_agg(conname, ',' ORDER BY conname) FROM pg_constraint WHERE connamespace='public'::regnamespace" | md5sum | cut -d' ' -f1)" "$("${PSQL[@]}" -d "$DST" -c "SELECT string_agg(conname, ',' ORDER BY conname) FROM pg_constraint WHERE connamespace='public'::regnamespace" | md5sum | cut -d' ' -f1)"
check "indexes (incl. partial unique one-open-case index)" "$("${PSQL[@]}" -d "$SRC" -c "SELECT string_agg(indexname, ',' ORDER BY indexname) FROM pg_indexes WHERE schemaname='public'" | md5sum | cut -d' ' -f1)" "$("${PSQL[@]}" -d "$DST" -c "SELECT string_agg(indexname, ',' ORDER BY indexname) FROM pg_indexes WHERE schemaname='public'" | md5sum | cut -d' ' -f1)"
check "user triggers"                    "$("${PSQL[@]}" -d "$SRC" -c "SELECT string_agg(tgname, ',' ORDER BY tgname) FROM pg_trigger WHERE NOT tgisinternal" | md5sum | cut -d' ' -f1)" "$("${PSQL[@]}" -d "$DST" -c "SELECT string_agg(tgname, ',' ORDER BY tgname) FROM pg_trigger WHERE NOT tgisinternal" | md5sum | cut -d' ' -f1)"
check "views + materialized views"       "$("${PSQL[@]}" -d "$SRC" -c "SELECT count(*) FROM pg_views WHERE schemaname='public'")/$("${PSQL[@]}" -d "$SRC" -c "SELECT count(*) FROM pg_matviews WHERE schemaname='public'")" "$("${PSQL[@]}" -d "$DST" -c "SELECT count(*) FROM pg_views WHERE schemaname='public'")/$("${PSQL[@]}" -d "$DST" -c "SELECT count(*) FROM pg_matviews WHERE schemaname='public'")"
check "functions (reports, triggers, grant_database_access)"    "$("${PSQL[@]}" -d "$SRC" -c "SELECT count(*) FROM pg_proc WHERE pronamespace='public'::regnamespace")" "$("${PSQL[@]}" -d "$DST" -c "SELECT count(*) FROM pg_proc WHERE pronamespace='public'::regnamespace")"
check "database CONNECT privileges (ACL, source vs restored)" "$("${PSQL[@]}" -d postgres -c "SELECT replace(datacl::text, '$SRC', 'DB') FROM pg_database WHERE datname = '$SRC'")" "$("${PSQL[@]}" -d postgres -c "SELECT replace(datacl::text, '$DST', 'DB') FROM pg_database WHERE datname = '$DST'")"
check "table privileges (grants)"        "$("${PSQL[@]}" -d "$SRC" -c "SELECT count(*) FROM information_schema.role_table_grants WHERE table_schema='public' AND grantee LIKE 'emi\_%'")" "$("${PSQL[@]}" -d "$DST" -c "SELECT count(*) FROM information_schema.role_table_grants WHERE table_schema='public' AND grantee LIKE 'emi\_%'")"

echo "== 6. restored triggers and constraints still enforce the rules"
if "${PSQL[@]}" -d "$DST" -c "UPDATE price_observation SET price = price + 1 WHERE observation_id = (SELECT min(observation_id) FROM price_observation)" 2>/dev/null; then
    echo "FAIL  source observation could be modified in the restored database"; FAILED=1
else
    echo "PASS  modifying a source observation is rejected in the restored database"
fi
# TRUNCATE is guarded by a statement-level trigger, so this check also works when the audit table is empty
# (a row-level DELETE guard cannot fire when there are no rows).
if "${PSQL[@]}" -d "$DST" -c "TRUNCATE review_audit" 2>/dev/null; then
    echo "FAIL  audit rows could be truncated in the restored database"; FAILED=1
else
    echo "PASS  truncating the audit table is rejected in the restored database"
fi
if [ "$("${PSQL[@]}" -d "$DST" -c "SELECT count(*) FROM review_audit")" -gt 0 ]; then
    if "${PSQL[@]}" -d "$DST" -c "DELETE FROM review_audit" 2>/dev/null; then
        echo "FAIL  audit rows could be deleted in the restored database"; FAILED=1
    else
        echo "PASS  deleting audit rows is rejected in the restored database"
    fi
fi

echo
if [ "$FAILED" -eq 0 ]; then echo "BACKUP AND RESTORE VERIFIED"; else echo "VERIFICATION FAILED"; exit 1; fi
