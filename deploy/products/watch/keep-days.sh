#!/bin/sh
# How long traces are kept, without Langfuse's paid retention: ClickHouse deletes rows by age, the object store its raw copies.
# install.sh runs it, so an update that brings a new table is covered too. Days: versions.env. Safe to run again.
set -eu
cd "$(dirname "$0")"
. ./versions.env
for d in "$TRACE_DAYS" "$FACTORY_DAYS" "$RAW_EVENT_DAYS"; do case $d in ''|0|*[!0-9]*) echo "days must be a whole number above 0" >&2; exit 2;; esac; done
# The rule for all rows covers the factory's too, so its own rule can only shorten the time.
[ "$FACTORY_DAYS" -le "$TRACE_DAYS" ] || { echo "FACTORY_DAYS ($FACTORY_DAYS) must not be above TRACE_DAYS ($TRACE_DAYS): nothing changed" >&2; exit 2; }
sql() { kubectl -n watch exec -i statefulset/clickhouse -- sh -c 'clickhouse-client --password "$CLICKHOUSE_PASSWORD" --multiquery'; }

keep() { # table column days [days for the project "factory"]
  have=$(echo "SELECT count() FROM system.tables WHERE database='default' AND name='$1'" | sql)
  [ "$have" = 1 ] || { echo "no table $1 in this version: skipped" >&2; return 0; }
  own=${4:+", toDate($2) + INTERVAL $4 DAY DELETE WHERE project_id = 'factory'"}
  like=${4:+", toDate($2) + toIntervalDay($4) WHERE project_id = ''factory''"}
  done_=$(echo "SELECT count() FROM system.tables WHERE database='default' AND name='$1' AND create_table_query LIKE '%TTL toDate($2) + toIntervalDay($3)$like%'" | sql)
  [ "$done_" = 1 ] || echo "ALTER TABLE default.$1 MODIFY TTL toDate($2) + INTERVAL $3 DAY DELETE$own" | sql
}
keep events_full start_time "$TRACE_DAYS" "$FACTORY_DAYS"
keep events_core start_time "$TRACE_DAYS" "$FACTORY_DAYS"
keep observations start_time "$TRACE_DAYS" "$FACTORY_DAYS"
keep traces timestamp "$TRACE_DAYS" "$FACTORY_DAYS"
keep scores timestamp "$TRACE_DAYS" "$FACTORY_DAYS"
keep blob_storage_file_log created_at "$RAW_EVENT_DAYS"

echo "fs.configure -locationPrefix=/buckets/langfuse/events/ -ttl=${RAW_EVENT_DAYS}d -apply" |
  kubectl -n watch exec -i deployment/langfuse-s3-all-in-one -- weed shell >/dev/null
echo "traces: $TRACE_DAYS days (factory: $FACTORY_DAYS), raw copies: $RAW_EVENT_DAYS days" >&2
