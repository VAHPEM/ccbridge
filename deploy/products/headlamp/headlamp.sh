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

up() {
    local tailnet=${HEADLAMP_TAILNET:-}
    # Nothing but a name and a port may get into the rule.
    [ -z "$tailnet" ] || [[ $tailnet =~ ^[a-z0-9.-]+:[0-9]+$ ]] || die "HEADLAMP_TAILNET: name and port, machine.example.ts.net:8452"
    [ -z "$(k get namespace headlamp -o name --ignore-not-found)" ] || there || die "the namespace headlamp belongs to something else"
    k apply -f "$HERE/headlamp.yaml" -f "$HERE/network.yaml" -f "$HERE/address.yaml" -f "$HERE/role.json" >/dev/null
    [ -z "$tailnet" ] || sed "s/@TAILNET@/$tailnet/g" "$HERE/tailnet.yaml" | k apply -f - >/dev/null
    h rollout status deployment/headlamp --timeout=5m >/dev/null || die "it did not come up: kubectl -n headlamp get events"
    status
}

status() {
    local tailnet ready
    is_up
    ready=$(h get deployment headlamp -o 'jsonpath={.status.readyReplicas}')
    echo "Headlamp: $([ "${ready:-0}" -ge 1 ] && echo up || echo DOWN)"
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
