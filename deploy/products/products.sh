#!/usr/bin/env bash
# Products on this machine: bring up, look, take away. No administrator rights (admin.sh ran once before).
#
#   ./products.sh up NAME VALUES.yaml     bring a product up, or bring it up to date
#   ./products.sh status [NAME]           all products, or one in detail
#   ./products.sh logs NAME               the last lines the product wrote
#   ./products.sh secret NAME SECRET      make or replace a secret; reads KEY=VALUE lines from standard input
#   ./products.sh dump NAME               a database dump now
#   ./products.sh remove NAME             a last dump, then everything of the product is deleted but its dumps
set -euo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
HELM_VERSION=v4.3.3
HELM_SHA256=6cdf79e68da335e67f615c89c9ff090ff4733dbfef5ee8fd5f93ffbdd7460656
HELM=${PRODUCTS_HELM:-$HOME/.local/share/products/helm-$HELM_VERSION}
DUMPS=${PRODUCTS_DUMPS:-/backup/postgres/products}
export KUBECONFIG=${KUBECONFIG:-/etc/rancher/k3s/k3s.yaml}
RELEASES=products                      # the namespace where helm notes what is installed

die() { echo "products: $*" >&2; exit 1; }
k() { kubectl "$@"; }

get_helm() {                           # the pinned helm, fetched once into the user's own folder
    [ ! -x "$HELM" ] || return 0
    [ -z "${PRODUCTS_HELM:-}" ] || die "$PRODUCTS_HELM is not there"
    local tmp; tmp=$(mktemp -d)
    curl -fsSL -o "$tmp/helm.tgz" "https://get.helm.sh/helm-$HELM_VERSION-linux-amd64.tar.gz" || die "cannot download helm"
    echo "$HELM_SHA256  $tmp/helm.tgz" | sha256sum --check --status || die "the checksum of helm is wrong"
    tar -xzf "$tmp/helm.tgz" -C "$tmp" linux-amd64/helm
    install -D -m 755 "$tmp/linux-amd64/helm" "$HELM"
    rm -rf "$tmp"
}

name_ok() {
    [[ ${1:-} =~ ^[a-z]([a-z0-9-]{0,28}[a-z0-9])?$ ]] || die "a product's name: small letters, digits and -, at most 30"
}

cluster_ok() { k version >/dev/null 2>&1 || die "the cluster does not answer: did sudo ./admin.sh run?"; }

known() { [ "$(k get namespace "$1" -o 'jsonpath={.metadata.labels.products/product}' --ignore-not-found)" = true ] || die "no product named $1"; }

folder() { [ -d "$DUMPS/$1" ] || install -d -m 700 "$DUMPS" "$DUMPS/$1"; }

last_dump() {
    local file; file=$(ls -1t "$DUMPS/$1" 2>/dev/null | grep '\.dump$' | head -n 1 || true)
    [ -n "$file" ] && date -r "$DUMPS/$1/$file" '+%Y-%m-%d %H:%M' || echo "none yet"
}

address() { echo "http://$(k -n "$1" get ingress app -o 'jsonpath={.spec.rules[0].host}'):8480"; }

# The volume of the database outlives a database that was switched off.
data() { k -n "$1" get pvc data-db-0 -o name --ignore-not-found; }

up() {
    local name=${1:-} values=${2:-} claim new
    name_ok "$name"; [ -f "$values" ] || die "use: products.sh up NAME VALUES.yaml"
    cluster_ok; get_helm
    folder "$name"
    set -- "$name" "$HERE/chart/product" --namespace "$RELEASES" --values "$values" --set-string "database.dump.folder=$DUMPS" \
        --set "database.dump.user=$(id -u),database.dump.group=$(id -g)"
    new=$("$HELM" template "$@")
    claim=$(data "$name")
    if [ -n "$claim" ] && ! grep -q '^kind: StatefulSet$' <<< "$new"; then
        die "$values switches the database of $name off, but its data is still there. Nothing was changed.
  To keep a dump: ./products.sh dump $name
$(throw_away "$name")
  Then run the same up again."
    fi
    "$HELM" upgrade --install --create-namespace "$@" >/dev/null
    echo "waiting for $name ..."
    if k -n "$name" rollout status deployment/app --timeout="${PRODUCTS_WAIT:-180s}" >/dev/null 2>&1; then
        for _ in $(seq 20); do         # the ingress learns of it a moment later
            [ "$(curl -s -m 2 -o /dev/null -w '%{http_code}' "$(address "$name")" || true)" = 503 ] || break
            sleep 0.5
        done
        echo "$name is up: $(address "$name")"
    else
        echo "$name is not up yet:"; trouble "$name"; exit 1
    fi
}

trouble() {                            # why pods do not run, in the cluster's own words
    k -n "$1" get pods -o go-template='{{range .items}}{{$p := .metadata.name}}{{range .status.initContainerStatuses}}{{with .state.waiting}}  {{$p}}: {{.reason}} {{.message}}{{"\n"}}{{end}}{{end}}{{range .status.containerStatuses}}{{with .state.waiting}}  {{$p}}: {{.reason}} {{.message}}{{"\n"}}{{end}}{{end}}{{end}}' \
        | grep -v PodInitializing | sed 's/<no value>//' || true
    [ "$(k -n "$1" get deployment app -o 'jsonpath={.status.readyReplicas}')" != 1 ] || return 0
    k -n "$1" get events --field-selector type=Warning --sort-by=.lastTimestamp \
        -o 'custom-columns=:.involvedObject.name,:.message' --no-headers 2>/dev/null | tail -n 3 | sed 's/^/  /'
}

status_all() {
    local names name ready restarts memory
    names=$(k get namespace -l products/product=true -o 'jsonpath={.items[*].metadata.name}')
    [ -n "$names" ] || { echo "no products"; return; }
    printf '%-20s %-9s %-9s %-9s %-17s %s\n' PRODUCT STATE MEMORY RESTARTS "LAST DUMP" ADDRESS
    for name in $names; do
        ready=$(k -n "$name" get deployment app -o 'jsonpath={.status.readyReplicas}' 2>/dev/null || true)
        restarts=$(k -n "$name" get pods -l role=app -o 'jsonpath={.items[*].status.containerStatuses[*].restartCount}' | awk '{for(i=1;i<=NF;i++)n+=$i} END{print n+0}')
        memory=$({ k -n "$name" top pods --no-headers 2>/dev/null || true; } | awk '{n+=$3} END{if(NR)print n "Mi"; else print "?"}')
        printf '%-20s %-9s %-9s %-9s %-17s %s\n' "$name" "$([ "${ready:-0}" -ge 1 ] && echo up || echo DOWN)" \
            "$memory" "$restarts" "$(last_dump "$name")" "$(address "$name" 2>/dev/null)"
    done
}

status_one() {
    known "$1"
    local tailnet
    echo "$1"
    echo "  on this machine:  $(address "$1")"
    tailnet=$(k -n "$1" get ingressroute tailnet -o 'jsonpath={.spec.routes[0].match}' --ignore-not-found 2>/dev/null | cut -d'`' -f4)
    if [ -n "$tailnet" ]; then
        echo "  through Tailscale: https://$tailnet"
        echo "                    (once: tailscale serve --bg --https=${tailnet##*:} http://127.0.0.1:8480)"
    fi
    echo "  last dump:        $(last_dump "$1") in $DUMPS/$1"
    if [ -n "$(data "$1")" ]; then
        echo "  database:         $(k -n "$1" exec db-0 -- du -sh /var/lib/postgresql 2>/dev/null | cut -f1 || echo "?") on the disk, $(k -n "$1" get pvc data-db-0 -o 'jsonpath={.spec.resources.requests.storage}') asked for (not enforced)"
    fi
    echo "  limits in use:    $(k -n "$1" get resourcequota product -o go-template='memory {{index .status.used "limits.memory"}} of {{index .status.hard "limits.memory"}}, processors {{index .status.used "limits.cpu"}} of {{index .status.hard "limits.cpu"}}, disk {{index .status.used "limits.ephemeral-storage"}} of {{index .status.hard "limits.ephemeral-storage"}}, pods {{.status.used.pods}} of {{.status.hard.pods}}')"
    echo
    k -n "$1" get pods -o 'custom-columns=POD:.metadata.name,STATE:.status.phase,READY:.status.containerStatuses[*].ready,RESTARTS:.status.containerStatuses[*].restartCount,LAST END:.status.containerStatuses[*].lastState.terminated.reason'
    trouble "$1"
}

secret() {
    local file
    known "$1"; [ -n "${2:-}" ] || die "use: products.sh secret NAME SECRET < file with KEY=VALUE lines"
    [ "$2" != db ] || die "the secret db belongs to the database"
    file=$(mktemp); trap 'rm -f "$file"' EXIT
    cat > "$file"
    k -n "$1" create secret generic "$2" --from-env-file="$file" --dry-run=client -o yaml | k apply -f - >/dev/null
    echo "secret $2 is set; the product sees it at its next start: kubectl -n $1 rollout restart deployment/app"
}

dump() {
    known "$1"; folder "$1"
    dump_job "$1" || die "the dump failed"
}

dump_job() {
    local job good='' failed
    job=dump-$(date -u +%H%M%S)
    k -n "$1" create job "$job" --from=cronjob/dump >/dev/null || return 1
    for _ in $(seq 120); do            # ten minutes; a dump that failed ends the wait earlier
        if k -n "$1" wait --for=condition=complete "job/$job" --timeout=5s >/dev/null 2>&1; then good=yes; break; fi
        failed=$(k -n "$1" get job "$job" -o 'jsonpath={.status.conditions[?(@.type=="Failed")].status}') || true
        [ "$failed" != True ] || break
    done
    k -n "$1" logs "job/$job" || true
    k -n "$1" delete job "$job" >/dev/null || true
    [ -n "$good" ]
}

throw_away() {
    echo "  To delete the data for good (last dump: $(last_dump "$1")):"
    echo "  kubectl -n $1 delete statefulset/db pvc/data-db-0 --ignore-not-found"
}

remove() {
    local claim base hooks=()
    known "$1"; folder "$1"; get_helm
    claim=$(data "$1"); base=$(k -n "$1" get statefulset db -o name --ignore-not-found)
    if [ -n "$claim" ] && [ -z "$base" ]; then
        die "the database of $1 is switched off, but its data is still there and cannot be dumped. Nothing was deleted.
  To keep a dump: ./products.sh up $1 VALUES.yaml with the database switched on, then remove again.
$(throw_away "$1")
  Then run remove again."
    fi
    if [ -n "$claim$base" ]; then
        # Dump before helm is asked: a release whose own last dump fails is left half removed, and up refuses it.
        echo "a last dump, then $1 is deleted ..."
        dump_job "$1" || die "the last dump of $1 failed. Nothing was deleted.
$(throw_away "$1")
  Then run remove again."
    else
        echo "$1 has no database, so no dump; it is deleted ..."
        hooks=(--no-hooks)             # helm may still know a last dump, of a database deleted by hand
    fi
    if ! "$HELM" uninstall "$1" --namespace "$RELEASES" --wait --timeout 15m ${hooks[@]+"${hooks[@]}"} >/dev/null; then
        k -n "$1" logs job/dump-final 2>/dev/null || true
        die "$1 was not deleted completely; run remove again"
    fi
    k wait --for=delete "namespace/$1" --timeout=180s >/dev/null 2>&1 || true
    [ -z "$(k get namespace "$1" -o name --ignore-not-found)" ] || die "$1 is still being deleted: kubectl get namespace $1"
    echo "$1 is gone. Its dumps stay in $DUMPS/$1:"
    ls -1 "$DUMPS/$1" | sed 's/^/  /'
}

command=${1:-}; [ $# -eq 0 ] || shift
case "$command" in
    up)     up "$@" ;;
    status) cluster_ok; if [ $# -gt 0 ]; then name_ok "$1"; status_one "$1"; else status_all; fi ;;
    logs)   name_ok "${1:-}"; cluster_ok; known "$1"; k -n "$1" logs deployment/app -c app --tail=100 ;;
    secret|dump|remove) name_ok "${1:-}"; cluster_ok; "$command" "$@" ;;
    *)      sed -n '2,/^set /p' "$0" | sed '$d; s/^# \{0,1\}//'; exit 2 ;;
esac
