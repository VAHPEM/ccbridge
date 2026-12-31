#!/bin/sh
# In the machine, as root: PostgreSQL 18 in a container (socket only), Temporal and the worker as services that start with the machine.
# Every download is pinned; Temporal's sum is the one in the release's checksums.txt, the wheels' are PyPI's, the image goes by its digest.
set -eux
export DEBIAN_FRONTEND=noninteractive
V=1.33.0
SUM=71914205fa84166d34900eba3d7a4f0769051aef30578acfefb5e9a4676e89ff
IMAGE=postgres:18.7-trixie@sha256:5bf055c7e002b432aea71501b03b09c53097f68e4456a87529efb48637fae579
HERE=$(cd "$(dirname "$0")" && pwd)
again() { i=0; until "$@"; do i=$((i + 1)); [ $i -lt 5 ]; sleep 10; done; }

systemctl disable --now unattended-upgrades.service apt-daily.timer apt-daily-upgrade.timer || :
again apt-get -q update
apt-get -q -y -o DPkg::Lock::Timeout=300 install --no-install-recommends docker.io python3-venv curl openssl
systemctl enable --now docker
again docker pull -q "$IMAGE"

for u in pgstore temporal trial other; do id $u >/dev/null 2>&1 || useradd -r -m -s /bin/bash $u; done
install -d -m 0755 /opt/trial /opt/temporal /etc/temporal /etc/temporal/config
install -m 0644 "$HERE"/*.py /opt/trial/
install -d -m 0700 -o trial -g trial /srv/trial /srv/trial/jobs

# --- Temporal and the SDK
again curl -fsSL -m 900 -o /opt/temporal/t.tgz "https://github.com/temporalio/temporal/releases/download/v$V/temporal_${V}_linux_amd64.tar.gz"
echo "$SUM  /opt/temporal/t.tgz" | sha256sum -c -
tar -C /opt/temporal --no-same-owner -xzf /opt/temporal/t.tgz
python3 -m venv /opt/venv
again /opt/venv/bin/pip -q install --only-binary :all: --require-hashes -r "$HERE/requirements.txt"

# --- certificates: made here, never leave the machine. Two authorities: one for the server's own parts, one for callers.
K=/root/keys; install -d -m 0700 $K; cd $K
ca() { openssl req -x509 -newkey ed25519 -nodes -days 30 -subj "/CN=$1" -keyout $1.key -out $1.pem; }
leaf() { # name authority
  openssl req -newkey ed25519 -nodes -subj "/CN=$1" -addext "subjectAltName=DNS:temporal" -keyout $1.key -out $1.csr
  openssl x509 -req -in $1.csr -CA $2.pem -CAkey $2.key -CAcreateserial -days 30 -copy_extensions copy -out $1.pem; }
ca inside; ca callers; ca stranger
leaf node inside; leaf front callers; leaf worker callers; leaf foreign stranger
install -d -m 0700 -o temporal -g temporal /etc/temporal/keys
install -m 0600 -o temporal -g temporal inside.pem callers.pem node.pem node.key front.pem front.key /etc/temporal/keys/
install -d -m 0700 -o trial -g trial /srv/trial/keys
install -m 0600 -o trial -g trial callers.pem worker.pem worker.key /srv/trial/keys/
install -d -m 0755 /srv/other                      # what a second account could have made itself, and the authority's public half
install -m 0644 callers.pem foreign.pem foreign.key /srv/other/

# --- PostgreSQL: no network at all, its socket in a folder of the group `temporal`
PGU=$(id -u pgstore); PGG=$(id -g temporal)
install -d -m 0700 -o pgstore -g temporal /srv/pg /srv/pg/data
install -d -m 0750 -o pgstore -g temporal /run/pgtrial
echo "d /run/pgtrial 0750 pgstore temporal -" > /etc/tmpfiles.d/pgtrial.conf
(umask 077; openssl rand -hex 24 > /root/pgpass)
docker rm -f pg 2>/dev/null || :
docker run -d --name pg --network none --restart unless-stopped --user "$PGU:$PGG" --shm-size 256m --cap-drop ALL \
  --security-opt no-new-privileges:true -e POSTGRES_PASSWORD="$(cat /root/pgpass)" -e POSTGRES_INITDB_ARGS=--auth=scram-sha-256 \
  -v /srv/pg/data:/var/lib/postgresql -v /run/pgtrial:/run/pgtrial "$IMAGE" \
  postgres -c listen_addresses= -c unix_socket_directories=/var/run/postgresql,/run/pgtrial -c unix_socket_permissions=0770 \
  -c shared_preload_libraries=pg_stat_statements
i=0; until sh "$HERE/sql.sh" postgres 'select 1'; do i=$((i + 1)); [ $i -lt 120 ]; sleep 3; done
sh "$HERE/sql.sh" postgres 'create extension if not exists pg_stat_statements'
sh "$HERE/sql.sh" postgres "create role temporal login createdb password '$(cat /root/pgpass)'"

# --- the databases, by Temporal's own tool, and one configuration for each number of shards
tool() { (cd /opt/temporal && SQL_PASSWORD="$(cat /root/pgpass)" ./temporal-sql-tool --plugin postgres12_pgx --ep 127.0.0.1 --port 5432 --user temporal \
  --connect-attributes "host=/run/pgtrial" "$@"); }
for n in 4 512; do
  for part in temporal visibility; do
    db=t${n}_$part
    tool --db $db create-database
    tool --db $db setup-schema -v 0.0
    tool --db $db update-schema --schema-name postgresql/v12/$part
  done
  sed -e "s/@SHARDS@/$n/; s/@PASS@/$(cat /root/pgpass)/" "$HERE/temporal.yaml" > /etc/temporal/config/s$n.yaml
  chown temporal: /etc/temporal/config/s$n.yaml; chmod 0600 /etc/temporal/config/s$n.yaml
done
printf 'system.enableRingpopTLS:\n  - value: true\n' > /etc/temporal/dynamic.yaml
echo "SHARDS=s4" > /etc/temporal/current

cat > /etc/systemd/system/temporal.service <<U
[Unit]
After=docker.service network-online.target
Wants=network-online.target
StartLimitIntervalSec=0
[Service]
User=temporal
EnvironmentFile=/etc/temporal/current
ExecStart=/opt/temporal/temporal-server --config-file /etc/temporal/config/\${SHARDS}.yaml start
Restart=always
RestartSec=2
[Install]
WantedBy=multi-user.target
U
# KillMode=process: a restart of the worker must not take the runners with it (they stand in its control group)
cat > /etc/systemd/system/trial-worker@.service <<U
[Unit]
After=temporal.service
StartLimitIntervalSec=0
[Service]
User=trial
ExecStart=/opt/venv/bin/python /opt/trial/worker.py
KillMode=process
Restart=always
RestartSec=2
[Install]
WantedBy=multi-user.target
U
systemctl daemon-reload
systemctl enable --now temporal.service
/opt/venv/bin/python /opt/trial/drive.py namespace
systemctl enable --now trial-worker@1.service
