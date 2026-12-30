#!/bin/sh
# In the machine, as root: the distribution's packages and the server's image, which the trial needs. Again: nothing to do.
set -eux
export DEBIAN_FRONTEND=noninteractive
if [ ! -f /root/packages-done ]; then
systemctl disable --now unattended-upgrades.service apt-daily.timer apt-daily-upgrade.timer || :
i=0; until apt-get -q update; do i=$((i + 1)); [ $i -lt 5 ]; sleep 10; done
apt-get -q -y -o DPkg::Lock::Timeout=300 install --no-install-recommends docker.io docker-compose-v2 docker-buildx git python3-venv python3-pip bubblewrap openssh-client sudo
systemctl enable --now docker
image=$(sed -n 's/^ *image: *\(postgres:[^ ]*\)$/\1/p' /root/trial/deploy/postgres/compose.yaml)
i=0; until docker pull -q "$image"; do i=$((i + 1)); [ $i -lt 5 ]; sleep 10; done
touch /root/packages-done
fi
[ ! -f /root/barman-done ] || exit 0
# Barman's packages, kept as a layer that each later build of its image takes (another user id comes after them)
i=0; until docker build -q --build-arg STORE_UID=1000 -t trial-barman /root/trial/deploy/postgres/barman; do i=$((i + 1)); [ $i -lt 5 ]; sleep 10; done
touch /root/barman-done
