# Barman beside ccbridge's store (docs/design/STORE.md 8): the server's own image, so pg_receivewal, pg_basebackup and
# pg_combinebackup are its version, plus the package barman. The password is not in it: the container reads it from a mounted file.
FROM postgres:18.7-trixie@sha256:5bf055c7e002b432aea71501b03b09c53097f68e4456a87529efb48637fae579
RUN apt-get update && apt-get install -y --no-install-recommends barman && rm -rf /var/lib/apt/lists/*
# barman runs only as the user its settings name (default: barman): that name gets the user id the container runs with
ARG STORE_UID
RUN usermod -o -u "${STORE_UID:?}" barman
COPY barman.conf /etc/barman.conf
COPY run.sh drill.sh /usr/local/bin/
ENV HOME=/run/barman PGPASSFILE=/run/barman/pgpass
ENTRYPOINT []
CMD ["sh", "/usr/local/bin/run.sh"]
