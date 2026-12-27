#!/usr/bin/env bash
# `ship`, Flux and the way back, in a real cluster that is thrown away again.
#
#   ./flux.sh          needs docker, kubectl, git, curl, python3; some minutes; ends with 1 when a line says FAIL
#
# The cluster (k3d), its registry, the notes, the keys and the receiver of the alerts are its own; the real ones are not touched.
# It walks the table of docs/design/PRODUCTS-DEPLOY.md, section 4, with merges, then the takeover, `back`, `auto` and the rest.
# Not the real thing here: Grype (a stand-in that finds a hole when the image says `hole=yes`), and the address of the API.
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
CLUSTER=products-flux-$$
NODE=k3d-$CLUSTER-server-0
K3D_VERSION=v5.9.0
K3D_SHA256=06d8f25bc3a971c4eb29e0ff08429b180402db0f4dec838c9eac427e296800a0
K3S=rancher/k3s:$(sed -n 's/^VERSION=//p' "$HERE/../admin.sh" | tr + -)
POSTGRES=$(sed -n 's/^  image: \(.*postgres:.*\)/\1/p' "$HERE/../chart/product/values.yaml")
CASES="copy never changed changed-files wrong secret back push auto old old-files"
CONTROLLERS="source-controller kustomize-controller helm-controller"

[ "$(id -u)" != 0 ] || { echo "not as root: the dumps belong to a user" >&2; exit 2; }
for tool in docker kubectl git curl python3; do command -v $tool > /dev/null || { echo "$tool is missing" >&2; exit 2; }; done
WORK=$(mktemp -d); mkdir "$WORK/tmp"; MEMORY=$(mktemp -d /dev/shm/products-try-XXXXXX) || exit 2
P=$WORK/place/products.sh              # a copy, because the address of the API is another one here
K3D=$WORK/k3d
read -r API_PORT PORT ALERTS_PORT < <(python3 -c '
import socket
all = [socket.create_server(("127.0.0.1", 0)) for _ in range(3)]
print(*[one.getsockname()[1] for one in all])')
export KUBECONFIG=$WORK/kubeconfig PRODUCTS_SHARE=$WORK/share PRODUCTS_DUMPS=$WORK/dumps PRODUCTS_REGISTRY=localhost:$PORT \
    PRODUCTS_GRYPE=$HERE/beside.py PRODUCTS_ALERTS=http://127.0.0.1:$ALERTS_PORT BUILDX_NO_DEFAULT_ATTESTATIONS=1
PIDS=(); BESIDE=()

finish() {
    trap - EXIT INT TERM
    [ ${#PIDS[@]} -eq 0 ] || kill "${PIDS[@]}" 2> /dev/null
    [ ${#BESIDE[@]} -eq 0 ] || kill "${BESIDE[@]}" 2> /dev/null
    [ ! -x "$K3D" ] || TMPDIR=$WORK/tmp "$K3D" cluster delete "$CLUSTER" > /dev/null 2>&1
    docker images --format '{{.Repository}}:{{.Tag}}' | grep -E "^(localhost:$PORT/|hello-flux-$$:)" | xargs -r docker rmi > /dev/null 2>&1
    chmod -R u+rwX "$WORK"; rm -rf "$WORK" "$MEMORY"
    if docker ps -aq --filter "name=$CLUSTER" 2> /dev/null | grep -q .; then echo "the cluster is still there: docker ps --filter name=$CLUSTER"; fi
}
trap finish EXIT
trap 'exit 130' INT TERM
stop() { echo "STOP $*" >&2; exit 2; }
k() { kubectl "$@"; }

# ---------------------------------------------------------------- the cases' own words

ok() {                                 # TEXT COMMAND...: one line; when it is not true, with all that explains it, and gives 1
    local text=$1; shift
    if "$@"; then echo "PASS  $NAME: $text"; else
        echo "FAIL  $NAME: $text"; echo "      not true: $*" | cut -c1-300
        { [ ! -s "$WORK/$NAME.out" ] || tail -n 14 "$WORK/$NAME.out"; [ "$NAME" = flux ] || python3 "$HERE/beside.py" explain "$NAME" "$PRODUCTS_SHARE"; } 2>&1 | cut -c1-400 | sed 's/^/      | /'
        return 1
    fi
}
not() { ! "$@"; }
quietly() { "$@" > "$WORK/$NAME.out" 2>&1; }
SLOW='startWithin: 120'                # the machine is busy with many products; a version that is broken gets less
FAST='startWithin: 25'
CHECK='check: [python3, /app.py, check]'
FOLDER='database: {enabled: false}
files: {path: /data, dump: [python3, /app.py, save]}'
KEY='secrets: [{env: KEY, secret: mine, key: KEY}]'

merge() {                              # IMAGE [LINES [LINE_OF_THE_DOCKERFILE]]: a new commit on main; HEAD is its name
    local repo=$WORK/repo/$NAME
    COUNT=$((${COUNT:-0} + 1))
    [ -d "$repo" ] || git init -q -b main "$repo"
    mkdir -p "$repo/deploy"
    printf 'FROM hello-flux-%s:%s\nLABEL version=%s-%s\n%s\n' "$$" "$1" "$NAME" "$COUNT" "${3:-}" > "$repo/Dockerfile"
    printf 'health: /healthz\n%s\n' "${2:-$SLOW}" > "$repo/deploy/values.yaml"
    git -C "$repo" add -A && git -C "$repo" -c user.name=trial -c user.email=trial@example.invalid -c commit.gpgsign=false commit -qm "$1"
    HEAD=$(git -C "$repo" rev-parse --short=12 HEAD)
}
seal() {                               # VALUE: the product's encrypted file gets this value for KEY; as a person does it
    local repo=$WORK/repo/$NAME
    [ -d "$repo" ] || git init -q -b main "$repo"
    [ -f "$repo/.sops.yaml" ] || printf 'creation_rules:\n  - path_regex: (^|/)deploy/secrets\\.sops\\.yaml$\n    encrypted_regex: ^(data|stringData)$\n    age: %s,%s\n' \
        "$PERSON" "$MACHINE" > "$repo/.sops.yaml"
    (cd "$repo" && XDG_CONFIG_HOME=$WORK/config XDG_RUNTIME_DIR=$MEMORY "$P" secrets "$NAME" mine KEY <<< "$1") > "$WORK/$NAME.out" 2>&1
}
code() {                               # CODE WORDS...: products.sh with these words ends with this code
    local want=$1 is; shift
    timeout 1200 "$P" "$@" > "$WORK/$NAME.out" 2>&1; is=$?
    [ $is = "$want" ] || { echo "exit $is, not $want: $1" >> "$WORK/$NAME.out"; return 1; }
}
said() { grep -qE -- "$1" "$WORK/$NAME.out"; }
begins() {                             # LINES: a new product follows its main; ends the case when it does not run
    merge good "$1"
    ok "it follows its main" code 0 follow "$NAME" "$WORK/repo/$NAME" && ok "its first version comes out of main" code 0 ship "$NAME" || return 1
    ok "the commit on main is live" live || return 0             # the rest of the case still says something
}
live() {                               # [COMMIT]: what `status` says; all of it is shown when it is another one
    "$P" status "$NAME" > "$WORK/$NAME.out" 2>&1; echo "status ended with $?; expected live: ${1:-$HEAD}" >> "$WORK/$NAME.out"
    [ "$(sed -n 's/^ *commit live: *//p' "$WORK/$NAME.out")" = "${1:-$HEAD}" ]
}
# The image that runs, for `up`. Not hello-flux-$$:good: since Kubernetes 1.35 the kubelet pulls an image again by each new name once it
# was pulled by another (KubeletEnsureSecretPulledImages), and the case `old` pulls the same image out of the registry.
runs_now() { k -n "$NAME" get deployment app -o 'jsonpath={.spec.template.spec.containers[0].image}'; }
uid() { k -n "$NAME" get pods -l role=app -o 'jsonpath={range .items[?(@.status.phase=="Running")]}{.metadata.uid}{"\n"}{end}'; }
is() { [ "$(k -n "$NAME" exec deployment/app -c app -- printenv "$1")" = "$2" ]; }
copies() { ls "$PRODUCTS_DUMPS/$NAME" 2> /dev/null | grep -E -- '-before\.(dump|files)$'; }
visit() { k -n "$NAME" exec deployment/app -c app -- python3 -c 'import urllib.request as u; print(u.urlopen("http://127.0.0.1:8080").read().decode())' 2> /dev/null | sed -n 's/.*visit //p'; }
kept() {                               # what must never change: the volumes, their names and the password
    k -n "$NAME" get pvc -o 'jsonpath={range .items[*]}{.metadata.name} {.metadata.uid} {.spec.volumeName}{"\n"}{end}' | sort
    k -n "$NAME" get secret db -o 'jsonpath={.data.password}' --ignore-not-found
}
flux() { k -n products get "$1.toolkit.fluxcd.io" "$2" -o "jsonpath=$3"; }
rang() { grep -F "\"product\": \"$NAME\"" "$WORK/alerts" | grep -q "$1"; }

# ---------------------------------------------------------------- the cases: first the table, a line each

case_copy() {
    local pod
    begins "$SLOW" || return; visit > /dev/null; pod=$(uid)
    merge good "$SLOW" 'RUN false'
    ok "1 a build that fails: exit 44" code 44 ship "$NAME"
    ok "1 the phone hears of it" rang "$HEAD"
    merge good "$SLOW" 'LABEL hole=yes'
    ok "1 a hole that the scan finds: exit 45" code 45 ship "$NAME"
    merge good 'nonsense: 1'
    ok "1 a setting the chart does not know: exit 46" code 46 ship "$NAME"
    printf 'apiVersion: v1\nkind: Secret\nmetadata: {name: mine, namespace: copy}\nstringData: {KEY: open}\n' > "$WORK/repo/$NAME/deploy/secrets.sops.yaml"
    merge good "$SLOW"
    ok "1 a secret in open text: exit 46" code 46 ship "$NAME"
    rm "$WORK/repo/$NAME/deploy/secrets.sops.yaml"
    merge never "$FAST"
    chmod 500 "$PRODUCTS_DUMPS/$NAME"
    ok "1 no copy can be made: the new version is not started, exit 3" code 3 ship "$NAME"
    chmod 700 "$PRODUCTS_DUMPS/$NAME"
    ok "1 it is told" said 'no copy could be made'
    ok "1 the old pod never stopped, through all of these" [ "$pod" = "$(uid)" ]
    ok "1 nothing half-made stays" [ -z "$(ls "$PRODUCTS_DUMPS/$NAME")" ]
    merge good "$SLOW"
    ok "1 the repair goes through" code 0 ship "$NAME"
    ok "1 with a copy" [ "$(copies | wc -l)" = 1 ]
}

case_never() {
    local pod first
    begins "$SLOW
$CHECK" || return; pod=$(uid); first=$HEAD
    merge never "$FAST
$CHECK"
    ok "2 the new version is never ready: the old one comes back, exit 3" code 3 ship "$NAME"
    ok "2 it says so" said 'WENT BACK'
    ok "2 the old pod never stopped (no folder)" [ "$pod" = "$(uid)" ]
    ok "2 the old commit is live" live "$first"
    ok "2 the phone hears of it, with the commit" rang "$HEAD"
    ok "2 a second look builds nothing and says the same" code 3 ship "$NAME"
    merge good "$SLOW
$CHECK"
    ok "2 the repair goes through" code 0 ship "$NAME"
    ok "2 and ends the alert" rang 'this failure is over'
}

case_changed() {
    begins "$SLOW
$CHECK" || return
    merge changes "$FAST
$CHECK"
    ok "3 the new version changed the database and does not start, and the old one answers wrong on it: exit 4" code 4 ship "$NAME"
    ok "3 there is a copy from before the change" [ "$(copies | wc -l)" = 1 ]
    ok "3 it says that the old version fails its check, and names that copy" said "fails its check too and NEEDS YOU: .*$(copies)"
    ok "3 the phone hears of it, with the commit" rang "$HEAD"
    ok "3 a second look says the same" code 4 ship "$NAME"
    ok "3 it is true: the old pod answers wrong" [ -z "$(visit)" ]
}

case_changed_files() {
    begins "startWithin: 45
$FOLDER
$CHECK" || return
    merge changes "$FAST
$FOLDER
$CHECK"
    ok "3 the old version does not start on the changed data either: exit 4" code 4 ship "$NAME"
    ok "3 it says so" said 'is DOWN and NEEDS YOU'
    ok "3 the phone hears of it" rang "$HEAD"
    ok "3 nothing was brought back by itself: the copy lies there" [ "$(copies | wc -l)" = 1 ]
}

case_wrong() {
    local first
    begins "$SLOW
$CHECK" || return; first=$HEAD
    merge wrong "$SLOW
$CHECK"
    ok "4 ready but wrong: the check sees it, the old version comes back, exit 3" code 3 ship "$NAME"
    ok "4 it says why" said 'its check failed'
    ok "4 the old commit is live" live "$first"
    ok "4 and counts on" [ "$(visit)" -gt 0 ]
    merge wrong "$SLOW"
    ok "4 without a check nobody notices: the wrong version stays, exit 0" code 0 ship "$NAME"
}

case_secret() {
    local pod
    seal value-one || { ok "a secret can be made" false; return; }
    begins "$SLOW
$KEY" || return; pod=$(uid)
    ok "the cluster opened the secret with its own key" is KEY value-one
    ok "a person changes it" seal value-two
    merge good "$SLOW
$KEY"
    ok "a changed secret goes through" code 0 ship "$NAME"
    ok "it is a new pod" [ "$pod" != "$(uid)" ]
    ok "with the new value" is KEY value-two
    ok "and a copy from before" [ "$(copies | wc -l)" = 1 ]
    ok "back" code 0 back "$NAME"
    ok "brings the old secret too" is KEY value-one
    ok "no value is in what helm notes" notes_are_clean value-two
}
notes_are_clean() {                    # VALUE: helm's notes are readable, and it is not in them
    k -n products get secret -l "owner=helm,name=$NAME" -o json | python3 -c '
import base64, gzip, json, sys
said = b"".join(gzip.decompress(base64.b64decode(base64.b64decode(one["data"]["release"]))) for one in json.load(sys.stdin)["items"])
sys.exit(b"secretsRevision" not in said or sys.argv[1].encode() in said)' "$1"
}

case_back() {
    local first count
    begins "$SLOW
$CHECK" || return; first=$HEAD
    ok "there is nothing before the first version: refused" code 1 back "$NAME"
    merge good "$SLOW
$CHECK
env: {A: b}"
    ok "a second version" code 0 ship "$NAME"
    count=$(visit)
    ok "back" code 0 back "$NAME"
    ok "the commit before is live" live "$first"
    ok "its settings too" not is A b
    ok "the data stays" [ "$(visit)" -gt "$count" ]
    ok "a look does not bring main again" code 0 ship "$NAME"
    ok "the commit before is still live" live "$first"
    merge good "$SLOW
$CHECK"
    ok "the next merge does" code 0 ship "$NAME"
    ok "and main is live" live
}

case_push() {
    local pod before mark kind
    begins "$SLOW" || return; pod=$(uid); before=$(told)
    mkdir "$WORK/foreign"
    printf 'apiVersion: v1\nkind: ConfigMap\nmetadata: {name: foreign, namespace: %s}\n' "$NAME" > "$WORK/foreign/foreign.yaml"
    docker tag "hello-flux-$$:wrong" "localhost:$PORT/$NAME:$HEAD"
    ok "an image is pushed under the tag of the one that runs" quietly docker push "localhost:$PORT/$NAME:$HEAD"
    ok "a release too" quietly "$PRODUCTS_SHARE"/flux-v* push artifact "oci://localhost:$PORT/releases/$NAME:$HEAD" --path "$WORK/foreign" --source x \
        --revision x --insecure-registry
    mark=$(date +%s)
    for kind in ocirepositories.source kustomizations.kustomize helmreleases.helm; do
        k -n products annotate "$kind.toolkit.fluxcd.io" "$NAME" --overwrite "reconcile.fluxcd.io/requestedAt=$mark" > /dev/null
        for _ in $(seq 60); do [ "$(flux "$kind" "$NAME" '{.status.lastHandledReconcileAt}')" != "$mark" ] || break; sleep 1; done
        ok "$kind looked again" [ "$(flux "$kind" "$NAME" '{.status.lastHandledReconcileAt}')" = "$mark" ]
    done
    ok "a push to the registry alone changes nothing: same release, same pod" [ "$before $pod" = "$(told) $(uid)" ]
    ok "and nothing foreign came in" [ -z "$(k -n "$NAME" get configmap foreign -o name --ignore-not-found)" ]
}
told() { flux ocirepositories.source "$NAME" '{.status.artifact.revision}'; flux helmreleases.helm "$NAME" ' {.metadata.generation}'; }

case_auto() {
    begins "$SLOW" || return
    printf 'image: %s\nhealth: /healthz\n%s\nenv: {A: b}\n' "$(runs_now)" "$SLOW" > "$WORK/$NAME.yaml"
    ok "up refuses while it follows main" code 1 up "$NAME" "$WORK/$NAME.yaml"
    ok "and says what to do" said "auto $NAME off"
    ok "auto off" code 0 auto "$NAME" off
    ok "both objects are stopped" [ "$(flux kustomizations.kustomize "$NAME" '{.spec.suspend}') $(flux helmreleases.helm "$NAME" '{.spec.suspend}')" = "true true" ]
    merge good "$SLOW
env: {C: d}"
    ok "a merge does not come now: exit 40" code 40 ship "$NAME"
    ok "up goes through" code 0 up "$NAME" "$WORK/$NAME.yaml"
    ok "with its settings" is A b
    ok "auto on" code 0 auto "$NAME" on
    ok "the settings of up are gone" not is A b
    ok "what was merged meanwhile comes" code 0 ship "$NAME"
    ok "and is live" live
    ok "with its settings" is C d
}

# ---------------------------------------------------------------- the takeover: what `up` made goes to Flux, and back

take_over() {                          # LINES: of a product that `up` made
    local kept count nightly digest up="$WORK/$NAME.yaml"
    docker tag "hello-flux-$$:good" "localhost:$PORT/$NAME:1"
    ok "up made it" code 0 push "$NAME:1"
    printf 'image: localhost:%s/%s:1\nhealth: /healthz\n%s\n' "$PORT" "$NAME" "$1" > "$up"
    code 0 up "$NAME" "$up" || { ok "up made it" false; return 1; }
    visit > /dev/null; visit > /dev/null
    ok "it has a copy" code 0 dump "$NAME"
    kept=$(kept); count=$(visit); nightly=$(ls "$PRODUCTS_DUMPS/$NAME")
    merge good "$1
env: {A: b}"
    code 2 follow "$NAME" "$WORK/repo/$NAME"
    digest=$(grep -o 'sha256:[0-9a-f]*' "$WORK/$NAME.out" | tail -n 1)
    ok "follow wants the image that runs, and names it" [ -n "$digest" ]
    ok "other settings on main: refused, and up still owns it" code 46 follow "$NAME" "$WORK/repo/$NAME" --image "$digest"
    merge good "$1"
    chmod 500 "$PRODUCTS_DUMPS/$NAME"
    ok "a takeover without a copy is no success, exit 3" code 3 follow "$NAME" "$WORK/repo/$NAME" --image "$digest"
    ok "it says that nothing was started" said 'the version before runs on: no copy could be made'
    chmod 700 "$PRODUCTS_DUMPS/$NAME"
    ok "the product runs on" [ "$(visit)" -gt "$count" ]
    ok "the takeover, once more with auto on" code 0 auto "$NAME" on
    ok "volumes, their names and the password stay" [ "$kept" = "$(kept)" ]
    ok "the counter goes on" [ "$(visit)" -gt "$count" ]
    merge never "$FAST
${1#*$'\n'}"
    ok "the first merge is broken: it goes back to the version of the takeover, exit 3" code 3 ship "$NAME"
    [ -z "${2:-}" ] || seal "$2"
    merge good "$1"
    ok "the next one goes through" code 0 ship "$NAME"
    ok "and is live" live
    ok "volumes, their names and the password stay" [ "$kept" = "$(kept)" ]
    ok "the counter goes on" [ "$(visit)" -gt "$count" ]
    digest=$HEAD
    merge good "$SLOW
database: {enabled: false}"
    ok "a merge that switches the data off is not taken, exit 46" code 46 ship "$NAME"
    ok "and the version before runs on" live "$digest"
    merge good "$1"
    ok "its repair goes through" code 0 ship "$NAME"
    ok "no copy is lost or renamed" [ -z "$(comm -23 <(echo "$nightly") <(ls "$PRODUCTS_DUMPS/$NAME"))" ]
    ok "auto off, and up owns it again" code 0 auto "$NAME" off
    ok "up goes through" code 0 up "$NAME" "$up"
    ok "volumes, their names and the password stay" [ "$kept" = "$(kept)" ]
    ok "the counter goes on" [ "$(visit)" -gt "$count" ]
    return 0
}
gone() {
    ok "remove" code 0 remove "$NAME"
    ok "the product is gone" [ -z "$(k get namespace "$NAME" -o name --ignore-not-found)" ]
    ok "with a last copy" [ -n "$(ls "$PRODUCTS_DUMPS/$NAME" | grep final)" ]
    ok "Flux knows it no more" [ -z "$(k -n products get ocirepositories,kustomizations,helmreleases -o name | grep -E "/$NAME(-chart)?\$")" ]
}
case_old() {                           # with a secret that was made by hand and goes into the repository later
    k create namespace "$NAME" > /dev/null       # so that the secret is there before the first pod
    k label namespace "$NAME" products/product=true pod-security.kubernetes.io/enforce=restricted app.kubernetes.io/managed-by=Helm > /dev/null
    k annotate namespace "$NAME" "meta.helm.sh/release-name=$NAME" meta.helm.sh/release-namespace=products > /dev/null
    echo KEY=byhand | "$P" secret "$NAME" mine > /dev/null 2>&1
    take_over "$SLOW
$KEY" sealed || return
    ok "the secret out of the repository took the place of the one made by hand" is KEY sealed
    ok "auto on" code 0 auto "$NAME" on
    gone                               # while it follows main
}
case_old_files() { take_over "$SLOW
$FOLDER" && gone; }                    # after `auto off`

# ---------------------------------------------------------------- alone: they touch the controllers

case_restart() {
    local way pending ship before
    begins "$SLOW" || return
    for way in "--grace-period=0 --force" "--grace-period=30"; do
        before=$HEAD
        merge good "$SLOW"
        "$P" ship "$NAME" > "$WORK/$NAME.out" 2>&1 & ship=$!
        pending=''
        for _ in $(seq 1200); do
            pending=$(k -n products get secret -l "owner=helm,name=$NAME,status=pending-upgrade" -o name); [ -z "$pending" ] || break
            kill -0 $ship 2> /dev/null || break
            sleep 0.1
        done
        k -n flux-system delete pod -l app=helm-controller $way > /dev/null 2>&1
        ok "the helm-controller goes in the middle of an upgrade ($way)" [ -n "$pending" ]
        wait $ship; way=$?
        case $way in
            0) ok "the upgrade ended well: the new version runs" live ;;
            3) ok "the upgrade ended well: the version before runs, and ship says so" live "$before" ;;
            *) ok "the upgrade ended well, not with exit $way" false ;;
        esac
        ok "nothing hangs in helm's notes" [ -z "$(k -n products get secret -l "owner=helm,name=$NAME,status in (pending-install,pending-upgrade,pending-rollback)" -o name)" ]
        ok "it answers" [ "$(visit)" -gt 0 ]
    done
    merge good "$SLOW"
    ok "the next merge goes through" code 0 ship "$NAME"
    ok "and is live" live
}

reach() {                              # CONTROLLER URL: an answer of any kind counts
    local said; said=$(k -n flux-system exec "deployment/$1" -- wget -q -T 5 -O /dev/null "$2" 2>&1) || [[ "$said" == *"server returned"* ]]
}
opens() { k -n default exec outside -- python3 -c 'import socket, sys; socket.create_connection((sys.argv[1], int(sys.argv[2])), 5)' "$1" "$2" 2> /dev/null; }
case_network() {
    local one address
    address=$(k -n default exec outside -- python3 -c 'import socket; print(socket.gethostbyname("example.com"))')
    ok "a common pod reaches the internet, so the lines below mean something" opens "$address" 80
    ok "a common pod does not reach the registry" not opens 10.43.0.50 5000
    ok "nor the source-controller" not opens source-controller.flux-system.svc.cluster.local 80
    ok "the source-controller reaches the registry" reach source-controller http://registry.machine.svc.cluster.local:5000/v2/
    for one in $CONTROLLERS; do
        ok "$one reaches no internet address" not reach "$one" "http://$address/"
        ok "$one reaches no name of the internet" not reach "$one" http://example.com/
    done
    for one in kustomize-controller helm-controller; do
        ok "$one reaches the source-controller" reach "$one" http://source-controller.flux-system.svc.cluster.local/
        ok "$one does not reach the registry" not reach "$one" http://registry.machine.svc.cluster.local:5000/v2/
    done
}
memory() {
    local one now most
    for one in $CONTROLLERS; do
        read -r now most < <(k -n flux-system exec "deployment/$one" -- cat /sys/fs/cgroup/memory.current /sys/fs/cgroup/memory.peak | paste -sd' ')
        echo "MEMORY $one: $((${now:-0} / 1048576)) MiB now, $((${most:-0} / 1048576)) MiB at most, limit 512; restarts: $(
            k -n flux-system get pods -l "app=$one" -o 'jsonpath={.items[*].status.containerStatuses[*].restartCount}')"
    done
}
let_go() { "$P" auto "$NAME" off && "$P" unfollow "$NAME"; }
case_end() {
    local before left waits=() names
    names=$(ls "$PRODUCTS_SHARE/follow" | sed 's/\.json$//')
    ok "Flux does not go while it has products" code 1 flux remove
    running() { for one in $names; do k -n "$one" get pods -l role=app -o 'jsonpath={range .items[*]}{.metadata.uid}{"\n"}{end}'; done; }
    before=$(running)
    for one in $names; do (NAME=$one; let_go > "$WORK/$one.out" 2>&1 || { echo "$one:"; tail -n 5 "$WORK/$one.out"; }) & waits+=($!); done > "$WORK/left"
    wait "${waits[@]}"; left=$(cat "$WORK/left")
    ok "each product is let go$left" [ -z "$left" ]
    ok "Flux goes" code 0 flux remove
    ok "nothing of it is left" [ -z "$(k get namespace flux-system -o name --ignore-not-found; k get crd -o name | grep fluxcd)" ]
    ok "every product runs on, with the same pods" [ "$before" = "$(running)" ]
    NAME=never
    printf 'image: %s\nhealth: /healthz\n%s\n' "$(runs_now)" "$SLOW" > "$WORK/$NAME.yaml"
    ok "and up owns them" code 0 up "$NAME" "$WORK/$NAME.yaml"
}

# ---------------------------------------------------------------- the cluster

begin=$SECONDS
mkdir -p "$PRODUCTS_DUMPS" "$WORK/config" "$WORK/repo"
cp -r "$HERE/.." "$WORK/place"
curl -fsSL -o "$K3D" "https://github.com/k3d-io/k3d/releases/download/$K3D_VERSION/k3d-linux-amd64" || stop "cannot download k3d"
echo "$K3D_SHA256  $K3D" | sha256sum --check --status || stop "the checksum of k3d is wrong"
chmod +x "$K3D"

python3 "$HERE/beside.py" alerts "$ALERTS_PORT" "$WORK/alerts" & BESIDE+=($!)
touch "$WORK/alerts"

build() {
    docker build -q -t "hello-flux-$$:good" "$WORK/place/hello" > /dev/null || return 1
    for one in never wrong changes; do docker build -q --build-arg "HELLO_IS=$one" -t "hello-flux-$$:$one" "$WORK/place/hello" > /dev/null || return 1; done
    docker image inspect "$POSTGRES" > /dev/null 2>&1 || docker pull -q "$POSTGRES" > /dev/null
}
build & built=$!
printf 'mirrors:\n  "localhost:%s":\n    endpoint: ["http://10.43.0.50:5000"]\n' "$PORT" > "$WORK/registries.yaml"
TMPDIR=$WORK/tmp "$K3D" cluster create "$CLUSTER" --image "$K3S" --no-lb --api-port "127.0.0.1:$API_PORT" --volume "$PRODUCTS_DUMPS:$PRODUCTS_DUMPS@server:0" \
    --port "127.0.0.1:$PORT:5001@server:0:direct" --registry-config "$WORK/registries.yaml" \
    --k3s-arg "--disable=traefik,metrics-server,servicelb@server:0" --kubeconfig-update-default=false --kubeconfig-switch-context=false \
    --timeout 180s > "$WORK/k3d.log" 2>&1 || { tail -n 15 "$WORK/k3d.log"; stop "no cluster"; }
(umask 077; "$K3D" kubeconfig get "$CLUSTER" > "$KUBECONFIG") || stop "no kubeconfig"
wait $built || stop "the images cannot be built"
bring_in() { docker save "$@" 2> /dev/null | docker exec -i "$NODE" ctr -n k8s.io images import - > "$WORK/import.log" 2>&1; }
bring_in "hello-flux-$$:good" || { tail -n 5 "$WORK/import.log"; stop "the images cannot be imported"; }
bring_in "$POSTGRES" || docker exec "$NODE" crictl pull "$POSTGRES" > /dev/null 2>&1 || stop "no $POSTGRES in the cluster"

# The machine's own registry, out of the file that k3s applies there, and the namespace for the releases.
python3 -c '
import re, sys
parts = re.split(r"(?m)^---$", open(sys.argv[1]).read())
print("---".join(one for one in parts if re.search(r"(?m)^  name: (registry|machine)$", one)))' "$WORK/place/machine/cluster.yaml" > "$WORK/machine.yaml"
for _ in $(seq 60); do k -n kube-system get deployment coredns > /dev/null 2>&1 && break; sleep 1; done
k apply -f "$WORK/machine.yaml" > "$WORK/apply.log" 2>&1 && k create namespace products >> "$WORK/apply.log" 2>&1 || { cat "$WORK/apply.log"; stop "the place is not made"; }
# On the machine a forwarder leads from 127.0.0.1 to the registry; here this pod in the network of the node does.
k -n kube-system create configmap beside --from-file="$HERE/beside.py" > /dev/null
k apply -f - > /dev/null <<YAML || stop "no pods beside"
apiVersion: v1
kind: Pod
metadata: {name: forwarder, namespace: kube-system}
spec:
  hostNetwork: true
  containers:
    - {name: app, image: "docker.io/library/hello-flux-$$:good", imagePullPolicy: Never, command: [python3, /beside/beside.py, forward, "5001", 10.43.0.50],
       volumeMounts: [{name: beside, mountPath: /beside}]}
  volumes: [{name: beside, configMap: {name: beside}}]
---
apiVersion: v1
kind: Pod
metadata: {name: outside, namespace: default}
spec:
  containers:
    - {name: app, image: "docker.io/library/hello-flux-$$:good", imagePullPolicy: Never, command: [python3, -c, "import time; time.sleep(86400)"]}
YAML
k -n kube-system wait --for=condition=Available deployment --all --timeout=120s > /dev/null || stop "the cluster does not come up"
k -n machine rollout status deployment/registry --timeout=180s > /dev/null || stop "the registry does not come up"
{ k -n kube-system wait --for=condition=Ready pod/forwarder --timeout=60s && k -n default wait --for=condition=Ready pod/outside --timeout=60s; } > /dev/null \
    || stop "the pods beside do not come up"
curl -fsS -m 10 "http://localhost:$PORT/v2/" > /dev/null || stop "the registry cannot be reached"
address=$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$NODE")
sed -i "s|10\.41\.0\.1/32|$address/32|" "$WORK/place/flux/network.yaml"
"$P" helm > /dev/null || stop "no helm"
(cd "$WORK/place" && python3 -c 'import sealed
for one in sealed.TOOLS: sealed.tool(one)') || stop "sops, age and flux were not fetched"
"$P" flux install > "$WORK/flux.out" 2>&1 || { tail -n 20 "$WORK/flux.out"; k -n flux-system get pods; stop "Flux does not run"; }
MACHINE=$("$P" flux key 2> /dev/null)
XDG_CONFIG_HOME=$WORK/config "$P" key > /dev/null 2>&1
PERSON=$(sed -n 's/^# public key: //p' "$WORK/config/sops/age/keys.txt")
[ -n "$MACHINE" ] && [ -n "$PERSON" ] || stop "the keys were not made"
echo "the cluster and Flux run after $((SECONDS - begin)) s"

for NAME in $CASES; do
    "case_${NAME//-/_}" > "$WORK/$NAME.lines" 2>&1 & PIDS+=($!)
done
wait "${PIDS[@]}"; PIDS=()
NAME=flux; : > "$WORK/$NAME.out"
case_network > "$WORK/network.lines" 2>&1
memory > "$WORK/memory.lines" 2>&1
NAME=restart; case_restart > "$WORK/restart.lines" 2>&1
NAME=flux; case_end > "$WORK/end.lines" 2>&1
for NAME in $CASES network restart memory end; do echo; echo "== $NAME"; cat "$WORK/$NAME.lines"; done | tee "$WORK/all"
echo
echo "5 it breaks an hour later, is slow or writes wrong data: by design nothing notices, so there is nothing to try"
echo "$(grep -c ^PASS "$WORK/all") PASS, $(grep -c ^FAIL "$WORK/all") FAIL, after $((SECONDS - begin)) s"
! grep -q ^FAIL "$WORK/all"
