#!/bin/sh
# sql.sh DATABASE STATEMENT: as the superuser, inside the container
exec docker exec -e PGPASSWORD="$(cat /root/pgpass)" pg psql -X -A -t -v ON_ERROR_STOP=1 -U postgres -d "$1" -c "$2"
