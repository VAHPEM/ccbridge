#!/usr/bin/env bash
# A copy before each version, a check after it, and the way back, in a real cluster that is thrown away again.
#
#   ./versions.sh      needs docker, kubectl, git, curl; some minutes; ends with 1 when a line says FAIL
#
# The cluster (k3d) has a name and a kubeconfig of its own; the real cluster, its registry and your kubeconfig are not touched.
# It walks the table of docs/design/PRODUCTS-DEPLOY.md, section 4. Each case is a product of its own, so they run side by side.
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
PLACE=$(dirname "$HERE")
CLUSTER=products-try-$$
NODE=k3d-$CLUSTER-server-0
K3D_VERSION=v5.9.0
K3D_SHA256=06d8f25bc3a971c4eb29e0ff08429b180402db0f4dec838c9eac427e296800a0
K3S=rancher/k3s:$(sed -n 's/^VERSION=//p' "$PLACE/admin.sh" | tr + -)
POSTGRES=$(sed -n 's/^  image: \(.*postgres:.*\)/\1/p' "$PLACE/chart/product/values.yaml")
BEFORE=129c9b81c7cd611bd18df5e1866be38a86af2be9      # the last chart without all this (0.1.0)
CASES="copy full never changed changed-files wrong secret typo old old-files"

[ "$(id -u)" != 0 ] || { echo "not as root: the dumps belong to a user" >&2; exit 2; }
for tool in docker kubectl git curl; do command -v $tool > /dev/null || { echo "$tool is missing" >&2; exit 2; }; done
WORK=$(mktemp -d)
export KUBECONFIG=$WORK/kubeconfig PRODUCTS_DUMPS=$WORK/dumps
K3D=$WORK/k3d
THEN=$WORK/then                        # deploy/products of that commit
PIDS=()

finish() {
    trap - EXIT INT TERM
    [ ${#PIDS[@]} -eq 0 ] || kill "${PIDS[@]}" 2> /dev/null
    [ ! -x "$K3D" ] || "$K3D" cluster delete "$CLUSTER" > /dev/null 2>&1
    docker rmi $(for one in good never wrong changes; do echo "hello-try-$$:$one"; done) > /dev/null 2>&1
    chmod -R u+rwX "$WORK"; rm -rf "$WORK"
    if docker ps -aq --filter "name=$CLUSTER" 2> /dev/null | grep -q .; then echo "the cluster is still there: docker ps --filter name=$CLUSTER"; fi
}
trap finish EXIT
trap 'exit 130' INT TERM
stop() { echo "STOP $*" >&2; exit 2; }
k() { kubectl "$@"; }

# ---------------------------------------------------------------- the cases' own words

ok() {                                 # TEXT COMMAND...: one line, with the reason when it is not true
    local text=$1; shift
    if "$@"; then echo "PASS  $text"; else
        echo "FAIL  $text"; echo "      not true: $*" | cut -c1-300
        [ ! -s "$WORK/$NAME.out" ] || tail -n 14 "$WORK/$NAME.out" | cut -c1-300 | sed 's/^/      | /'
    fi
}
values() {                             # IMAGE [LINES]: the values file of $NAME
    printf 'image: hello-try-%s:%s\nhealth: /healthz\n%s\n' "$$" "$1" "${2:-}" > "$WORK/$NAME.yaml"
}
SLOW='startWithin: 100'                # the machine is busy with nine products; a version that is broken gets less
FAST='startWithin: 25'
CHECK='check: [python3, /app.py, check]'
FOLDER='database: {enabled: false}
files: {path: /data, dump: [python3, /app.py, save]}'
up() {                                 # [WORD]: ends with the exit code of products.sh
    timeout 600 "${PRODUCTS:-$PLACE/products.sh}" up "$NAME" "$WORK/$NAME.yaml" "$@" > "$WORK/$NAME.out" 2>&1
}
code() { local want=$1; shift; up "$@"; CODE=$?; [ $CODE = "$want" ] || { echo "exit $CODE, not $want" >> "$WORK/$NAME.out"; return 1; }; }
said() { grep -qE -- "$1" "$WORK/$NAME.out"; }
begins() { values good "${2:-$SLOW}${1:+
$1}"; ok "$NAME: a first installation runs, with nothing to copy" code 0; ok "$NAME: and it made no copy" [ -z "$(copies)" ]; }
uid() { k -n "$NAME" get pods -l role=app -o 'jsonpath={range .items[?(@.status.phase=="Running")]}{.metadata.uid}{"\n"}{end}'; }
image() { k -n "$NAME" get deployment app -o 'jsonpath={.spec.template.spec.containers[0].image}' | sed 's/.*://'; }
copies() { ls "$PRODUCTS_DUMPS/$NAME" 2> /dev/null | grep -E -- '-before\.(dump|files)$'; }
parts() { ls "$PRODUCTS_DUMPS/$NAME" | grep '\.part$'; }
sql() { k -n "$NAME" exec -i db-0 -- psql -U product -d product -qAt -c "$1"; }
visit() { k -n "$NAME" exec deployment/app -c app -- python3 -c 'import urllib.request as u; print(u.urlopen("http://127.0.0.1:8080").read().decode())' | sed -n 's/.*visit //p'; }
kept() {                               # what must never change: the volumes, their names and the password
    k -n "$NAME" get pvc -o 'jsonpath={range .items[*]}{.metadata.name} {.metadata.uid} {.spec.volumeName}{"\n"}{end}' | sort
    k -n "$NAME" get secret db -o 'jsonpath={.data.password}' --ignore-not-found
}
readable() {                           # the newest dump of before: whole, and with the visits in it
    local file; file=$(copies | grep dump | tail -n 1)
    [ -n "$file" ] && k -n "$NAME" exec -i db-0 -- pg_restore -f - < "$PRODUCTS_DUMPS/$NAME/$file" | grep -A2 '^COPY public.visit' | grep -q '^[0-9]'
}
readable_files() {
    local file; file=$(copies | grep files | tail -n 1)
    [ -n "$file" ] && k -n "$NAME" exec -i deployment/app -c app -- python3 -c '
import sqlite3, sys
open("/tmp/copy", "wb").write(sys.stdin.buffer.read())
print("visits", sqlite3.connect("/tmp/copy").execute("select count(*) from visit").fetchone()[0])' < "$PRODUCTS_DUMPS/$NAME/$file" | grep -q '^visits [1-9]'
}

# ---------------------------------------------------------------- the cases, a line of the table each

case_copy() {
    local pod
    begins "$CHECK"; pod=$(uid)
    values never "$FAST"
    chmod 500 "$PRODUCTS_DUMPS/$NAME"
    ok "1 copy fails (read-only folder): no upgrade, exit 1" code 1
    chmod 700 "$PRODUCTS_DUMPS/$NAME"
    ok "1 it is told" said 'NO COPY could be made'
    ok "1 the old pod is untouched" [ "$pod" = "$(uid)" ]
    ok "1 nothing half-made stays" [ -z "$(copies)$(parts)" ]
    sql "create table broken (a int); delete from pg_attribute where attrelid = 'broken'::regclass and attname = 'a'"
    ok "1 a broken database cannot be copied: no upgrade" code 1
    ok "1 and the old pod is untouched" [ "$pod" = "$(uid)" ]
    values good "$SLOW
$CHECK
env: {A: b}"
    ok "1 --without-copy still brings a repair" code 0 --without-copy
    ok "1 which is a new pod, without a copy" [ "$pod" != "$(uid)" -a -z "$(copies)" ]
}

case_full() {
    begins; visit > /dev/null
    docker exec "$NODE" sh -c "mount -t tmpfs -o size=4k,mode=777 full '$PRODUCTS_DUMPS/$NAME' && head -c 9000 /dev/zero > '$PRODUCTS_DUMPS/$NAME/fill'" 2> /dev/null
    ok "1 the folder of the dumps is full: no upgrade" code 1
    ok "1 and that is told" said 'IT IS FULL'
    docker exec "$NODE" umount "$PRODUCTS_DUMPS/$NAME"
    ok "1 with room again the same up goes through" code 0
    ok "1 and leaves a whole copy" readable
}

case_never() {
    local pod
    begins "$CHECK"; pod=$(uid)
    values never "$FAST
$CHECK"
    ok "2 the new version is never ready: the old one comes back, exit 3" code 3
    ok "2 it says so, and why" said 'WENT BACK'
    ok "2 the reason is there" said '503'
    ok "2 the old pod never stopped (no folder)" [ "$pod" = "$(uid)" ]
    ok "2 the old image runs" [ "$(image)" = good ]
    ok "2 the copy from before is whole" readable
}

case_changed() {
    begins "$CHECK"
    values changes "$FAST
$CHECK"
    ok "3 the new version changed the database and does not start; the old one answers wrong now: exit 4" code 4
    ok "3 it says that a person is needed" said 'NEEDS YOU'
    ok "3 the copy from before the change is whole" readable
}

case_changed_files() {
    begins "$FOLDER
$CHECK" 'startWithin: 45'
    values changes "$FAST
$FOLDER
$CHECK"
    ok "3 the old version does not start on the changed database either: down, exit 4" code 4
    ok "3 it says so" said "$NAME is DOWN and NEEDS YOU"
    ok "3 nothing was brought back by itself: the copy lies there" [ "$(copies | wc -l)" = 1 ]
    ok "3 the next up of a product that ran and is down: still down" code 4
    ok "3 and it copied what is there first" [ "$(copies | wc -l)" = 2 ]
}

case_wrong() {
    begins "$CHECK"
    values wrong "$SLOW
$CHECK"
    ok "4 ready but wrong: the check sees it, the old version comes back, exit 3" code 3
    ok "4 the old image runs" [ "$(image)" = good ]
    ok "4 and counts on" [ "$(visit)" -gt 0 ]
    values good "$SLOW
check:
  - python3
  - -c
  - |
    import os, socket, urllib.request
    urllib.request.urlopen(os.environ['APP_URL'] + '/healthz', timeout=10)
    for host, port in (('db', 5432), ('kubernetes.default.svc.cluster.local', 443), ('example.com', 443)):
        try:
            socket.create_connection((host, port), 3)
        except OSError:
            continue
        raise SystemExit(host + ' can be reached')"
    ok "4 a check reaches the product and nothing else" code 0
    values wrong "$SLOW"
    ok "4 without a check nobody notices: the wrong version stays, exit 0" code 0
}

case_secret() {
    local pod
    values good "$FAST
secrets: [{env: KEY, secret: mine, key: KEY}]"
    ok "a first installation without its secret: exit 4, and the product stays" code 4
    echo KEY=a | "$PLACE/products.sh" secret "$NAME" mine > "$WORK/$NAME.out" 2>&1
    k -n "$NAME" wait --for=condition=Available deployment/app --timeout=150s > /dev/null 2>&1
    visit > /dev/null; pod=$(uid)
    ok "and it starts when the secret is there" [ -n "$pod" ]
    values good "$SLOW
secrets: [{env: KEY, secret: mine, key: KEY}]
secretsRevision: \"2e1\""
    ok "another secretsRevision goes through" code 0
    ok "and it is a new pod" [ "$pod" != "$(uid)" ]
    ok "with a copy from before" readable
}

case_typo() {
    values no-such-tag "$FAST
$FOLDER"
    ok "a first installation with a wrong image name: exit 4" code 4
    values good "$SLOW
$FOLDER"
    ok "the repair goes through: no version ever ran, so there is nothing to copy" code 0
    ok "it says so" said "no version of $NAME ever ran"
    visit > /dev/null
    ok "the next up copies as always" code 0
    ok "and the copy is whole" readable_files
}

old_begins() {                         # LINES: a product with the chart and the products.sh of then; fails when there is none
    values good "$1"
    ok "$NAME: runs with the chart of then, visited and copied" old_runs
    [ -e "$WORK/$NAME.runs" ]
}
old_runs() {
    PRODUCTS=$THEN/products.sh code 0 && [ "$(visit)" -gt 0 ] && [ "$(visit)" -gt 1 ] \
        && "$THEN/products.sh" dump "$NAME" >> "$WORK/$NAME.out" 2>&1 && touch "$WORK/$NAME.runs"
}

old_goes_on() {                        # LINES READABLE
    local kept count nightly
    kept=$(kept); count=$(visit); nightly=$(ls "$PRODUCTS_DUMPS/$NAME")
    ok "$NAME: there is a copy of the night" [ -n "$nightly" ]
    values never "$FAST
$1"
    ok "$NAME: the first up with the new chart brings a broken version: the old chart comes back, exit 3" code 3
    ok "$NAME: it already made a copy, a whole one" "$2"
    ok "$NAME: volumes, their names and the password stay" [ "$kept" = "$(kept)" ]
    values good "$SLOW
$1
$CHECK"
    ok "$NAME: a good version goes through" code 0
    ok "$NAME: volumes, their names and the password stay" [ "$kept" = "$(kept)" ]
    ok "$NAME: the counter goes on" [ "$(visit)" -gt "$count" ]
    ok "$NAME: no copy is lost or renamed" [ -z "$(comm -23 <(echo "$nightly") <(ls "$PRODUCTS_DUMPS/$NAME"))" ]
    ok "$NAME: a copy for each new version" [ "$(copies | wc -l)" = 2 ]
}

case_old() { old_goes_on "" readable; }
case_old_files() { old_begins "$FOLDER" && old_goes_on "$FOLDER" readable_files; }

# ---------------------------------------------------------------- the cluster

begin=$SECONDS
mkdir -p "$PRODUCTS_DUMPS" "$THEN"
git -C "$PLACE" archive "$BEFORE" | tar -x -C "$THEN"      # started in a folder, git packs this folder only, without its path
[ -x "$THEN/products.sh" ] && [ -f "$THEN/chart/product/Chart.yaml" ] || stop "no deploy/products of commit $BEFORE here: git fetch"
curl -fsSL -o "$K3D" "https://github.com/k3d-io/k3d/releases/download/$K3D_VERSION/k3d-linux-amd64" || stop "cannot download k3d"
echo "$K3D_SHA256  $K3D" | sha256sum --check --status || stop "the checksum of k3d is wrong"
chmod +x "$K3D"

build() {
    docker build -q -t "hello-try-$$:good" "$PLACE/hello" > /dev/null || return 1
    for one in never wrong changes; do docker build -q --build-arg "HELLO_IS=$one" -t "hello-try-$$:$one" "$PLACE/hello" > /dev/null || return 1; done
    docker image inspect "$POSTGRES" > /dev/null 2>&1 || docker pull -q "$POSTGRES" > /dev/null
}
build & built=$!
port=$(python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')
"$K3D" cluster create "$CLUSTER" --image "$K3S" --no-lb --api-port "127.0.0.1:$port" --volume "$PRODUCTS_DUMPS:$PRODUCTS_DUMPS@server:0" \
    --k3s-arg "--disable=traefik,metrics-server,servicelb@server:0" --kubeconfig-update-default=false --kubeconfig-switch-context=false \
    --timeout 180s > "$WORK/k3d.log" 2>&1 || { tail -n 15 "$WORK/k3d.log"; stop "no cluster"; }
(umask 077; "$K3D" kubeconfig get "$CLUSTER" > "$KUBECONFIG") || stop "no kubeconfig"
wait $built || stop "the images cannot be built"
bring_in() { docker save "$@" 2> /dev/null | docker exec -i "$NODE" ctr -n k8s.io images import - > "$WORK/import.log" 2>&1; }
bring_in "hello-try-$$:good" "hello-try-$$:never" "hello-try-$$:wrong" "hello-try-$$:changes" || { tail -n 5 "$WORK/import.log"; stop "the images cannot be imported"; }
bring_in "$POSTGRES" || docker exec "$NODE" crictl pull "$POSTGRES" > /dev/null 2>&1 || stop "no $POSTGRES in the cluster"
for _ in $(seq 60); do k -n kube-system get deployment coredns > /dev/null 2>&1 && break; sleep 1; done
k -n kube-system wait --for=condition=Available deployment --all --timeout=120s > /dev/null || stop "the cluster does not come up"
echo "the cluster runs after $((SECONDS - begin)) s"

NAME=old                               # alone, because products.sh may still have to fetch helm
old_begins "" > "$WORK/old.begin" || { cat "$WORK/old.begin"; stop "the old version does not run, so there is nothing to take over"; }
for NAME in $CASES; do
    "case_${NAME//-/_}" > "$WORK/$NAME.lines" 2>&1 & PIDS+=($!)
done
wait "${PIDS[@]}"; PIDS=()
for NAME in $CASES; do echo; echo "== $NAME"; cat "$WORK/$NAME.begin" 2> /dev/null; cat "$WORK/$NAME.lines"; done | tee "$WORK/all"
echo
echo "5 it breaks an hour later, is slow or writes wrong data: by design nothing notices, so there is nothing to try"
echo "$(grep -c ^PASS "$WORK/all") PASS, $(grep -c ^FAIL "$WORK/all") FAIL, after $((SECONDS - begin)) s"
! grep -q ^FAIL "$WORK/all"
