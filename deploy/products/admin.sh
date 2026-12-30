#!/usr/bin/env bash
# The part of the product cluster that needs administrator rights. Run once:
#
#   ./admin.sh --check        no rights needed, changes nothing, says what would be done
#   sudo ./admin.sh           does it; a second run does only what is missing
#   sudo ./admin.sh --undo    takes k3s away, leaves all data where it is
#
# It installs one program (k3s) and the files in machine/, both checked against the sums below, and small forwarders.
# It downloads nothing else and starts no other script. It never edits Docker, libvirt or Tailscale.
# Who may use kubectl afterwards: you. Like the group `docker`, that is as good as administrator rights.
set -Eeuo pipefail

VERSION=v1.37.4+k3s1
SHA256=ad6b0a993104a25431e33689048daa021c446e0dbe084da22ab3efe4cea65107

# The files in machine/ as they were reviewed. Anything else is not installed.
SUMS="
28d4d953c0889f29dd5d6c57f0cce93f7a91ba04e96ecee88b323cf630356423  cluster.yaml
1d2eb038e7710a05696048c067e2535a131b488fe916762f5e97ee1b383a44ae  config.yaml
125935a9071735848d7b4380a76f3df8f08d7fc66017f521146bea9171561584  guard.nft
adbf18e2784968943b838f8a6f32a0d7c585dffdcfb66bf13cf68f4e2cddcead  k3s.service
9253b4778bf7285add6b8b0fe9ab839ab5d24cae663daf388b2d0b402810c767  products-guard.service
c4347341ea6c1022f1600ad5893913f967964397f8d7d42cb373d3a5a5205496  products-pods.service
7b4a5c8f90e5b4d5bf5734f26b84f54372d291904ea1216b0b28386b15f4be4e  registries.yaml
fa1c842b79629845d4486f16a08324698ce63df2c3a8d27513d74357278d01ef  stop-pods.sh
"

# name, where it listens, where it leads. The first two are for this machine, the last one is for the products.
FORWARDS="
ingress  127.0.0.1:8480 10.43.0.80:80
registry 127.0.0.1:5000 10.43.0.50:5000
models   10.41.0.1:8000 127.0.0.1:8000
"

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
ETC=/etc/rancher/k3s
DATA=/var/lib/rancher/k3s
UNITS=/etc/systemd/system
DUMPS=/backup/postgres
EXCLUDES=/etc/restic-excludes

say()  { printf '%-6s %s\n' "$1" "$2"; }
stop() { say STOP "$1" >&2; exit 1; }
trap 'say STOP "the last step failed (line $LINENO); nothing after it was done" >&2' ERR

# step TEXT TEST DO...: nothing when TEST says it is done, else DO (with --check: only say so).
CHANGED=0
step() {
    local text=$1 test=$2; shift 2
    if "$test" "$1" "${@:2}"; then say ok "$text"; return; fi
    CHANGED=1
    if [ "$MODE" = check ]; then say would "$text"; return; fi
    "$@"
    say done "$text"
}

# --- the steps: is_... tells whether it is done; it gets the words of the command that would do it

is_k3s() { [ -x /usr/local/bin/k3s ] && echo "$SHA256  /usr/local/bin/k3s" | sha256sum --check --status; }
put_k3s() {
    not_applied
    local tmp; tmp=$(mktemp /usr/local/bin/.k3s.XXXXXX)
    curl -fsSL --retry 3 -o "$tmp" "https://github.com/k3s-io/k3s/releases/download/${VERSION/+/%2B}/k3s" \
        && echo "$SHA256  $tmp" | sha256sum --check --status \
        || { rm -f "$tmp"; stop "k3s could not be downloaded, or its checksum is wrong"; }
    chmod 755 "$tmp"
    mv "$tmp" /usr/local/bin/k3s
}

not_applied() { mkdir -p "$ETC"; touch "$ETC/.not-applied"; }    # a run that was cut off starts k3s anew next time

is_kubectl() { command -v kubectl >/dev/null || [ -e /usr/local/bin/kubectl ]; }

is_file() { cmp -s "$2" "$3"; }                                # put_file FROM TO
put_file() { not_applied; install -D -m 644 "$1" "$2"; }

is_text() { [ "$(cat "$2" 2>/dev/null)" = "$3" ]; }            # put_text TO TEXT
put_text() { not_applied; mkdir -p "$(dirname "$1")"; printf '%s\n' "$2" > "$1"; chmod 644 "$1"; }

# The caller's, or as deploy/factory/switch.sh leaves it: root's, 1770 with the first person's group, who works in it and cannot replace the core's
# backup. The caller is another account then, the administrator's.
is_folder() { [ -d "$DUMPS" ] && { [ "$(stat -c %u "$DUMPS")" = "$OWNER" ] || [ "$(stat -c '%a %u' "$DUMPS")" = "1770 0" ]; }; }
put_folder() { install -d -m 700 -o "$OWNER" -g "$GROUP" "$DUMPS"; }

is_line() { grep -qxF -- "$2" "$EXCLUDES"; }                   # put_line LINE
put_line() {
    [ -z "$(tail -c 1 "$EXCLUDES")" ] || echo >> "$EXCLUDES"   # the last line may lack its end
    printf '%s\n' "$1" >> "$EXCLUDES"
}

is_running() {
    [ "$CHANGED" = 0 ] && [ ! -e "$ETC/.not-applied" ] \
        && systemctl is-active --quiet $ALL_UNITS && systemctl is-enabled --quiet $ALL_UNITS
}
start_all() {
    systemctl daemon-reload
    systemctl --quiet enable $ALL_UNITS
    systemctl restart ${ALL_UNITS/products-pods.service/}      # a restart of k3s leaves the pods running
    systemctl start products-pods.service
    rm -f "$ETC/.not-applied"
}

# Not among the early sockets of the system: those start before every service, so also before the guard.
unit_socket() { printf '%s\n' "[Unit]" "Description=Products: $1, $2 leads to $3" \
    "Requires=products-guard.service" "After=products-guard.service sysinit.target" "DefaultDependencies=no" "Before=shutdown.target" \
    "Conflicts=shutdown.target" "" "[Socket]" "ListenStream=$2" "" "[Install]" "WantedBy=multi-user.target"; }
unit_service() { printf '%s\n' "[Unit]" "Description=Products: forwards $1 to $3" "Requires=products-$1.socket" \
    "After=products-$1.socket" "" "[Service]" "ExecStart=/usr/lib/systemd/systemd-socket-proxyd $3" \
    "DynamicUser=yes" "NoNewPrivileges=yes"; }

ALL_UNITS="products-guard.service products-pods.service k3s.service"
while read -r name _; do [ -z "$name" ] || ALL_UNITS+=" products-$name.socket"; done <<< "$FORWARDS"

# --- before anything is changed

# FROM: where the files are installed from. With rights: a copy that only root can write, so that what was checked is used.
check_files() {
    local wrong
    FROM=$HERE/machine
    if [ "$MODE" = do ]; then
        FROM=$(mktemp -d); trap 'rm -rf "$FROM"' EXIT
        cp -- "$HERE"/machine/* "$FROM/"
    fi
    wrong=$(cd "$FROM" && sed '/^$/d' <<< "$SUMS" | sha256sum --check --quiet 2>&1) \
        || stop "machine/ is not what was reviewed, nothing was changed: ${wrong//$'\n'/; }"
}

# Another Kubernetes shares folders, interfaces and rule names with this one.
no_other_cluster() {
    local unit
    for unit in "$UNITS"/k3s-agent.service {"$UNITS",/usr/lib/systemd/system}/kubelet.service; do
        [ ! -e "$unit" ] || stop "another Kubernetes is here: $unit"
    done
    if [ -e "$UNITS/k3s.service" ] && ! grep -q products-guard "$UNITS/k3s.service"; then
        stop "a k3s that this script did not install is here"
    fi
}

look_first() {
    local tool taken name listen
    [ "$(uname -s)-$(uname -m)" = Linux-x86_64 ] || stop "this is for Linux on x86_64"
    for tool in systemctl curl nft ip iptables sha256sum /usr/lib/systemd/systemd-socket-proxyd; do
        command -v "$tool" >/dev/null || stop "$tool is missing"
    done
    no_other_cluster
    [ ! -e "$UNITS/products-guard.service" ] || return 0       # ours: its own addresses and ports are in use
    taken=$(ip -4 route show table all | grep -E '(^| )10\.4[123]\.' || true)
    [ -z "$taken" ] || stop "the addresses 10.41 to 10.43 are in use here: $taken"
    while read -r name listen _; do
        [[ $listen == 127.* ]] || continue
        [ -z "$(ss -Hltn "sport = :${listen##*:}")" ] || stop "port ${listen##*:} is in use (needed for: $name)"
    done <<< "$FORWARDS"
}

install_all() {
    local name listen target line
    check_files
    look_first
    step "k3s $VERSION in /usr/local/bin" is_k3s put_k3s
    step "the command kubectl" is_kubectl ln -s k3s /usr/local/bin/kubectl
    for name in config.yaml registries.yaml guard.nft cluster.yaml stop-pods.sh; do
        step "$ETC/$name" is_file put_file "$FROM/$name" "$ETC/$name"
    done
    step "$ETC/config.yaml.d/user.yaml: $NAME may use kubectl without sudo" is_text put_text \
        "$ETC/config.yaml.d/user.yaml" "write-kubeconfig-group: \"$GROUP\""
    for name in products-guard.service products-pods.service k3s.service; do
        step "$UNITS/$name" is_file put_file "$FROM/$name" "$UNITS/$name"
    done
    while read -r name listen target; do
        [ -n "$name" ] || continue
        step "forwarder $name: $listen leads to $target" is_text put_text \
            "$UNITS/products-$name.socket" "$(unit_socket "$name" "$listen" "$target")"
        step "forwarder $name: its service" is_text put_text \
            "$UNITS/products-$name.service" "$(unit_service "$name" "$listen" "$target")"
    done <<< "$FORWARDS"
    step "k3s and the forwarders run, also after a reboot" is_running start_all
    step "folder $DUMPS for $NAME" is_folder put_folder
    if [ -e "$EXCLUDES" ]; then
        # Live database files make no good backup; the dumps do. The rest of k3s is made anew from this repository.
        for line in /srv/stacks/postgres/data "$DATA" /var/lib/kubelet; do
            step "$EXCLUDES: $line" is_line put_line "$line"
        done
    else
        say ok "$EXCLUDES does not exist, nothing to exclude"
    fi
    [ "$MODE" = do ] || return 0
    if [ "$CHANGED" = 1 ]; then say done "ready in a minute; then: ./products.sh status"; else say ok "nothing to do"; fi
}

# The firewall rules of k3s are those in its own chains and those that lead there. A comment does not count.
is_ours='{ bare = $0; gsub(/"([^"\\]|\\.)*"/, "", bare)
           ours = bare ~ /^(:|-A )(KUBE|FLANNEL|CNI)-/ || bare ~ / -[jg] (KUBE|FLANNEL|CNI)-/ }'
read_rules() {                         # read_rules iptables|ip6tables: into RULES; stops when it cannot see them all
    RULES=$("$1-save" 2>/dev/null) && ! grep -q "^#.* incompatible" <<< "$RULES" && return    # it may skip a table and go on
    stop "$1-save cannot read the firewall rules, $2:
$({ "$1-save" 2>&1 >/dev/null || true; grep " incompatible" <<< "$RULES" || true; } | head -n 5)"
}

undo_all() {
    local list="" table name
    no_other_cluster
    [ -e "$ETC/.not-applied" ] || [ -e "$ETC/guard.nft" ] || [ -e "$UNITS/products-guard.service" ] || is_k3s \
        || stop "nothing of this script is here, nothing was changed"
    for table in iptables ip6tables; do read_rules "$table" "nothing was changed"; done

    for name in $ALL_UNITS; do [ ! -e "$UNITS/$name" ] || list+=" $name"; done
    [ -z "$list" ] || systemctl --quiet disable --now $list    # k3s first, then the pods: products-pods.service
    while read -r name _; do [ -z "$name" ] || systemctl stop "products-$name.service" 2>/dev/null || true; done <<< "$FORWARDS"
    say done "k3s, the pods and the forwarders are stopped"

    mounts() { awk '$2 ~ "^(/run/k3s|/var/lib/kubelet|/run/netns/cni-)" {print $2}' /proc/self/mounts | sort -ru; }
    for _ in 1 2 3; do mounts | xargs -r -n 1 umount -l 2>/dev/null || true; done    # some are mounted twice
    [ -z "$(mounts)" ] || stop "still mounted: $(mounts | head -n 3)"
    rm -f /run/netns/cni-*
    rm -rf /run/k3s /run/flannel
    for name in cni0 products0; do ip link delete "$name" 2>/dev/null || true; done
    for table in iptables ip6tables; do
        read_rules "$table" "k3s is stopped, its rules and the guard stay"
        [ -n "$(awk "$is_ours ours" <<< "$RULES")" ] || continue
        awk "$is_ours !ours" <<< "$RULES" | "$table-restore"
        read_rules "$table" "k3s is stopped, the guard stays"
        [ -z "$(awk "$is_ours ours" <<< "$RULES")" ] || stop "$table still has rules of k3s; the guard stays"
    done
    for name in "$DATA"/data/current/bin/ipset "$DATA"/data/current/bin/aux/ipset; do
        [ ! -x "$name" ] || "$name" list -n | grep '^KUBE-' | xargs -r -n 1 "$name" destroy || true
    done
    nft delete table inet products_guard 2>/dev/null || true
    say done "its addresses and firewall rules are gone; those of Docker, libvirt and Tailscale stay"

    for name in $ALL_UNITS; do rm -f "$UNITS/$name" "$UNITS/${name%.socket}.service"; done
    systemctl daemon-reload
    [ "$(readlink /usr/local/bin/kubectl || true)" != k3s ] || rm -f /usr/local/bin/kubectl
    rm -rf /usr/local/bin/k3s "$ETC"
    say done "the program, its settings and its units are removed"

    say kept "$DATA: the products and their databases; after another run of this script they are back"
    say kept "$DUMPS: the database dumps"
    say kept "$EXCLUDES: its lines, because the data is still there"
    say note "to delete the products and their databases for good: sudo rm -rf $DATA /var/lib/kubelet"
}

case "${1:-}" in
    "")      MODE=do ;;
    --check) MODE=check ;;
    --undo)  MODE=undo ;;
    *)       stop "use: admin.sh [--check | --undo]" ;;
esac
if [ "$MODE" = check ]; then
    OWNER=${SUDO_UID:-$(id -u)} GROUP=${SUDO_GID:-$(id -g)} NAME=${SUDO_USER:-$(id -un)}
    install_all
    say ok "nothing was changed"
    exit
fi
[ "$(id -u)" = 0 ] || stop "needs administrator rights: sudo ./admin.sh (or --check, which needs none)"
[ "$MODE" != undo ] || { undo_all; exit; }
[ "${SUDO_UID:-0}" != 0 ] || stop "run it with sudo from your own account, so that it knows whose cluster it is"
OWNER=$SUDO_UID GROUP=$SUDO_GID NAME=$SUDO_USER
install_all
