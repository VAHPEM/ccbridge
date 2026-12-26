#!/bin/sh
# The backup container: the password from its mounted file into libpq's own file in memory (printf is the shell's own: no
# argument of any process holds it), then `barman cron` each minute: it keeps pg_receivewal running, files the WAL, forgets old backups.
set -eu
umask 077
mkdir -p /run/barman/none /backup/staging
printf '*:*:*:barman:%s\n' "$(cat /run/secrets/barman)" > /run/barman/pgpass
trap 'barman terminate-process store receive-wal || true; exit 0' TERM INT
while :; do
    barman cron || true
    sleep 60 & wait $! || true
done
