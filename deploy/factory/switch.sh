#!/bin/sh
# The factory's core gets an account of its own (docs/design/STORE.md 5.1 and 8.1). READ THIS FILE FIRST; it runs as root.
#
#   sudo sh switch.sh [--dry-run] ve=ACCOUNT [ID=ACCOUNT ...]    switch; again with one more ID=ACCOUNT for a further person
#   sudo sh switch.sh [--dry-run] --back                         the state before, while nobody but the first person has a task
#
# BEFORE IT: the first person ran `ccbridge factory move`. That froze their state and packed what the core needs into
# <home>/.ccbridge/factory-move/. AFTER IT: each person's program finds the core, and the first person's freeze ends.
#
# RUN A COPY THAT NOBODY ELSE CAN WRITE: copy the folder deploy/ of the checkout into the administrator's home, read it there, run it
# there. Everything that root installs comes from this file or from the files beside it (ccb-helper.py, ../postgres/), never from a home.
#
# WHAT ROOT DOES HERE, and nothing else:
#   1  refuses accounts that are missing or as good as root; nothing is changed until every check has passed
#   2  the system user `factory`, the group `people`, the folders of /srv/factory and /srv/factory-in
#   3  AS factory: fills /srv/factory/app/ from the pack and tries each program there. One fails: stop, nothing was given away
#   4  the server's folders change hands (the server stands still meanwhile), the compose file becomes root's
#   5  units, tmpfiles.d, the helper; starts them
# A program that lies in /srv/factory is never run by root: it belongs to `factory`, and merge suites run as `factory`.
# Each step looks first whether it is done, so a run that broke off is repeated with the same command, and a second run changes nothing.
set -eu
umask 022
PATH=/usr/sbin:/usr/bin:/sbin:/bin
export PATH
unset CDPATH ENV PYTHONPATH PYTHONHOME GIT_DIR GIT_WORK_TREE 2>/dev/null || :
LC_ALL=C
export LC_ALL

SRV=/srv/factory                    # the core's home and its ccbridge home
IN=/srv/factory-in                  # ACCOUNT/: what a person hands to the core (branches to merge); that person writes, the core reads
STACK=/srv/stacks/postgres          # the server's folder
BACKUP=/backup/postgres             # the server's backup
STATE=/var/lib/ccbridge-switch      # root's own notes, for --back
UNITS=/etc/systemd/system
USERUNITS=/etc/systemd/user
TMPFILES=/etc/tmpfiles.d/factory.conf
HELPER=/usr/local/lib/ccb-helper/ccb-helper.py
BIN=/usr/local/bin/ccbridge
HELPERBIN=/usr/local/bin/ccb-helper  # a link to it: called with words it is the client
CORE=factory
GROUP=people
FORBIDDEN="root sudo wheel admin docker libvirt libvirt-qemu kvm lxd incus incus-admin disk shadow"   # who is in one of them is as good as root

DRY= BACK= PAIRS= CHANGED=0
HERE=$(cd "$(dirname "$0")" && pwd -P)
cd /                                # whom we act for may not read the folder we were started in

say()  { printf '%s\n' "$*"; }
die()  { printf 'switch.sh: %s\n' "$*" >&2; exit 1; }
# One step that changes something: said, and with --dry-run only said.
do_()  { CHANGED=$((CHANGED + 1)); say "  $*"; [ -n "$DRY" ] || "$@"; }
# The file $2 gets the text on stdin (mode $1, root's): only when it differs.
put()  {
    text=$(cat; echo .); text=${text%.}
    if [ -f "$2" ] && [ ! -L "$2" ] && [ "$(cat "$2"; echo .)" = "$text." ] && [ "$(stat -c '%a %u' "$2")" = "$1 0" ]; then return 0; fi
    CHANGED=$((CHANGED + 1)); say "  write $2 ($1)"
    [ -z "$DRY" ] || return 0
    mkdir -p "$(dirname "$2")"
    tmp=$(mktemp "$2.XXXXXX"); printf '%s' "$text" >"$tmp"; chmod "$1" "$tmp"; chown root:root "$tmp"; mv -f "$tmp" "$2"
}
# The folder $3 with mode $1 and owner $2; never through a link.
folder() {
    [ ! -L "$3" ] || die "$3 is a link: nothing goes through it"
    if [ -d "$3" ] && [ "$(stat -c '%a %U:%G' "$3")" = "$1 $2" ]; then return 0; fi
    [ -d "$3" ] || do_ mkdir "$3"
    do_ chown -h "$2" "$3"
    do_ chmod "$1" "$3"
}
core() { runuser -u "$CORE" -- env -i HOME="$SRV" PATH=/usr/bin:/bin LC_ALL=C.UTF-8 CCBRIDGE_HOME="$SRV" "$@"; }
# The core's own steps, by the version that the pack brought.
steps() { core sh -c 'cd "$1" && shift && exec python3 -m ccbridge.factory_core "$@"' sh "$SRV/app/ccbridge" "$@"; }
person() { who=$1; shift; runuser -u "$who" -- env -i HOME="$(home_of "$who")" PATH=/usr/bin:/bin LC_ALL=C.UTF-8 "$@"; }
home_of() { getent passwd "$1" | cut -d: -f6; }
compose() { docker compose -p "$(project)" -f "$STACK/compose.yaml" "$@"; }
project() { printf 'ccbridge-store-%s' "$(printf %s "$STACK" | sha256sum | cut -c1-12)"; }
have_unit() { systemctl is-active --quiet "$1" && systemctl is-enabled --quiet "$1"; }

# --- 1. the words and the checks: nothing is changed here -------------------------------------------------------------
for w in "$@"; do
    case $w in
        --dry-run) DRY=1 ;;
        --back) BACK=1 ;;
        *=*) id=${w%%=*} account=${w#*=}
             printf '%s' "$id" | grep -Eqx '[a-z][a-z0-9]{0,15}' || die "$id is no id of a person"
             printf '%s' "$account" | grep -Eqx '[a-z_][a-z0-9_-]{0,31}' || die "$account is no name of an account"
             case " $PAIRS " in *" $id="*|*"=$account "*) die "$w: that id or account is named twice" ;; esac
             PAIRS="${PAIRS:+$PAIRS }$w" ;;
        *) die "unknown word $w (the first lines of this file say how it is called)" ;;
    esac
done
[ -n "$DRY" ] || [ "$(id -u)" = 0 ] || die "root only (or --dry-run)"
for p in getent runuser systemctl systemd-tmpfiles sha256sum git python3 docker; do
    command -v "$p" >/dev/null || die "the program $p is missing"
done

check_account() {
    line=$(getent passwd "$1") || die "there is no account $1: this script makes none for a person"
    [ "$1" != "$CORE" ] || die "$CORE is the core's account, not a person's"
    [ "$(printf %s "$line" | cut -d: -f3)" -ge 1000 ] || die "$1 is a system account"
    for g in $(id -nG "$1"); do
        case " $FORBIDDEN " in *" $g "*) die "$1 is in the group $g, which is as good as root: take it out first (gpasswd -d $1 $g)" ;; esac
    done
    h=$(home_of "$1")
    [ -d "$h" ] || die "$1 has no home $h"
    [ "$(stat -c %U "$h")" = "$1" ] || die "$h does not belong to $1"
    case $(stat -c %a "$h") in *00) ;; *) die "$h is open to others: chmod 0700 $h" ;; esac
}
check_core() {          # an account `factory` that is there must be the one this script makes
    line=$(getent passwd "$CORE") || return 0
    [ "$(printf %s "$line" | cut -d: -f3)" -lt 1000 ] && [ "$(printf %s "$line" | cut -d: -f6)" = "$SRV" ] \
        || die "there is an account $CORE that this script did not make"
    for g in $(id -nG "$CORE"); do
        case $g in "$CORE"|"$GROUP") ;; *) die "$CORE is in the group $g: it may be in none but its own and $GROUP" ;; esac
    done
}

# --- the way back ------------------------------------------------------------------------------------------------------
back() {
    [ -f "$STATE/owner" ] || die "there is nothing to take back: $STATE/owner is not there"
    read -r first uid gid mode <"$STATE/owner"
    getent passwd "$first" >/dev/null || die "the account $first is gone"
    if [ -z "$DRY" ] && [ ! -f "$STATE/going-back" ]; then
        steps others || die "refused, nothing was changed: somebody else has a task, or the server could not be asked"
    fi
    say "back to the account $first:"
    [ -n "$DRY" ] || : >"$STATE/going-back"             # from here on it is repeated until it is through
    for u in factory.service ccb-helper.service factory-dump.timer; do
        [ ! -f "$UNITS/$u" ] || do_ systemctl disable --now "$u"
    done
    for u in $(cd "$STATE" && ls people.d 2>/dev/null); do
        do_ systemctl --user -M "$u@" stop factory-runner.service || say "  (the program of $u was not running)"
    done
    if [ ! -f "$STATE/returned" ]; then
    do_ compose --profile backup stop
    do_ chown -hR "$uid:$gid" "$STACK/data" "$STACK/run"
    [ ! -d "$STACK/dump" ] || [ -n "$(ls -A "$STACK/dump")" ] || do_ rmdir "$STACK/dump"
    [ ! -d "$STACK/dump" ] || do_ chown -hR "$uid:$gid" "$STACK/dump"
    [ ! -d "$BACKUP" ] || do_ chown -hR "$uid:$gid" "$BACKUP"
    do_ rm -f "$STACK/.env"
    do_ cp -P --preserve=mode,timestamps "$STATE/env" "$STACK/.env"
    # started by the files that are root's; only then the ones from before come back, which $first may write
    do_ compose up -d postgres
    [ ! -f "$STATE/barman" ] || { do_ compose --profile backup build barman; do_ compose --profile backup up -d barman; }
    [ -n "$DRY" ] || : >"$STATE/returned"
    fi
    for f in $(cd "$STATE/files" 2>/dev/null && ls); do
        [ "$f" != ccbridge ] || continue
        do_ rm -rf "$STACK/$f"
        do_ cp -R --preserve=mode,timestamps "$STATE/files/$f" "$STACK/$f"
        do_ chown -hR "$uid:$gid" "$STACK/$f"
    done
    for f in compose.yaml postgresql.conf pg_hba.conf barman; do        # what this script brought and was not there
        [ ! -d "$STATE/files" ] || [ -e "$STATE/files/$f" ] || [ ! -e "$STACK/$f" ] || do_ rm -rf "$STACK/$f"
    done
    do_ chown -h "$uid:$gid" "$STACK/.env" "$STACK"
    do_ chmod "$mode" "$STACK"
    for f in "$UNITS/factory.service" "$UNITS/ccb-helper.service" "$UNITS/factory-dump.service" "$UNITS/factory-dump.timer" \
             "$USERUNITS/factory-runner.service" "$USERUNITS/default.target.wants/factory-runner.service" "$TMPFILES" "$BIN" "$HELPERBIN" "$HELPER"; do
        [ ! -e "$f" ] && [ ! -L "$f" ] || do_ rm -f "$f"
    done
    for d in "$(dirname "$HELPER")" "$USERUNITS/default.target.wants"; do       # when nothing else is in it
        [ ! -d "$d" ] || [ -n "$(ls -A "$d")" ] || do_ rmdir "$d"
    done
    [ ! -f "$STATE/files/ccbridge" ] || do_ cp -p "$STATE/files/ccbridge" "$BIN"
    do_ systemctl daemon-reload
    do_ rm -rf /run/factory /run/factory-people /run/ccb-helper
    # what the core made since (merges that may not be pushed yet) is kept, for root alone
    keep=$SRV-was-$(date +%Y%m%d-%H%M%S)
    [ ! -d "$SRV" ] || { do_ mv "$SRV" "$keep"; do_ chown -hR root:root "$keep"; do_ chmod 0700 "$keep"; }
    [ ! -d "$IN" ] || do_ rm -rf "$IN"
    if getent passwd "$CORE" >/dev/null; then do_ userdel "$CORE"; fi
    if getent group "$CORE" >/dev/null; then do_ groupdel "$CORE"; fi
    if getent group "$GROUP" >/dev/null; then do_ groupdel "$GROUP"; fi
    do_ rm -rf "$STATE"
    say "done. The server is $first's again; what the core had is in $keep. $first now runs: ccbridge factory move --back"
}
if [ -n "$BACK" ]; then
    [ -z "$PAIRS" ] || die "--back takes no accounts"
    back
    exit 0
fi

[ -n "$PAIRS" ] || die "name the people: ve=ACCOUNT ID=ACCOUNT"
FIRST=${PAIRS%% *} FIRST=${FIRST#*=}
for x in $PAIRS; do check_account "${x#*=}"; done
check_core
[ ! -f "$STATE/going-back" ] || die "a way back is under way: finish it with --back"
for f in ccb-helper.py ../postgres/compose.yaml ../postgres/postgresql.conf ../postgres/pg_hba.conf; do
    [ -f "$HERE/$f" ] || die "$HERE/$f is missing: copy the whole folder deploy/"
done
[ -d "$STACK/data" ] && [ ! -L "$STACK" ] || die "$STACK holds no server"
if [ -f "$STATE/owner" ]; then
    read -r was _ _ <"$STATE/owner"
    [ "$was" = "$FIRST" ] || die "the server was $was's: the first person stays the same"
else
    [ "$(stat -c %U "$STACK/data")" = "$FIRST" ] || die "$STACK/data does not belong to $FIRST"
    [ -f "$STACK/.env" ] && [ ! -L "$STACK/.env" ] || die "$STACK/.env is no file of its own: root copies nothing through a link"
fi
PACK=$(home_of "$FIRST")/.ccbridge/factory-move
READY=
[ ! -f "$STATE/given" ] || READY=1
[ -n "$READY" ] || [ -n "$DRY" ] || person "$FIRST" test -f "$PACK/MANIFEST.sha256" \
    || die "$FIRST has packed nothing: they run \`ccbridge factory move\` first"

# --- 2. the account, the group, the folders ----------------------------------------------------------------------------
say "accounts and folders:"
getent group "$GROUP" >/dev/null || do_ groupadd --system "$GROUP"
getent passwd "$CORE" >/dev/null || do_ useradd --system --user-group --home-dir "$SRV" --no-create-home --shell /usr/sbin/nologin "$CORE"
for a in "$CORE" $(for x in $PAIRS; do echo "${x#*=}"; done); do
    case " $(id -nG "$a" 2>/dev/null) " in *" $GROUP "*) ;; *) do_ gpasswd -a "$a" "$GROUP" ;; esac
done
folder 700 root:root "$STATE"
folder 711 "$CORE:$CORE" "$SRV"
folder 755 root:root "$IN"
for x in $PAIRS; do folder 2750 "${x#*=}:$CORE" "$IN/${x#*=}"; done

# --- 3. the core's programs, filled and tried as `factory`, before anything is given away ------------------------------
if [ -z "$READY" ]; then
    say "the core's programs (as $CORE; the pack is read as $FIRST):"
    do_ core mkdir -p "$SRV/app" "$SRV/repos" "$SRV/incoming"
    if [ -n "$DRY" ]; then
        say "  copy $PACK to $SRV/incoming and compare every hash"
        say "  fill $SRV/app and try each program in it"
    else
        CHANGED=$((CHANGED + 1))
        core sh -c 'rm -rf "$1" && mkdir -m 0700 "$1"' sh "$SRV/incoming"
        person "$FIRST" tar -C "$PACK" -cf - . | core tar -C "$SRV/incoming" --no-same-owner -xf -
        core sh -c 'cd "$1" && sha256sum --check --quiet --strict MANIFEST.sha256' sh "$SRV/incoming" \
            || die "the pack did not arrive as it was made. Nothing was given away; the old board starts as before"
        # the version to run, from the pack's copy of the repository; the rest is that version's own work
        core sh -c '
            set -eu
            cd "$1"; at=$(cat incoming/commit); new=app/ccbridge-$at
            if [ ! -d "$new" ]; then
                rm -rf "$new.new"; git clone -q incoming/ccbridge.bundle "$new.new"
                git -C "$new.new" checkout -q --detach "$at"; mv "$new.new" "$new"
            fi
            ln -sfn "ccbridge-$at" app/ccbridge.new; mv -Tf app/ccbridge.new app/ccbridge' sh "$SRV" \
            || die "the core's ccbridge could not be made. Nothing was given away; the old board starts as before"
        steps fill "$SRV/incoming" && steps try \
            || die "a program of the core does not run. Nothing was given away; the old board starts as before"
    fi

    # --- 4. the server changes hands ------------------------------------------------------------------------------------
    say "the server:"
    if [ ! -f "$STATE/owner" ]; then
        do_ cp -P --preserve=mode,timestamps "$STACK/.env" "$STATE/env"     # the folder $STATE is root's alone
        do_ rm -rf "$STATE/files"                       # as they are now, for --back
        do_ mkdir "$STATE/files"
        for f in compose.yaml postgresql.conf pg_hba.conf barman; do [ ! -e "$STACK/$f" ] || do_ cp -R --preserve=mode,timestamps "$STACK/$f" "$STATE/files/$f"; done
        [ ! -f "$BIN" ] || do_ cp -p "$BIN" "$STATE/files/ccbridge"
        CHANGED=$((CHANGED + 1)); say "  note whose it was"
        [ -n "$DRY" ] || { printf '%s %s\n' "$FIRST" "$(stat -c '%u %g' "$STACK/data") $(stat -c %a "$STACK")" >"$STATE/owner.new"; mv "$STATE/owner.new" "$STATE/owner"; }
    fi
    WITH_BACKUP=
    [ -n "$DRY" ] || [ -z "$(compose --profile backup ps -aq barman 2>/dev/null)" ] || : >"$STATE/barman"
    [ ! -f "$STATE/barman" ] || WITH_BACKUP=1
    # by the containers' label, not by the compose file that is there: until now a person could write it
    ids=$([ -n "$DRY" ] || docker ps -q --filter "label=com.docker.compose.project=$(project)")
    [ -z "$ids" ] || do_ docker stop -t 60 $ids
    do_ chown -h root:root "$STACK"
    do_ chmod 755 "$STACK"
    for d in data run dump; do
        [ ! -L "$STACK/$d" ] || die "$STACK/$d is a link: nothing goes through it"
        [ ! -d "$STACK/$d" ] || do_ chown -hR "$CORE:$CORE" "$STACK/$d"
    done
    [ -L "$BACKUP" ] || [ ! -d "$BACKUP" ] || do_ chown -hR "$CORE:$CORE" "$BACKUP"
    for f in compose.yaml postgresql.conf pg_hba.conf; do do_ rm -f "$STACK/$f"; put 644 "$STACK/$f" <"$HERE/../postgres/$f"; done
    do_ rm -rf "$STACK/barman"
    do_ cp -R "$HERE/../postgres/barman" "$STACK/barman"
    [ -n "$DRY" ] || { u=$(id -u "$CORE") g=$(id -g "$CORE"); }
    tag=$(sed -n 's/^STORE_BARMAN_TAG=\([A-Za-z0-9._-]*\)$/\1/p' "$STATE/env" 2>/dev/null || :)
    do_ rm -f "$STACK/.env"
    put 644 "$STACK/.env" <<END
STORE_UID=${u:-0}
STORE_GID=${g:-0}
COMPOSE_PROJECT_NAME=$(project)
STORE_BACKUP=$BACKUP
STORE_BARMAN_PASS=$SRV/store/barman.pass
STORE_BARMAN_TAG=${tag:-none}-core
END
    [ -n "$DRY" ] || steps accept "$SRV/incoming" || die "the core could not take over the settings. Repeat this command, or --back"
    do_ compose up -d --force-recreate postgres
    [ -z "$WITH_BACKUP" ] || { do_ compose --profile backup build barman; do_ compose --profile backup up -d barman; }
    [ -n "$DRY" ] || : >"$STATE/given"
fi

# --- 5. units, tmpfiles.d, the helper ----------------------------------------------------------------------------------
say "units and folders of /run:"
put 755 "$HELPER" <"$HERE/ccb-helper.py"
[ "$(readlink "$HELPERBIN" 2>/dev/null)" = "$HELPER" ] || do_ ln -sfn "$HELPER" "$HELPERBIN"
put 755 "$BIN" <<END
#!/bin/sh
# Every person's \`ccbridge\`: the version that the core runs (one on both sides of the door). Written by switch.sh.
# The link is followed once: an update that moves it does not mix two versions in one command.
exec "\$(readlink -f "$SRV/app/ccbridge")/bin/ccbridge" "\$@"
END
put 644 "$TMPFILES" <<END
# made by switch.sh: the core's sockets, and one folder for each person's terminal server
d /run/factory 0750 $CORE $GROUP -
d /run/factory-people 0755 root root -
$(for x in $PAIRS; do echo "d /run/factory-people/${x#*=} 2710 ${x#*=} $CORE -"; done)
END
put 644 "$UNITS/factory.service" <<END
[Unit]
Description=ccbridge: the factory's core (board, door, merge queue)
After=network.target docker.service

[Service]
User=$CORE
Group=$CORE
SupplementaryGroups=$GROUP
Environment=HOME=$SRV CCBRIDGE_HOME=$SRV PYTHONUNBUFFERED=1
WorkingDirectory=$SRV/app/ccbridge
ExecStart=/usr/bin/python3 -m ccbridge.factory_core serve
Restart=always
RestartSec=2
KillMode=process
UMask=0077
MemoryMin=512M
NoNewPrivileges=yes
ProtectSystem=strict
ReadWritePaths=$SRV $STACK/dump /run/factory
ProtectHome=yes
TemporaryFileSystem=/tmp:mode=1777 /var/tmp:mode=1777

[Install]
WantedBy=multi-user.target
END
put 644 "$UNITS/ccb-helper.service" <<END
[Unit]
Description=ccbridge: fixed verbs for lab machines and models
After=factory.service

[Service]
ExecStart=/usr/bin/python3 -I $HELPER serve
RuntimeDirectory=ccb-helper
RuntimeDirectoryMode=0755
Restart=always
RestartSec=2
ProtectHome=yes
PrivateTmp=yes

[Install]
WantedBy=multi-user.target
END
put 644 "$UNITS/factory-dump.service" <<END
[Unit]
Description=ccbridge: the daily dump of the store

[Service]
Type=oneshot
User=$CORE
Environment=HOME=$SRV CCBRIDGE_HOME=$SRV
WorkingDirectory=$SRV/app/ccbridge
ExecStart=/usr/bin/python3 -m ccbridge.factory_core dump
UMask=0077
NoNewPrivileges=yes
ProtectHome=yes
END
put 644 "$UNITS/factory-dump.timer" <<END
[Unit]
Description=ccbridge: the daily dump of the store

[Timer]
OnCalendar=*-*-* 02:40:00
Persistent=true

[Install]
WantedBy=timers.target
END
# each person's own program: a unit of their own systemd, for members of the group alone
put 644 "$USERUNITS/factory-runner.service" <<END
[Unit]
Description=ccbridge: what runs for one person
ConditionGroup=$GROUP

[Service]
WorkingDirectory=$SRV/app/ccbridge
ExecStartPre=/usr/bin/python3 -m ccbridge factory join
ExecStart=/usr/bin/python3 -m ccbridge.person_runner
Restart=always
RestartSec=5
RestartPreventExitStatus=3
KillMode=process

[Install]
WantedBy=default.target
END
[ -L "$USERUNITS/default.target.wants/factory-runner.service" ] || {
    do_ mkdir -p "$USERUNITS/default.target.wants"
    do_ ln -s ../factory-runner.service "$USERUNITS/default.target.wants/factory-runner.service"; }
FRESH=
if [ "$(cat "$STATE/units" 2>/dev/null)" != "$(cat "$TMPFILES" "$UNITS"/factory*.* "$UNITS/ccb-helper.service" "$USERUNITS/factory-runner.service" "$HELPER" 2>/dev/null | sha256sum)" ]; then
    FRESH=1
    do_ systemd-tmpfiles --create "$TMPFILES"
    do_ systemctl daemon-reload
fi
[ -n "$DRY" ] || [ -d "$STACK/dump" ] || { do_ mkdir "$STACK/dump"; do_ chown "$CORE:$CORE" "$STACK/dump"; do_ chmod 700 "$STACK/dump"; }
if [ -n "$DRY" ]; then say "  write who has which account: $PAIRS"; else
    said=$(steps accounts $PAIRS) || die "the accounts could not be written into the store: repeat this command"
    [ -z "$said" ] || { CHANGED=$((CHANGED + 1)); say "$said"; }
fi
for u in factory.service ccb-helper.service factory-dump.timer; do
    if [ -z "$FRESH" ] && have_unit "$u"; then continue; fi
    do_ systemctl enable "$u"
    do_ systemctl restart "$u"
done
if [ -z "$DRY" ]; then
    i=0; until [ -S /run/factory/door.sock ] && [ -S /run/factory/board.sock ]; do
        i=$((i + 1)); [ $i -le 120 ] || die "the core does not come up: journalctl -u factory. Repeat this command, or --back"
        sleep 1
    done
    cat "$TMPFILES" "$UNITS"/factory*.* "$UNITS/ccb-helper.service" "$USERUNITS/factory-runner.service" "$HELPER" | sha256sum >"$STATE/units"
    mkdir -p "$STATE/people.d"
fi
for x in $PAIRS; do
    a=${x#*=}
    [ ! -f "$STATE/people.d/$a" ] || continue
    # once for each person: their systemd was there before they came into the group, and only a new one knows the group.
    # It ends what they have running; the first person's state is frozen and quiet now, a further person has nothing here yet
    do_ systemctl restart "user@$(id -u "$a").service"
    [ -n "$DRY" ] || : >"$STATE/people.d/$a"
done
if [ "$CHANGED" = 0 ]; then say "nothing to do: all of it is as it should be"
elif [ -n "$DRY" ]; then say "dry run: nothing was changed"
else say "done. $FIRST looks with: ccbridge factory status"; fi
