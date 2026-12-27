#!/usr/bin/env bash
# Products on this machine: bring up, look, take away. No administrator rights (admin.sh ran once before).
#
#   ./products.sh push NAME:TAG [FILE]    scan an image of docker, and put it into the registry when it has no serious hole
#   ./products.sh holes [NAME:TAG]        do the images that run now have new serious holes? or: all about one image
#   ./products.sh up NAME VALUES.yaml     bring a product up, or bring it up to date: a copy of its data first, then the new
#                                         version, then its check; when it does not start or answers wrong, the old one
#                                         comes back. With --without-copy at the end: no copy, for a broken database
#                                         Ends with 0: the new version runs; 3: the old version runs again;
#                                         4: the product is down or answers wrong, a person is needed; 1: nothing was changed
#   ./products.sh status [NAME]           all products, or one in detail
#   ./products.sh logs NAME               the last lines the product wrote
#   ./products.sh secret NAME SECRET      make or replace a secret; reads KEY=VALUE lines from standard input
#   ./products.sh key                     make your own key for secrets, once
#   ./products.sh secrets NAME            in the product's repository: change its encrypted secrets in your editor
#   ./products.sh secrets NAME SECRET KEY   the same for one value, read from standard input
#   ./products.sh follow NAME REPOSITORY [--image DIGEST]   from now on what is merged into main there runs by itself
#   ./products.sh ship NAME [REPOSITORY]  what is on main now: build, scan, check; and bring it, when NAME follows main
#   ./products.sh ship --all | --install | --uninstall   all products that follow main; each minute by a timer
#   ./products.sh back NAME               a product that follows main: the version before runs again
#   ./products.sh auto NAME off | on      nothing comes by itself any more, and `up` may be used; or as before
#   ./products.sh unfollow NAME           after `auto NAME off`: Flux forgets the product, which runs on, and `up` owns it
#   ./products.sh flux install | key | remove   the part that brings the versions, and the public half of its key
#   ./products.sh dump NAME               a dump of the database and a copy of the files now
#   ./products.sh remove NAME             a last dump and copy, then everything of the product is deleted but these
set -euo pipefail

# The caller may have closed these two. Open them on nothing, or the next file or pipe of this script takes their numbers.
true >&2 || exec 2> /dev/null
{ true >&1; } 2>/dev/null || exec > /dev/null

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

newest() { ls -1t "$DUMPS/$1" 2>/dev/null | grep "\.$2\$" | head -n 1 || true; }

last_dump() {                          # of the database; with a second word `files`: the last copy of the files
    local file; file=$(newest "$1" "${2:-dump}")
    [ -n "$file" ] && date -r "$DUMPS/$1/$file" '+%Y-%m-%d %H:%M' || echo "none yet"
}

address() { echo "http://$(k -n "$1" get ingress app -o 'jsonpath={.spec.rules[0].host}'):8480"; }

# The volume of the database outlives a database that was switched off.
data() { k -n "$1" get pvc data-db-0 -o name --ignore-not-found; }

# The product's folder, and the nightly job that copies it: only there with `files.dump`.
files() { k -n "$1" get pvc files -o name --ignore-not-found; }
copies() { k -n "$1" get cronjob dump-files -o name --ignore-not-found; }

# Does the rendered chart on standard input hold this object? Kind and name together: a product, and so its namespace,
# may be called `files` too.
holds() { awk -v kind="$1" -v name="$2" '/^---/ {k = ""} /^kind: / {k = $2} /^  name: / && k == kind && $2 == name {found = 1} END {exit !found}'; }

oldest_save() {                        # one word for the table: what is saved worst counts
    local base='' folder='' copied=''
    folder=$(files "$1")
    [ -n "$folder" ] || { last_dump "$1"; return; }
    [ -n "$(copies "$1")" ] || { echo "NO COPY OF FILES"; return; }
    copied=$(last_dump "$1" files); base=$(data "$1")
    [ -z "$base" ] || base=$(last_dump "$1")
    if [ -n "$base" ] && { [ "$base" = "none yet" ] || [[ "$copied" != "none yet" && "$base" < "$copied" ]]; }; then echo "$base"; else echo "$copied"; fi
}

up() {
    local name=${1:-} values=${2:-} claim folder new was='' pending
    local -a hooks=()
    FORCE=()
    name_ok "$name"; [ -f "$values" ] || die "use: products.sh up NAME VALUES.yaml [--without-copy]"
    case "${3:-}" in
        --without-copy) hooks=(--no-hooks) ;;
        '') ;;
        *) die "unknown word: $3 (use: products.sh up NAME VALUES.yaml [--without-copy])" ;;
    esac
    cluster_ok; get_helm
    folder "$name"
    # One `up` at a time, to its very end: the way back of one must not take away the version of the next. follow.py and ship.py
    # hold it too while they change the owner, so the owner is asked under the lock.
    exec 9< "$DUMPS/$name"
    flock -n 9 || die "another up of $name is running. Nothing was changed. Run the same up again when it has ended."
    # One owner of each release: somebody else's change would make Flux forget the version to go back to.
    case "$(python3 "$HERE/follow.py" owner "$name")" in
        up) ;;
        off) FORCE=(--force-conflicts) ;;                  # some fields may still be those of the helm-controller
        flux) die "$name follows main: merge, or \`products.sh auto $name off\` first" ;;
        *) die "it is not clear who owns $name. Nothing was changed." ;;
    esac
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
    folder=$(files "$name")
    if [ -n "$folder" ] && ! holds PersistentVolumeClaim files <<< "$new"; then
        die "$values switches the files of $name off, but they are still there. Nothing was changed.
$(keep_copy "$name")
$(throw_away_files "$name")
  Then run the same up again."
    fi
    pending=$(revision "$name" 'status in (pending-install,pending-upgrade,pending-rollback)')
    if [ -n "$pending" ]; then
        was=$(revision "$name" status=deployed)
        die "another up of $name is running, or one was cut off. Nothing was changed. When none is running:
  $HELM rollback $name ${was:-$pending} --namespace $RELEASES
  Then run the same up again."
    fi
    if [ -n "$folder" ] && [ -z "$(copies "$name")" ] && [ ${#hooks[@]} -eq 0 ]; then
        echo "WARNING: no copy of the files of $name before this version: files.dump was not set until now"
    fi
    # There is a way back only to a version that runs.
    was=$(revision "$name" status=deployed)
    if [ -n "$was" ] && ! came "$name"; then
        echo "$name does not run now, so there is no version to go back to"
        was=''
    fi
    if [ -n "$claim$folder" ] && [ ${#hooks[@]} -eq 0 ] && ! ran "$name"; then
        echo "no version of $name ever ran, so there is nothing to copy"
        hooks=(--no-hooks)
    fi
    NOTES=$(mktemp -d); trap leave EXIT
    # From here on a lost connection stops nothing, a half-made update is worse: neither this script nor what it starts.
    trap '' HUP PIPE
    exec > >(relay) 2>&1; RELAY=$!
    bring "$name" "$was" "$@" ${hooks[@]+"${hooks[@]}"}
    if holds PersistentVolumeClaim files <<< "$new" && ! holds CronJob dump-files <<< "$new"; then
        echo "WARNING: the files of $name are in no backup: files.dump is not set in $values"
    fi
    for _ in $(seq 20); do             # the ingress learns of it a moment later
        [ "$(curl -s -m 2 -o /dev/null -w '%{http_code}' "$(address "$name")" || true)" = 503 ] || break
        sleep 0.5
    done
    if holds Pod check <<< "$new"; then
        echo "asking $name its check ..."
        checked "$name" || go_back "$name" "$was"
    fi
    echo "$name is up: $(address "$name")"
}

leave() {
    [ -z "${WATCHER:-}" ] || kill "$WATCHER" 2>/dev/null || true
    rm -rf "$NOTES"
    [ -z "${RELAY:-}" ] || { exec > /dev/null 2>&1; wait "$RELAY" || true; }     # its last lines come before the end
}

relay() {                              # passes on what is said, and reads on when nobody is there to hear it
    local line
    while IFS= read -r line || [ -n "$line" ]; do printf '%s\n' "$line" 2>/dev/null || true; done
}

helm_on() { "$HELM" "$@" --namespace "$RELEASES" --timeout 15m > /dev/null 2> "$NOTES/helm"; }

revision() {                           # NAME SELECTOR: the newest revision in helm's notes with this status
    k -n "$RELEASES" get secret -l "owner=helm,name=$1,$2" -o 'jsonpath={range .items[*]}{.metadata.labels.version}{"\n"}{end}' --ignore-not-found | sort -n | tail -n 1
}

shape() { k -n "$1" get deployment app -o 'jsonpath={.spec.template}' --ignore-not-found; }

came() {                               # is the version that is wanted there, ready, and no other pod left?
    local seen
    seen=$(k -n "$1" get deployment app --ignore-not-found -o 'jsonpath={.metadata.generation}={.status.observedGeneration} {.spec.replicas}={.status.replicas} {.spec.replicas}={.status.updatedReplicas} {.spec.replicas}={.status.availableReplicas}' 2>/dev/null) || return 1
    [[ "$seen" =~ ^([0-9]+)=([0-9]+)\ ([1-9])=([1-9])\ ([1-9])=([1-9])\ ([1-9])=([1-9])$ ]] || return 1
    [ "${BASH_REMATCH[1]}" = "${BASH_REMATCH[2]}" ] && [ "${BASH_REMATCH[3]}" = "${BASH_REMATCH[4]}" ] \
        && [ "${BASH_REMATCH[5]}" = "${BASH_REMATCH[6]}" ] && [ "${BASH_REMATCH[7]}" = "${BASH_REMATCH[8]}" ]
}

# Did a version of the product ever run? Its deployment is "not available" from its first moment, which is that of the first
# volume; a later moment means that it was available in between. When in doubt it ran, and there is something to copy.
ran() {
    local seen made
    ! came "$1" || return 0
    [ -n "$(shape "$1")" ] || return 0
    seen=$(k -n "$1" get deployment app -o 'jsonpath={range .status.conditions[?(@.type=="Available")]}{.status} {.lastTransitionTime}{end}') || return 0
    [ -n "$seen" ] || return 1         # nobody has looked at it yet
    made=$(k -n "$1" get pvc -o 'jsonpath={range .items[*]}{.metadata.creationTimestamp}{"\n"}{end}' | sort | head -n 1) || return 0
    [[ "$seen" = "False "* ]] && [ -n "$made" ] || return 0
    seen=$(date -d "${seen#* }" +%s) && made=$(date -d "$made" +%s) || return 0
    [ $((seen - made)) -gt 10 ]
}

settled() {                            # waits for it. Neither helm's word nor one look is enough: after a way back the
    local limit late=0                 # deployment still tells the old failure for a moment
    limit=$(k -n "$1" get deployment app -o 'jsonpath={.spec.progressDeadlineSeconds}' --ignore-not-found) || limit=''
    for _ in $(seq $(( (${limit:-180} + 30) / 2 ))); do
        ! came "$1" || return 0
        if [ "$(k -n "$1" get deployment app -o 'jsonpath={.status.conditions[?(@.type=="Progressing")].reason}' 2>/dev/null || true)" = ProgressDeadlineExceeded ]; then
            late=$((late + 1)); [ $late -lt 10 ] || return 1
        else
            late=0
        fi
        sleep 2
    done
    came "$1"
}

why() {                                # NAME [HASHES]: what the newest pod that is not ready says; not those of the version before
    local pod
    pod=$(k -n "$1" get pods -l "role=app${2:+,pod-template-hash notin ($2)}" --sort-by=.metadata.creationTimestamp \
        -o 'jsonpath={range .items[*]}{.metadata.name}{"\n"}{end}' | tail -n 1)
    [ -n "$pod" ] && [ "$(k -n "$1" get pod "$pod" -o 'jsonpath={.status.containerStatuses[0].ready}')" != true ] || return 0
    k -n "$1" get events --field-selector "involvedObject.name=$pod,type=Warning" --sort-by=.lastTimestamp \
        -o 'custom-columns=:.message' --no-headers | tail -n 3
    k -n "$1" logs "$pod" -c app --previous --tail=5 || k -n "$1" logs "$pod" -c app --tail=5
}

watch_new() {                          # notes why the new version is not ready: after the way back its pod is gone
    local said
    while sleep 3; do
        said=$(why "$1" "$2" 2>/dev/null) || true
        [ -z "$said" ] || echo "$said" > "$NOTES/why"
    done
}

tell_why() { if [ -s "$NOTES/why" ]; then sed 's/^/  /' "$NOTES/why"; else tail -n 3 "$NOTES/helm" | cut -c1-600 | sed 's/^/  /'; fi; }

bring() {                              # NAME REVISION-TO-GO-BACK-TO WORDS-FOR-HELM...: comes back only when the new version runs
    local name=$1 was=$2 before old last failed='' bad=''
    shift 2
    before=$(newest_before "$name"); last=$(revision "$name" 'status!=unknown')
    if [ -n "$last" ]; then
        k -n "$name" delete job dump-before dump-files-before --ignore-not-found > /dev/null   # of an earlier up
    fi
    SHAPE=$(shape "$name")
    old=$(k -n "$name" get pods -l role=app -o 'jsonpath={range .items[*]}{.metadata.labels.pod-template-hash}{"\n"}{end}' --ignore-not-found | sort -u | paste -sd, -)
    echo "waiting for $name ..."
    watch_new "$name" "$old" > /dev/null 2>&1 9<&- & WATCHER=$!      # its last sleep must not keep the lock
    disown "$WATCHER"
    # A first installation that fails is not taken away again: often only a secret is missing, and it needs the product to exist.
    [ -z "$was" ] || set -- "$@" --rollback-on-failure --wait
    helm_on upgrade --install --create-namespace "$@" ${FORCE[@]+"${FORCE[@]}"} || bad=yes
    [ -z "$last" ] || failed=$(k -n "$name" get job dump-before dump-files-before -o name --ignore-not-found) || true
    if [ -n "$bad" ] && [ -n "$failed" ]; then
        for failed in $failed; do
            k -n "$name" logs "$failed" --all-containers 2>&1 | tail -n 12 | sed 's/^/  /' || true
            k -n "$name" describe "$failed" 2>/dev/null | grep Warning | tail -n 2 || true
        done
        echo "NO COPY could be made, so there is no new version. $name was not changed."
        echo "  Only when the database or the files are broken and the new version repairs them: the same up with --without-copy"
        came "$name" || down "$name"
        exit 1
    fi
    if [ -n "$bad" ] && [ "$(revision "$name" 'status!=unknown')" = "$last" ]; then
        tell_why; echo "helm refused; $name was not changed."; exit 1
    fi
    newest_before "$name" | grep -vxF -- "$before" | sed "s|^|a copy from before this version: $DUMPS/$name/|" || true
    if [ -n "$bad" ] && [ -n "$was" ]; then
        echo "the new version of $name did not become ready:"; tell_why
        back "$name"
    fi
    if [ -n "$bad" ] || ! settled "$name"; then
        echo "$name is not up yet:"; trouble "$name" || true; tell_why; down "$name"
    fi
    kill "$WATCHER" 2>/dev/null || true; WATCHER=''
}

newest_before() {                      # of the database and of the files, a line each
    local kind
    for kind in dump files; do ls -1 "$DUMPS/$1" 2>/dev/null | grep -E -- "-before\.$kind\$" | sort | tail -n 1 || true; done
}

checked() {                            # the product's own question, `check` in its values file; without one there is nothing to ask
    ! helm_on test "$1" || return 0
    k -n "$1" logs pod/check -c check --tail=12 2>/dev/null | sed 's/^/  /' || true
    k -n "$1" get events --field-selector involvedObject.name=check,type=Warning -o 'custom-columns=:.message' --no-headers 2>/dev/null \
        | tail -n 2 | sed 's/^/  /' || true
    return 1
}

go_back() {                            # NAME REVISION: the new version runs, but its check failed
    echo "the new version of $1 is ready, but its check failed (above)."
    if [ -z "$2" ]; then
        echo "$1 runs and ANSWERS WRONG, and there is no version to go back to: it NEEDS YOU."
        exit 4
    fi
    echo "going back ..."
    helm_on rollback "$1" "$2" --wait ${FORCE[@]+"${FORCE[@]}"} || true         # what counts is what runs then
    back "$1"
}

back() {                               # after helm went back: does the old version really run, and answer?
    if ! settled "$1" || [ "$(shape "$1")" != "$SHAPE" ]; then
        echo "the old version of $1 did not come back:"; why "$1" 2>/dev/null | sed 's/^/  /' || true
        down "$1"
    fi
    if ! checked "$1"; then
        echo "$1 WENT BACK to the version before, but that one fails its check too (above): it NEEDS YOU."
        decide "$1"; exit 4
    fi
    echo "$1 WENT BACK: the version from before runs again, at $(address "$1"). The new one needs a repair."
    exit 3
}

down() {
    if came "$1"; then echo "$1 runs, but the update broke off half-way: it NEEDS YOU."; else echo "$1 is DOWN and NEEDS YOU."; fi
    decide "$1"; exit 4
}

decide() {
    local copy; copy=$(newest_before "$1")
    [ -n "$copy" ] || return 0
    echo "  Repair the new version and run up again (nothing is lost), or bring a copy back (what was written after it is lost):"
    echo "  README.md, \"Dumps\" and \"Files\", says how. The newest from before a version:"
    sed "s|^|  $DUMPS/$1/|" <<< "$copy"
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
            "$memory" "$restarts" "$(oldest_save "$name")" "$(address "$name" 2>/dev/null)"
    done
}

status_one() {
    known "$1"
    local tailnet folder path
    echo "$1"
    echo "  on this machine:  $(address "$1")"
    tailnet=$(k -n "$1" get ingressroute tailnet -o 'jsonpath={.spec.routes[0].match}' --ignore-not-found 2>/dev/null | cut -d'`' -f4) || tailnet=''      # a cluster without Traefik
    if [ -n "$tailnet" ]; then
        echo "  through Tailscale: https://$tailnet"
        echo "                    (once: tailscale serve --bg --https=${tailnet##*:} http://127.0.0.1:8480)"
    fi
    echo "  last dump:        $(last_dump "$1") in $DUMPS/$1"
    if [ -n "$(data "$1")" ]; then
        echo "  database:         $(k -n "$1" exec db-0 -- du -sh /var/lib/postgresql 2>/dev/null | cut -f1 || echo "?") on the disk, $(k -n "$1" get pvc data-db-0 -o 'jsonpath={.spec.resources.requests.storage}') asked for (not enforced)"
    fi
    folder=$(files "$1")
    if [ -n "$folder" ]; then
        path=$(k -n "$1" get deployment app -o 'jsonpath={.spec.template.spec.containers[0].volumeMounts[?(@.name=="files")].mountPath}' --ignore-not-found)
        echo "  files:            $(k -n "$1" exec deployment/app -c app -- du -sh "$path" 2>/dev/null | cut -f1 || echo "?") on the disk in $path, $(k -n "$1" get pvc files -o 'jsonpath={.spec.resources.requests.storage}') asked for (not enforced)"
        if [ -n "$(copies "$1")" ]; then
            echo "  last copy:        $(last_dump "$1" files) in $DUMPS/$1"
        else
            echo "  last copy:        NONE IS MADE, the files are in no backup: files.dump is not set (last one: $(last_dump "$1" files))"
        fi
    fi
    python3 "$HERE/follow.py" status "$1" || true
    echo "  limits in use:    $(k -n "$1" get resourcequota product -o go-template='memory {{index .status.used "limits.memory"}} of {{index .status.hard "limits.memory"}}, processors {{index .status.used "limits.cpu"}} of {{index .status.hard "limits.cpu"}}, disk {{index .status.used "limits.ephemeral-storage"}} of {{index .status.hard "limits.ephemeral-storage"}}, pods {{.status.used.pods}} of {{.status.hard.pods}}')"
    echo
    k -n "$1" get pods -o 'custom-columns=POD:.metadata.name,STATE:.status.phase,READY:.status.containerStatuses[*].ready,RESTARTS:.status.containerStatuses[*].restartCount,LAST END:.status.containerStatuses[*].lastState.terminated.reason'
    trouble "$1"
}

secret() {
    known "$1"; [ -n "${2:-}" ] || die "use: products.sh secret NAME SECRET < file with KEY=VALUE lines"
    [ "$2" != db ] || die "the secret db belongs to the database"
    # The open values touch no file. cat, because /dev/stdin cannot be opened when it is a socket, as over ssh.
    cat | k -n "$1" create secret generic "$2" --from-env-file=/dev/stdin --dry-run=client -o yaml | k apply -f - >/dev/null
    echo "secret $2 is set; the product sees it at its next start: kubectl -n $1 rollout restart deployment/app"
}

dump() {
    local folder base bad=''
    known "$1"; folder "$1"
    folder=$(files "$1"); base=$(data "$1")
    if [ -n "$base" ] || [ -z "$folder" ]; then dump_job "$1" dump || bad="the dump failed"; fi
    if [ -n "$folder" ]; then          # also after a failed dump: one of the two is better than none
        if [ -z "$(copies "$1")" ]; then
            bad="${bad:+$bad; }the files of $1 cannot be copied: files.dump is not set in its values file"
        else
            dump_job "$1" dump-files || bad="${bad:+$bad; }the copy of the files failed"
        fi
    fi
    [ -z "$bad" ] || die "$bad"
}

dump_job() {                           # NAME CRONJOB: one run of a nightly job, now
    local job good='' failed
    job=$2-$(date -u +%H%M%S)
    k -n "$1" create job "$job" --from="cronjob/$2" >/dev/null || return 1
    for _ in $(seq 120); do            # ten minutes; a dump that failed ends the wait earlier
        if k -n "$1" wait --for=condition=complete "job/$job" --timeout=5s >/dev/null 2>&1; then good=yes; break; fi
        failed=$(k -n "$1" get job "$job" -o 'jsonpath={.status.conditions[?(@.type=="Failed")].status}') || true
        [ "$failed" != True ] || break
    done
    k -n "$1" logs "job/$job" --all-containers || true
    k -n "$1" delete job "$job" >/dev/null || true
    [ -n "$good" ]
}

throw_away() {
    echo "  To delete the data for good (last dump: $(last_dump "$1")):"
    echo "  kubectl -n $1 delete statefulset/db pvc/data-db-0 --ignore-not-found"
}

keep_copy() {
    if [ -n "$(copies "$1")" ]; then
        echo "  To keep a copy: ./products.sh dump $1"
    else
        echo "  To keep a copy: ./products.sh up $1 VALUES.yaml with files.path and files.dump set, then ./products.sh dump $1"
    fi
}

throw_away_files() {                   # the product goes first: a folder in use is not deleted
    echo "  To delete the files for good (last copy: $(last_dump "$1" files)):"
    echo "  kubectl -n $1 delete deployment/app pvc/files --ignore-not-found"
}

name_final() {                         # NAME KIND: the copy just made becomes one that is never cleaned up
    local file; file=$(newest "$1" "$2")
    [[ "$file" != *-nightly."$2" ]] || mv "$DUMPS/$1/$file" "$DUMPS/$1/${file%-nightly."$2"}-final.$2"
}

remove() {
    local claim base folder copier dumper hooks=()
    known "$1"; folder "$1"; get_helm
    folder=$(files "$1"); copier=$(copies "$1")
    if [ -n "$folder" ] && [ -z "$copier" ]; then
        die "the files of $1 are in no copy, and files.dump is not set. Nothing was deleted.
  To keep a copy: ./products.sh up $1 VALUES.yaml with files.dump set, then remove again.
$(throw_away_files "$1")
  Then run remove again."
    fi
    claim=$(data "$1"); base=$(k -n "$1" get statefulset db -o name --ignore-not-found)
    python3 "$HERE/follow.py" stop "$1" || die "Flux could not be stopped for $1. Nothing was deleted."
    if [ -n "$claim" ] && [ -z "$base" ]; then
        die "the database of $1 is switched off, but its data is still there and cannot be dumped. Nothing was deleted.
  To keep a dump: ./products.sh up $1 VALUES.yaml with the database switched on, then remove again.
$(throw_away "$1")
  Then run remove again."
    fi
    if [ -n "$claim$base$folder" ]; then
        # Dump before helm is asked: a release whose own last dump fails is left half removed, and up refuses it.
        echo "a last dump, then $1 is deleted ..."
        if [ -n "$claim$base" ]; then
            dump_job "$1" dump || die "the last dump of $1 failed. Nothing was deleted.
$(throw_away "$1")
  Then run remove again."
        fi
        if [ -n "$folder" ]; then
            dump_job "$1" dump-files || die "the last copy of the files of $1 failed. Nothing was deleted.
$(throw_away_files "$1")
  Then run remove again."
        fi
        # helm makes both once more, as the last ones. Of a part deleted by hand it cannot, and would stop half-way: then
        # the ones made here are the last.
        dumper=$(k -n "$1" get cronjob dump -o name --ignore-not-found)
        if { [ -n "$dumper" ] && [ -z "$claim$base" ]; } || { [ -n "$copier" ] && [ -z "$folder" ]; }; then
            hooks=(--no-hooks)
            [ -z "$claim$base" ] || name_final "$1" dump
            [ -z "$folder" ] || name_final "$1" files
        fi
    else
        echo "$1 has no database and no files, so no dump; it is deleted ..."
        hooks=(--no-hooks)             # helm may still know a last dump, of a database deleted by hand
    fi
    python3 "$HERE/follow.py" forget "$1" || die "Flux does not let go of $1. Nothing was deleted; run remove again"
    if ! "$HELM" uninstall "$1" --ignore-not-found --namespace "$RELEASES" --wait --timeout 15m ${hooks[@]+"${hooks[@]}"} >/dev/null; then
        k -n "$1" logs job/dump-final 2>/dev/null || true
        k -n "$1" logs job/dump-files-final --all-containers 2>/dev/null || true
        die "$1 was not deleted completely; run remove again"
    fi
    k wait --for=delete "namespace/$1" --timeout=180s >/dev/null 2>&1 || true
    [ -z "$(k get namespace "$1" -o name --ignore-not-found)" ] || die "$1 is still being deleted: kubectl get namespace $1"
    echo "$1 is gone. Its dumps stay in $DUMPS/$1:"
    ls -1 "$DUMPS/$1" | sed 's/^/  /'
}

command=${1:-}; [ $# -eq 0 ] || shift
case "$command" in
    push)   exec python3 "$HERE/scan.py" push "$@" ;;
    holes)  [ $# -gt 0 ] || cluster_ok; exec python3 "$HERE/scan.py" holes "$@" ;;
    key|secrets) exec python3 "$HERE/sealed.py" "$command" "$@" ;;
    follow|back|auto) get_helm; exec python3 "$HERE/follow.py" "$command" "$@" ;;
    unfollow) name_ok "${1:-}"; python3 "$HERE/follow.py" forget "$1"; echo "$1 is no longer brought by Flux; \`up\` owns it" ;;
    flux)   exec python3 "$HERE/controllers.py" "$@" ;;
    ship)   exec python3 "$HERE/ship.py" "$@" ;;
    helm)   get_helm; echo "$HELM" ;;  # for ship.py: where the pinned helm is
    up)     up "$@" ;;
    status) cluster_ok; if [ $# -gt 0 ]; then name_ok "$1"; status_one "$1"; else status_all; fi ;;
    logs)   name_ok "${1:-}"; cluster_ok; known "$1"; k -n "$1" logs deployment/app -c app --tail=100 ;;
    secret|dump|remove) name_ok "${1:-}"; cluster_ok; "$command" "$@" ;;
    *)      sed -n '2,/^set /p' "$0" | sed '$d; s/^# \{0,1\}//'; exit 2 ;;
esac
