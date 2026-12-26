#!/bin/sh
# The restore drill (docs/design/STORE.md 8), in a container that has the copy read-only and no way to the live server:
#   drill.sh RESTORE_POINT DATABASE < counts.sql     stdout: what the restored database answers; stderr: `drill: <step>`, programs' output
set -eu
umask 077
export PATH="$PATH:/usr/lib/postgresql/18/bin" PGHOST=/run/barman PGUSER=postgres
step() { echo "drill: $1" >&2; }
mkdir -p /run/barman/none
step "reading the base backup"
barman verify-backup store last-full >&2
barman verify-backup store latest >&2
step "restoring it"
# Without --skip-archive-wal it first files the pieces of the log that wait in streaming/, into the read-only copy; --get-wal finds them there too
barman restore --skip-archive-wal --target-name "$1" --target-action promote --get-wal --staging-path /drill/staging store latest /drill/data >&2
step "starting the restored server"
echo 'local all postgres trust' > /run/barman/hba.conf
postgres -D /drill/data -c listen_addresses= -c unix_socket_directories=/run/barman -c hba_file=/run/barman/hba.conf \
    -c hot_standby=off -c archive_mode=off -c shared_buffers=128MB > /run/barman/server.log 2>&1 &
until psql -XAtc 'SELECT 1' postgres > /dev/null 2>&1; do
    kill -0 $! 2> /dev/null || { grep -E 'FATAL|PANIC' /run/barman/server.log >&2 || tail -n 3 /run/barman/server.log >&2; exit 1; }
    sleep 0.2
done
step "counting its rows"
psql -XAtq -v ON_ERROR_STOP=1 "$2"
step "checking its tables and indexes"
pg_amcheck --all --install-missing --heapallindexed >&2
step "done"
