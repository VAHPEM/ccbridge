#!/usr/bin/env bash
# Headlamp: a page that shows the cluster and changes nothing. No administrator rights (admin.sh ran once before).
#
#   ./headlamp.sh up             bring it up, or bring it up to date (HEADLAMP_TAILNET=machine.example.ts.net:8452 once)
#   ./headlamp.sh status         is it up, where, and who may sign in
#   ./headlamp.sh allow PERSON   make a sign-in; the token goes to a file only you can read. Again: a new one, the old one ends
#   ./headlamp.sh deny PERSON    take the sign-in away, at once
#   ./headlamp.sh remove         everything away: the page, the role and every sign-in
set -euo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
TOKENS=${HEADLAMP_TOKENS:-$HOME/.local/share/products/headlamp}
LIFE=168h                              # 7 days, see ../README.md
SETTLE=${HEADLAMP_SETTLE:-100}         # seconds `up` watches the new pod; an eviction for a full disk came after about 60
export KUBECONFIG=${KUBECONFIG:-/etc/rancher/k3s/k3s.yaml}

die() { echo "headlamp: $*" >&2; exit 1; }
k() { kubectl "$@"; }
h() { kubectl -n headlamp "$@"; }

there() { [ "$(k get namespace headlamp -o 'jsonpath={.metadata.labels.app}' --ignore-not-found)" = headlamp ]; }
is_up() { there || die "Headlamp is not here: ./headlamp.sh up"; }

name_ok() {
    [[ ${1:-} =~ ^[a-z]([a-z0-9-]{0,28}[a-z0-9])?$ ]] || die "a person's name: small letters, digits and -, at most 30"
}

restart() {                            # ends every open connection
    h rollout restart deployment/headlamp >/dev/null && h rollout status deployment/headlamp --timeout=3m >/dev/null
}

dead_pods() {                          # one line per dead pod, the newest last: when it last changed, its name, its status
    # A deployment's pod never ends by itself: an evicted server ends with 0 and is Succeeded, not only Failed.
    h get pods -l role=page -o 'jsonpath={range .items[*]}{.metadata.creationTimestamp} {.status.conditions[*].lastTransitionTime} {.status.containerStatuses[*].state.terminated.finishedAt}{"\t"}{.metadata.name}{"\t"}{.status.phase}{"\t"}{.metadata.deletionTimestamp}{"\t"}{.status.reason}: {.status.message}{"\n"}{end}' |
        awk -F '\t' '($3 == "Failed" || $3 == "Succeeded") && $4 == "" { n = split($1, at, " "); last = ""
                              for (i = 1; i <= n; i++) if (at[i] > last) last = at[i]
                              print last "\t" $2 "\t" ($5 == ": " ? "" : $5) }' | LC_ALL=C sort
}

reason_of() {                          # a line of dead_pods; a status that says nothing leaves it to the pod's events
    local name said=${1##*$'\t'}
    name=${1#*$'\t'}
    name=${name%%$'\t'*}
    if [ -z "$said" ]; then            # the eviction's own event, else the newest warning, else the newest event
        said=$(h get events --field-selector="involvedObject.name=$name" -o 'jsonpath={range .items[*]}{.metadata.creationTimestamp} {.lastTimestamp}{"\t"}{.type}{"\t"}{.reason}{"\t"}{.message}{"\n"}{end}' |
            awk -F '\t' 'NF >= 4 { n = split($1, at, " "); last = ""; for (i = 1; i <= n; i++) if (at[i] > last) last = at[i]
                                   print ($3 == "Evicted" ? 2 : $2 == "Warning" ? 1 : 0) "\t" last "\t" $3 ": " $4 }' |
            LC_ALL=C sort | tail -n 1 | cut -f 3-) || said=""
    fi
    echo "${said:-no reason given}"
}

live_pods() {                          # the page's pods that are neither dead nor on their way out
    h get pods -l role=page -o 'jsonpath={range .items[*]}{.metadata.name} {.status.phase} {.metadata.deletionTimestamp}{"\n"}{end}' |
        awk 'NF == 2 && $2 != "Failed" && $2 != "Succeeded" { print $1 }'
}

why_dead() {                           # why that pod died; without a line for it, why the newest dead one did
    local dead line
    dead=$(dead_pods)
    line=$(printf '%s\n' "$dead" | awk -F '\t' -v pod="$1" '$2 == pod')
    if [ -n "$line" ]; then reason_of "$line"
    elif [ -n "$dead" ]; then
        line=$(printf '%s\n' "$dead" | tail -n 1)
        echo "the newest dead pod (died ${line%%$'\t'*}) says: $(reason_of "$line")"
    else echo "no dead pod says why: kubectl -n headlamp get events"; fi
}

stays() {                              # an eviction comes after the rollout has succeeded: the same pod has to stay
    local pod left=$SETTLE step
    pod=$(live_pods)
    while :; do
        [ -n "$pod" ] && [ "$(live_pods)" = "$pod" ] || die "it did not stay up, the pod was replaced or is gone: $(why_dead "$pod")"
        [ "$left" -gt 0 ] || break
        step=$((left < 5 ? left : 5))
        sleep "$step"
        left=$((left - step))
    done
    [ "$(h get deployment headlamp -o 'jsonpath={.status.readyReplicas}')" -ge 1 ] 2>/dev/null ||
        die "it did not stay up, the pod is not ready: kubectl -n headlamp get events"
}

up() {
    local tailnet=${HEADLAMP_TAILNET:-}
    # Nothing but a name and a port may get into the rule.
    [ -z "$tailnet" ] || [[ $tailnet =~ ^[a-z0-9.-]+:[0-9]+$ ]] || die "HEADLAMP_TAILNET: name and port, machine.example.ts.net:8452"
    [ -z "$(k get namespace headlamp -o name --ignore-not-found)" ] || there || die "the namespace headlamp belongs to something else"
    k apply -f "$HERE/headlamp.yaml" -f "$HERE/network.yaml" -f "$HERE/address.yaml" -f "$HERE/role.json" >/dev/null
    [ -z "$tailnet" ] || sed "s/@TAILNET@/$tailnet/g" "$HERE/tailnet.yaml" | k apply -f - >/dev/null
    h rollout status deployment/headlamp --timeout=5m >/dev/null || die "it did not come up: $(why_dead "")"
    stays
    echo "Headlamp is up: the new pod has stayed for $SETTLE seconds."
    status
}

status() {
    local tailnet ready state dead count newest="" hour_ago
    is_up
    ready=$(h get deployment headlamp -o 'jsonpath={.status.readyReplicas}')
    state=$([ "${ready:-0}" -ge 1 ] && echo up || echo DOWN)
    dead=$(dead_pods)
    count=$(printf '%s' "$dead" | awk 'END { print NR }')
    if [ "$count" -gt 0 ]; then
        newest=$(printf '%s\n' "$dead" | tail -n 1)
        hour_ago=$(date -u -d '1 hour ago' +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || date -u -v-1H +%Y-%m-%dT%H:%M:%SZ)
        if [ "$state" = up ] && [[ ${newest%%$'\t'*} > $hour_ago ]]; then state="NOT FINE, a pod died within the last hour"; fi
    fi
    echo "Headlamp: $state"
    if [ "$count" -gt 0 ]; then
        echo "  dead pods:         $count, the newest (${newest%%$'\t'*}): $(reason_of "$newest")"
        echo "                     (cleared with: kubectl -n headlamp delete pod -l role=page --field-selector=status.phase!=Running,status.phase!=Pending)"
    else
        echo "  dead pods:         0"
    fi
    echo "  on this machine:   http://headlamp.localhost:8480"
    tailnet=$(h get ingressroute tailnet -o 'jsonpath={.spec.routes[0].match}' --ignore-not-found | cut -d'`' -f4)
    if [ -n "$tailnet" ]; then
        echo "  through Tailscale: https://$tailnet"
        echo "                     (once: tailscale serve --bg --https=${tailnet##*:} http://127.0.0.1:8480)"
    fi
    echo "  may sign in (a token lives 7 days from SINCE):"
    h get serviceaccounts -l headlamp/person -o 'custom-columns=PERSON:.metadata.labels.headlamp/person,SINCE:.metadata.creationTimestamp'
}

take_away() {                          # the account, and with it every token ever made for it; then its rights
    h delete serviceaccount "person-$1" --ignore-not-found >/dev/null
    k delete clusterrolebinding "headlamp-person-$1" --ignore-not-found >/dev/null
    rm -f "$TOKENS/$1.token"
}

allow() {
    local file
    name_ok "${1:-}"; is_up
    file=$TOKENS/$1.token
    install -d -m 700 "$TOKENS"
    take_away "$1"                     # also what a broken run left behind
    # Every time, also when there is no account: an earlier run may have deleted it and then failed to restart.
    restart || die "no sign-in was made, and a page opened with an older one may still show something. Again: ./headlamp.sh allow $1"
    k create -f - >/dev/null <<EOF
apiVersion: v1
kind: ServiceAccount
metadata:
  name: person-$1
  namespace: headlamp
  labels: {app: headlamp, headlamp/person: "$1"}
automountServiceAccountToken: false
---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRoleBinding
metadata:
  name: headlamp-person-$1
  labels: {app: headlamp, headlamp/person: "$1"}
roleRef: {apiGroup: rbac.authorization.k8s.io, kind: ClusterRole, name: headlamp-reader}
subjects: [{kind: ServiceAccount, name: person-$1, namespace: headlamp}]
EOF
    NEW=$(mktemp "$TOKENS/.new.XXXXXX")  # mktemp makes it with mode 600; it gets its name only when it is whole
    trap 'rm -f "$NEW"' EXIT
    if ! h create token "person-$1" --duration="$LIFE" > "$NEW" || [ ! -s "$NEW" ]; then
        take_away "$1"
        die "no token was made; $1 cannot sign in"
    fi
    mv -f "$NEW" "$file"
    echo "$1 may sign in for 7 days. The token is in $file (only you can read it)."
    echo "Hand it over on a safe way, then delete the file. Taken back with: ./headlamp.sh deny $1"
}

deny() {
    name_ok "${1:-}"; is_up
    [ -n "$(h get serviceaccount "person-$1" -o name --ignore-not-found)" ] || echo "$1 had no sign-in; clearing what may be left"
    take_away "$1"
    restart || die "$1 cannot sign in any more, but a page that is open may still show something: kubectl -n headlamp delete pod --all"
    echo "$1 is out: the token is dead and open pages are cut off. Everybody else's page reconnects by itself."
}

remove() {
    [ -z "$(k get namespace headlamp -o name --ignore-not-found)" ] || there || die "the namespace headlamp belongs to something else"
    k delete clusterrolebinding -l app=headlamp --ignore-not-found >/dev/null
    k delete clusterrole headlamp-reader --ignore-not-found >/dev/null
    k delete namespace headlamp --ignore-not-found --timeout=5m >/dev/null
    rm -f "$TOKENS"/*.token
    echo "Headlamp, its role and every sign-in are gone. If it was open through Tailscale: tailscale serve --https=8452 off"
}

case ${1:-} in
    up|status|remove) [ $# -eq 1 ] || die "use: headlamp.sh $1"; "$1" ;;
    allow|deny) [ $# -eq 2 ] || die "use: headlamp.sh $1 PERSON"; "$1" "$2" ;;
    *) sed -n '2,9s/^# \{0,1\}//p' "$0"; exit 2 ;;
esac
