#!/bin/sh
# Saves what cannot be made again:  ./backup.sh FOLDER
#   secrets.yaml     without salt and encryption key the rest is worth little  (keep this file private)
#   postgres.dump    people, projects, keys, prompts, datasets
#   clickhouse.zip   traces, observations, scores
#   objects.tar      pictures and files attached to traces, exports (raw copies of events are left out: only for retries)
# Not saved: Valkey (a queue, empty after seconds) and the logs (14 days, for looking back only).
set -eu
umask 077
cd "$(dirname "$0")"
. ./versions.env
[ $# = 1 ] || { echo "usage: backup.sh FOLDER" >&2; exit 2; }
case $1 in /*) ;; *) echo "give the whole path of the folder" >&2; exit 2;; esac
# One backup at a time, whatever the folder: all of them write the same file in ClickHouse. nightly.sh already holds
# this lock. Without flock (macOS) there is none.
if [ -z "${WATCH_BACKUP_LOCKED:-}" ] && command -v flock >/dev/null; then
  exec 9<"$HOME"
  flock -w "${WATCH_BACKUP_LOCK_WAIT:-600}" 9 || { echo "another backup is still running" >&2; exit 75; }
fi
out=$1/$(date +%Y%m%d-%H%M%S)
while [ -e "$out" ] || [ -e "$out.part" ]; do sleep 1; out=$1/$(date +%Y%m%d-%H%M%S); done
mkdir -p "$out.part"
k() { kubectl -n watch "$@"; }

for s in watch-secrets watch-projects; do k get secret "$s" -o go-template='apiVersion: v1
kind: Secret
metadata: {name: {{.metadata.name}}, namespace: watch}
data:
{{range $key, $v := .data}}  {{$key}}: {{$v}}
{{end}}---
'; done > "$out.part/secrets.yaml"
k exec statefulset/langfuse-postgresql -c postgresql -- pg_dump -U postgres -Fc langfuse > "$out.part/postgres.dump"
k exec statefulset/clickhouse -- sh -c 'rm -f /var/lib/clickhouse/backups/now.zip
  clickhouse-client --password "$CLICKHOUSE_PASSWORD" -q "BACKUP DATABASE default TO File('"'now.zip'"')" >&2'
k exec statefulset/clickhouse -- cat /var/lib/clickhouse/backups/now.zip > "$out.part/clickhouse.zip"
k exec statefulset/clickhouse -- rm -f /var/lib/clickhouse/backups/now.zip
./objects.sh get > "$out.part/objects.tar"

for f in secrets.yaml postgres.dump clickhouse.zip objects.tar; do
  [ -s "$out.part/$f" ] || { echo "$f is empty: this backup is not usable" >&2; exit 1; }
done
(cd "$out.part" && sha256sum secrets.yaml postgres.dump clickhouse.zip objects.tar > SHA256SUMS)
mv "$out.part" "$out"   # a folder without .part is a whole backup
echo "$out"
