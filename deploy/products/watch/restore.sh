#!/bin/sh
# Puts a backup back:  ./restore.sh --replace-everything FOLDER/20261225-030000
# Everything Langfuse holds now is replaced. On a new machine it installs first, with the saved secrets.
set -eu
cd "$(dirname "$0")"
[ $# = 2 ] && [ "$1" = --replace-everything ] || { echo "usage: restore.sh --replace-everything FOLDER" >&2; exit 2; }
from=$2
(cd "$from" && sha256sum -c SHA256SUMS >/dev/null) || { echo "the backup is damaged or not whole: nothing changed" >&2; exit 1; }
k() { kubectl -n watch "$@"; }

kubectl get namespace watch >/dev/null 2>&1 || kubectl create namespace watch >/dev/null
if k get secret watch-secrets >/dev/null 2>&1; then
  key() { sed -n 's/^  encryption-key: //p'; }
  now=$(k get secret watch-secrets -o go-template='{{range $key, $v := .data}}  {{$key}}: {{$v}}
{{end}}' | key)
  [ "$now" = "$(key < "$from/secrets.yaml")" ] || {
    echo "this installation has other secrets than the backup: remove the namespace watch first" >&2; exit 1; }
else
  kubectl create -f "$from/secrets.yaml" >/dev/null
fi
./install.sh

k scale deployment/langfuse-web deployment/langfuse-worker --replicas=0 >/dev/null
k wait --for=delete pod -l 'app in (web,worker)' --timeout=3m >/dev/null
k exec -i statefulset/langfuse-postgresql -c postgresql -- sh -c '
  psql -q -U postgres -d postgres -c "DROP DATABASE IF EXISTS langfuse WITH (FORCE)" -c "CREATE DATABASE langfuse OWNER langfuse" &&
  pg_restore -U postgres -d langfuse --exit-on-error' < "$from/postgres.dump"
k exec -i statefulset/clickhouse -- sh -c 'mkdir -p /var/lib/clickhouse/backups && cat > /var/lib/clickhouse/backups/back.zip' < "$from/clickhouse.zip"
k exec statefulset/clickhouse -- sh -c 'clickhouse-client --password "$CLICKHOUSE_PASSWORD" --multiquery -q "
  DROP DATABASE IF EXISTS default SYNC; RESTORE DATABASE default FROM File('"'back.zip'"')" >&2 && rm -f /var/lib/clickhouse/backups/back.zip'
./objects.sh put < "$from/objects.tar"
k scale deployment/langfuse-web deployment/langfuse-worker --replicas=1 >/dev/null
k rollout status deployment/langfuse-web --timeout=10m >&2
k rollout status deployment/langfuse-worker --timeout=10m >&2
# The old databases do not know the projects made and the days set since the backup: again, on what is there now.
./keep-days.sh
./project.sh
echo "restored from $from" >&2
