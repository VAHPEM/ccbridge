#!/bin/sh
# The factory's core gets an account of its own (docs/design/STORE.md 5.1 and 8.1). READ THIS FILE FIRST; it runs as root.
#
#   sudo sh switch.sh [--dry-run] ve=ACCOUNT [ID=ACCOUNT ...]    switch; again for a further person: everybody
#                                                                is named each time, a call that leaves one out is refused
#   sudo sh switch.sh [--dry-run] --back                         the state before, while nobody but the first person has a task
#
# BEFORE IT: the first person ran `ccbridge factory move`. That froze their state and packed what the core needs into
# <home>/.ccbridge/factory-move/. AFTER IT: each person's program finds the core, and the first person's freeze ends.
#
# RUN A COPY THAT NOBODY ELSE CAN WRITE: copy the folder deploy/ of the checkout into the administrator's home, read it there, run it
# there. Everything that root installs comes from this file or from the files beside it (ccb-helper.py, ccb-backup.py, ../postgres/), never from a home.
#
# WHAT ROOT DOES HERE, and nothing else:
#   1  refuses accounts that are missing or as good as root; nothing is changed until every check has passed
#   2  the system user `factory`, the group `people`, the folders of /srv/factory and /srv/factory-in
#   3  AS factory: fills /srv/factory/app/ from the pack and tries each program there. One fails: stop, nothing was given away
#   4  the server's folders change hands (the server stands still meanwhile), the compose file becomes root's. Of the backup only Barman's
#      own folder: what lies beside it in /backup/postgres stays the first person's, and the core cannot see it
#   5  units, tmpfiles.d, the helper; starts them. With a backup also two timers of root: the daily base backup and the monthly restore drill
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
BACKUP=/backup/postgres             # the server's backups; Barman's own folder in it is barman/ (ccbridge/store_backup.py, folder_of)
STATE=/var/lib/ccbridge-switch      # root's own notes, for --back
UNITS=/etc/systemd/system
USERUNITS=/etc/systemd/user
TMPFILES=/etc/tmpfiles.d/factory.conf
HELPER=/usr/local/lib/ccb-helper/ccb-helper.py
BACKUPER=/usr/local/lib/ccb-helper/ccb-backup.py       # root's daily base backup and monthly drill, with fixed words
COPIES=/var/lib/ccb-backup          # how its runs ended, for everybody to read
BIN=/usr/local/bin/ccbridge
HELPERBIN=/usr/local/bin/ccb-helper  # a link to it: called with words it is the client
CORE=factory
GROUP=people
FORBIDDEN="root sudo wheel admin docker libvirt libvirt-qemu kvm lxd incus incus-admin disk shadow"   # who is in one of them is as good as root

DRY= BACK= PAIRS= LOOK= CHANGED=0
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
# The server's containers by their label: until the switch a person can write the compose file and its .env, and root's
# "docker compose" would read them.
containers() { docker ps -q "$@" --filter "label=com.docker.compose.project=$(project)"; }
# The server's files in $STACK, from beside this script. $STACK is root's by now.
server_files() {
    for f in compose.yaml postgresql.conf pg_hba.conf; do do_ rm -rf "$STACK/$f"; put 644 "$STACK/$f" <"$HERE/../postgres/$f"; done
    do_ rm -rf "$STACK/barman"
    do_ cp -R "$HERE/../postgres/barman" "$STACK/barman"
}
# What docker compose is told: user id $1, group id $2, the password's file $3, the backup image's tag $4. Never a person's own file.
server_env() {
    do_ rm -rf "$STACK/.env"
    put 644 "$STACK/.env" <<END
STORE_UID=$1
STORE_GID=$2
COMPOSE_PROJECT_NAME=$(project)
STORE_BACKUP=$BACKUP/barman
STORE_BARMAN_PASS=$3
STORE_BARMAN_TAG=$4
END
}
# The one word that is taken from the person's file: a tag and nothing else, or "none".
old_tag() {
    t=$(sed -n 's/^STORE_BARMAN_TAG=\([A-Za-z0-9_][A-Za-z0-9._-]\{0,99\}\)$/\1/p' "$STATE/env" 2>/dev/null | tail -n 1) || t=
    printf %s "${t:-none}"
}
# The backup's password file of $1: a plain file of theirs, below their home, looked up with their rights.
backup_pass() {
    top=$(realpath -e "$(home_of "$1")") || return 1
    p=$(person "$1" realpath -e "$top/.ccbridge/store/barman.pass" 2>/dev/null) || return 1
    case $p in *[!A-Za-z0-9/._-]*) return 1 ;; "$top"/*) ;; *) return 1 ;; esac
    [ -f "$p" ] && [ ! -L "$p" ] && [ "$(stat -c %U "$p")" = "$1" ] || return 1
    printf %s "$p"
}
# Barman's own folder changes hands, nothing beside it. The folder above it is root's meanwhile, open to $FIRST's own group: they go on
# working in the others there, but cannot put another folder in Barman's place (the server's whole log would go into it). The core
# is let in by its unit alone, which shows it Barman's folder and none of the others.
# A folder that was not $FIRST's before the switch stays as it was then. Every run puts that back when something changed it meanwhile.
backup_shut() {         # sets its own words: owner, group and mode that $BACKUP must have
    if [ -f "$STATE/backup" ]; then set -- $(cat "$STATE/backup"); else set -- $(stat -c '%u %g %a' "$BACKUP"); fi      # none yet: a dry run
    [ "$1" != "$(id -u "$FIRST")" ] || set -- 0 "$(getent passwd "$FIRST" | cut -d: -f4)" 1770
    [ "$(stat -c '%u %g %a' "$BACKUP")" != "$1 $2 $3" ] || return 0
    [ "$1" != 0 ] || set -- root "$2" "$3"
    do_ chown -h "$1:$2" "$BACKUP"
    do_ chmod ug-s "$BACKUP"            # a mode of digits leaves these bits on a folder: it would never be the one that is asked for
    do_ chmod "$3" "$BACKUP"
}
# Barman's own folder goes to $1 (user:group) with mode $2; the folder above is root's by now. It is root's first, so that its owner can no
# longer put a link in its place: chmod follows one. It is looked at then, and goes to the new owner last. Some chown -R do the folder before
# what is in it (Ubuntu 26.04's), so its owner does not tell whether a hand-over was finished.
backup_own() {
    do_ chown -h root:root "$BACKUP/barman"
    backup_there || die "$BACKUP/barman was replaced just now and is no plain folder. Look at it, then repeat this command"
    do_ chmod "$2" "$BACKUP/barman"
    do_ chown -hR "$1" "$BACKUP/barman"
}
backup_give() {
    backup_there || return 0
    if [ ! -f "$STATE/backup" ]; then
        CHANGED=$((CHANGED + 1)); say "  note whose $BACKUP was"
        [ -n "$DRY" ] || { echo "$(stat -c '%u %g %a' "$BACKUP") $(stat -c %a "$BACKUP/barman")" >"$STATE/backup.new"; mv "$STATE/backup.new" "$STATE/backup"; }
    fi
    backup_shut
    backup_own "$CORE:$CORE" 0700
}
# In --back: Barman's folder is $1's (user:group) again, with mode $2. The note is written when all that is in it is theirs too.
backup_return() {
    backup_shut
    backup_own "$1" "$2"
    handed=1; [ -n "$DRY" ] || : >"$STATE/handed"
}
# After the switch: the folder above is shut again, whatever lies in it, when something opened it (an older deploy/products/admin.sh did).
backup_still_shut() {
    [ -f "$STATE/backup" ] && [ -d "$BACKUP" ] && [ ! -L "$BACKUP" ] || return 0
    backup_shut
    backup_there || return 0                                # said below
    case $(stat -c %U "$BACKUP/barman") in "$CORE"|root) ;; *)       # root's: a hand-over that broke off
        LOOK=1; say "  LOOK AT $BACKUP/barman: it is not $CORE's. While the folder above was open, another one may have been put in its place" ;; esac
}
# The group of $1 is theirs alone: nobody else has it, as their first group or as a further one.
own_group() {
    g=$(getent passwd "$1" | cut -d: -f4)
    [ "$(getent passwd | cut -d: -f4 | grep -cx "$g")" -le 1 ] || return 1
    case $(getent group "$g" | cut -d: -f4) in ""|"$1") ;; *) return 1 ;; esac
}
# Barman's image and container. It never stops the rest: 1 when it did not start.
backup_start() { do_ compose --profile backup build barman && do_ compose --profile backup up -d --force-recreate barman; }
# Barman starts only on the folder that has its catalogue: on another one it would begin an empty one, and nobody would notice.
backup_there() { [ ! -L "$BACKUP" ] && [ ! -L "$BACKUP/barman" ] && [ -d "$BACKUP/barman" ]; }
server_is_there() {
    for f in compose.yaml postgresql.conf pg_hba.conf barman; do
        [ -e "$HERE/../postgres/$f" ] || die "$HERE/../postgres/$f is missing: copy the whole folder deploy/"
    done
}
# Who has a place here; and how the administrator takes one of them out.
places() { { ls "$STATE/people.d" || :; sed -n "s,^d /run/factory-people/\([^ ]*\) .*,\1,p" "$TMPFILES" || :; } 2>/dev/null | sort -u; }
way_out() {
    if [ "$1" = "$(cut -d" " -f1 "$STATE/owner" 2>/dev/null)" ]; then printf %s "$1 is the first person, who is named first and stays"; return 0; fi
    u=$(id -u "$1" 2>/dev/null) || u=
    printf '%s' "To take $1 out for good (STORE.md 8.1): ${u:+systemctl stop user@$u.service; gpasswd -d $1 $GROUP; }rm -rf $STATE/people.d/$1 $IN/$1 /run/factory-people/$1;" \
        " sed -i '\,^d /run/factory-people/$1 ,d' $TMPFILES; then this command again without $1"
}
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
    out=; [ "$1" = "$FIRST" ] || ! places | grep -qxF "$1" || out=". $(way_out "$1")"
    line=$(getent passwd "$1") || die "there is no account $1: this script makes none for a person$out"
    [ "$1" != "$CORE" ] || die "$CORE is the core's account, not a person's"
    [ "$(printf %s "$line" | cut -d: -f3)" -ge 1000 ] || die "$1 is a system account"
    for g in $(id -nG "$1"); do
        case " $FORBIDDEN " in *" $g "*) die "$1 is in the group $g, which is as good as root: take it out first (gpasswd -d $1 $g)$out" ;; esac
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
    FIRST=$first
    getent passwd "$first" >/dev/null || die "the account $first is gone"
    server_is_there
    # Before the core was started for the first time nobody but $first can have a task, and there may be no server to ask.
    if [ -z "$DRY" ] && [ -f "$STATE/served" ] && [ ! -f "$STATE/going-back" ]; then
        steps others || die "refused, nothing was changed: somebody else has a task, or the server could not be asked. If it does not run (docker ps -a):" \
            "docker compose -p $(project) -f $STACK/compose.yaml up -d postgres, then --back again"
    fi
    say "back to the account $first:"
    [ -n "$DRY" ] || : >"$STATE/going-back"             # from here on it is repeated until it is through
    for u in factory.service ccb-helper.service factory-dump.timer factory-backup.timer factory-drill.timer; do
        [ ! -f "$UNITS/$u" ] || do_ systemctl disable --now "$u"
    done
    for u in factory-backup.service factory-drill.service; do       # one that is at work: a drill clears up behind itself
        [ ! -f "$UNITS/$u" ] || do_ systemctl stop "$u"
    done
    for u in $(cd "$STATE" && ls people.d 2>/dev/null); do
        do_ systemctl --user -M "$u@" stop factory-runner.service || say "  (the program of $u was not running)"
    done
    # Each time, also when the folder was $first's again before it broke off: from here on nobody else writes in it.
    do_ chown -h root:root "$STACK"
    do_ chmod 755 "$STACK"
    handed=; [ ! -f "$STATE/handed" ] || handed=1
    if [ ! -f "$STATE/returned" ]; then
    ids=$([ -n "$DRY" ] || containers)
    [ -z "$ids" ] || do_ docker stop -t 60 $ids
    for d in data run dump; do [ ! -L "$STACK/$d" ] || die "$STACK/$d is a link: nothing goes through it"; done
    do_ chown -hR "$uid:$gid" "$STACK/data" "$STACK/run"
    [ ! -d "$STACK/dump" ] || [ -n "$(ls -A "$STACK/dump")" ] || do_ rmdir "$STACK/dump"
    [ ! -d "$STACK/dump" ] || do_ chown -hR "$uid:$gid" "$STACK/dump"
    if [ -z "$handed" ] && [ -f "$STATE/backup" ] && backup_there; then
        read -r _ _ _ bown <"$STATE/backup"
        backup_return "$uid:$gid" "$bown"
    fi
    # started by files that root writes here; only then the ones from before come back, which $first may write
    server_files
    pass=$(backup_pass "$first") || pass=
    server_env "$uid" "$gid" "${pass:-$(home_of "$first")/.ccbridge/store/barman.pass}" "$(old_tag)"
    do_ compose up -d --force-recreate postgres || die "the server does not start. Repeat --back when Docker's message above is dealt with"
    if [ -f "$STATE/barman" ]; then
        why=
        if ! backup_there; then why="$BACKUP/barman is not there as a plain folder"
        elif [ -z "$pass" ]; then why="$first's own .ccbridge/store/barman.pass is not there as a plain file"
        else backup_start || why="Docker's message is above"; fi
        [ -z "$why" ] || say "  THE BACKUP WAS NOT STARTED: $why. $first starts it, after \`ccbridge factory move --back\`, with: ccbridge store backup"
    fi
    [ -n "$DRY" ] || : >"$STATE/returned"
    fi
    # The folder above Barman's as it was, once root has nothing to do in it any more
    if [ -f "$STATE/backup" ]; then
        read -r bu bg bmode bown <"$STATE/backup"
        if backup_there; then
            if [ -z "$handed" ]; then                       # the disk was away when the server went back
                backup_return "$uid:$gid" "$bown"
                [ ! -f "$STATE/barman" ] || say "  THE BACKUP WAS NOT STARTED: its folder came back only now." \
                    "$first starts it, after \`ccbridge factory move --back\`, with: ccbridge store backup"
            fi
            do_ chown -h "$bu:$bg" "$BACKUP"
            do_ chmod "$bmode" "$BACKUP"
        else
            say "  $BACKUP/barman WAS NOT GIVEN BACK, it is not there (is the disk mounted?). When it is, as root: chown -h root:root $BACKUP/barman &&" \
                "[ -d $BACKUP/barman ] && [ ! -L $BACKUP/barman ] && chmod $bown $BACKUP/barman && chown -hR $uid:$gid $BACKUP/barman &&" \
                "chown -h $bu:$bg $BACKUP && chmod $bmode $BACKUP"
        fi
    fi
    # The owner comes before the mode: else a program with the setuid bit would be root's for a moment. chown takes that bit away.
    do_ chown -h "$uid:$gid" "$STATE/env"
    do_ rm -f "$STACK/.env"
    do_ cp -P --preserve=mode,ownership,timestamps "$STATE/env" "$STACK/.env"
    for f in $(cd "$STATE/files" 2>/dev/null && ls); do
        [ "$f" != ccbridge ] || continue
        do_ chown -hR "$uid:$gid" "$STATE/files/$f"
        do_ rm -rf "$STACK/$f"
        do_ cp -R --preserve=mode,ownership,timestamps "$STATE/files/$f" "$STACK/$f"
    done
    for f in compose.yaml postgresql.conf pg_hba.conf barman; do        # what this script brought and was not there
        [ ! -d "$STATE/files" ] || [ -e "$STATE/files/$f" ] || [ ! -e "$STACK/$f" ] || do_ rm -rf "$STACK/$f"
    done
    do_ chown -h "$uid:$gid" "$STACK"
    do_ chmod "$mode" "$STACK"
    for f in "$UNITS/factory.service" "$UNITS/ccb-helper.service" "$UNITS/factory-dump.service" "$UNITS/factory-dump.timer" \
             "$UNITS/factory-backup.service" "$UNITS/factory-backup.timer" "$UNITS/factory-drill.service" "$UNITS/factory-drill.timer" "$BACKUPER" \
             "$USERUNITS/factory-runner.service" "$USERUNITS/default.target.wants/factory-runner.service" "$TMPFILES" "$BIN" "$HELPERBIN" "$HELPER"; do
        [ ! -e "$f" ] && [ ! -L "$f" ] || do_ rm -f "$f"
    done
    for d in "$(dirname "$HELPER")" "$USERUNITS/default.target.wants"; do       # when nothing else is in it
        [ ! -d "$d" ] || [ -n "$(ls -A "$d")" ] || do_ rmdir "$d"
    done
    [ ! -e "$STATE/files/ccbridge" ] && [ ! -L "$STATE/files/ccbridge" ] || do_ cp -dp "$STATE/files/ccbridge" "$BIN"
    do_ systemctl daemon-reload
    do_ rm -rf /run/factory /run/factory-people /run/ccb-helper
    [ ! -e "$COPIES" ] || do_ rm -rf "$COPIES"
    # What the core made since (merges that may not be pushed yet) is kept, for root alone. It moves last: a repeat still finds what is not closed yet.
    if [ -d "$SRV" ]; then
        keep=$SRV-was-$(date +%Y%m%d-%H%M%S)
        do_ chown -hR root:root "$SRV"
        do_ chmod 0700 "$SRV"
        [ -n "$DRY" ] || printf '%s\n' "$keep" >"$STATE/kept"
        do_ mv -T "$SRV" "$keep"
    else
        keep=$(cat "$STATE/kept" 2>/dev/null) || keep="$SRV-was-*"
    fi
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
# who has a place here already is named again: the folders of /run are made at boot from the accounts of this call
for a in $(places); do
    case " $PAIRS " in *"=$a "*) ;; *) die "$a has a place here and is not named: name everybody each time ($PAIRS ID=$a). $(way_out "$a")" ;; esac
done
[ -f "$HERE/ccb-helper.py" ] || die "$HERE/ccb-helper.py is missing: copy the whole folder deploy/"
[ -f "$HERE/ccb-backup.py" ] || die "$HERE/ccb-backup.py is missing: copy the whole folder deploy/"
server_is_there
[ -d "$STACK/data" ] && [ ! -L "$STACK" ] || die "$STACK holds no server"
if [ -f "$STATE/owner" ]; then
    read -r was _ _ <"$STATE/owner"
    [ "$was" = "$FIRST" ] || die "the server was $was's: the first person stays the same"
else
    [ "$(stat -c %U "$STACK/data")" = "$FIRST" ] || die "$STACK/data does not belong to $FIRST"
    [ -f "$STACK/.env" ] && [ ! -L "$STACK/.env" ] || die "$STACK/.env is no file of its own: root copies nothing through a link"
    to=$(sed -n 's/^STORE_BACKUP=//p' "$STACK/.env" | tail -n 1)
    case $to in ""|"$BACKUP/barman"|"$(realpath -m "$BACKUP/barman")") ;; *) die "the backup goes to another folder than $BACKUP/barman ($STACK/.env, STORE_BACKUP):" \
        "here it would begin anew, without the old base backups. $FIRST goes back first (ccbridge factory move --back), moves that folder there," \
        "runs ccbridge store backup --to $BACKUP/barman, and then ccbridge factory move again" ;; esac
fi
if backup_there && [ "$(stat -c %U "$BACKUP")" = "$FIRST" ]; then
    own_group "$FIRST" || die "the first group of $FIRST is not theirs alone, and $BACKUP would be opened to it: give them a group of their own (usermod -g)"
fi
PACK=$(home_of "$FIRST")/.ccbridge/factory-move
READY= WITH_BACKUP=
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
        [ ! -f "$BIN" ] || do_ cp -dp "$BIN" "$STATE/files/ccbridge"         # a link stays a link
        CHANGED=$((CHANGED + 1)); say "  note whose it was"
        [ -n "$DRY" ] || { printf '%s %s\n' "$FIRST" "$(stat -c '%u %g' "$STACK/data") $(stat -c %a "$STACK")" >"$STATE/owner.new"; mv "$STATE/owner.new" "$STATE/owner"; }
    fi
    if [ -n "$(containers -a --filter label=com.docker.compose.service=barman)" ]; then
        WITH_BACKUP=1; [ -n "$DRY" ] || : >"$STATE/barman"
    fi
    ids=$([ -n "$DRY" ] || containers)
    [ -z "$ids" ] || do_ docker stop -t 60 $ids
    do_ chown -h root:root "$STACK"
    do_ chmod 755 "$STACK"
    for d in data run dump; do
        [ ! -L "$STACK/$d" ] || die "$STACK/$d is a link: nothing goes through it"
        [ ! -d "$STACK/$d" ] || do_ chown -hR "$CORE:$CORE" "$STACK/$d"
    done
    backup_give
    server_files
    [ -n "$DRY" ] || { u=$(id -u "$CORE") g=$(id -g "$CORE"); }
    server_env "${u:-0}" "${g:-0}" "$SRV/store/barman.pass" "$(old_tag)-core"
    [ -n "$DRY" ] || steps accept "$SRV/incoming" || die "the core could not take over the settings. Repeat this command, or --back"
    do_ compose up -d --force-recreate postgres || die "the server does not start. Repeat this command, or --back"
    [ -n "$DRY" ] || : >"$STATE/given"
fi
# Barman is not needed for anything else: what keeps it from starting is said, and tried again by the next call.
if [ -f "$STATE/barman" ] && [ -z "$(containers --filter label=com.docker.compose.service=barman)" ]; then WITH_BACKUP=1; fi
[ -z "$READY" ] || backup_still_shut
if ! backup_there && { [ -n "$WITH_BACKUP" ] || [ -f "$STATE/barman" ] || [ -f "$STATE/backup" ]; }; then
    LOOK=1; say "  LOOK AT $BACKUP/barman: it is not there as a plain folder. Is the disk not mounted, or was the folder replaced? When it is there, repeat this same command"
    [ -z "$WITH_BACKUP" ] || say "  THE BACKUP WAS NOT STARTED: that command hands the folder over and starts it"
elif [ -n "$WITH_BACKUP" ]; then
    [ -z "$READY" ] || backup_give
    backup_start || say "  THE BACKUP WAS NOT STARTED, Docker's message is above. This starts it:" \
        "docker compose -p $(project) -f $STACK/compose.yaml --profile backup up -d --build barman"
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
VIEW=                               # of all that lies in $BACKUP the core sees its own folder, at its own place
if backup_there || grep -qs "^BindPaths=" "$UNITS/factory.service"; then VIEW="
TemporaryFileSystem=$BACKUP:ro
BindPaths=-$BACKUP/barman"; fi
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
TemporaryFileSystem=/tmp:mode=1777 /var/tmp:mode=1777$VIEW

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
# The daily base backup and the monthly restore drill need Docker, so they are root's (STORE.md 8.1): a file of root's with fixed words, which takes no
# path from any other file. Only where there is a backup. Persistent: a run that was missed while the machine was off comes at the next start.
TIMERS=
root_timer() {          # name, when, what it is
    put 644 "$UNITS/factory-$1.service" <<END
[Unit]
Description=ccbridge: $3
After=docker.service factory.service

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 -I $BACKUPER $1
Environment=DOCKER_CONFIG=$COPIES
StateDirectory=ccb-backup
StateDirectoryMode=0755
TimeoutStartSec=5h
TimeoutStopSec=3min
KillMode=mixed
Nice=19
IOSchedulingClass=idle
UMask=0077
MemoryMax=1G
NoNewPrivileges=yes
CapabilityBoundingSet=CAP_CHOWN CAP_DAC_OVERRIDE CAP_DAC_READ_SEARCH CAP_FOWNER
ProtectSystem=strict
ReadWritePaths=-$BACKUP
ProtectHome=yes
PrivateTmp=yes
END
    put 644 "$UNITS/factory-$1.timer" <<END
[Unit]
Description=ccbridge: $3

[Timer]
OnCalendar=$2
Persistent=true

[Install]
WantedBy=timers.target
END
    TIMERS="$TIMERS factory-$1.timer"
}
if [ -f "$STATE/barman" ] || [ -n "$WITH_BACKUP" ]; then
    put 755 "$BACKUPER" <"$HERE/ccb-backup.py"
    root_timer backup "*-*-* 02:30:00" "the daily base backup of the store"
    root_timer drill "*-*-01 04:00:00" "the monthly restore drill of the store"
fi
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
    said=$(steps accounts $PAIRS) || die "the accounts could not be written into the store (does the server run? docker ps -a). Repeat this command, or --back"
    [ -z "$said" ] || { CHANGED=$((CHANGED + 1)); say "$said"; }
fi
[ -n "$DRY" ] || [ -f "$STATE/served" ] || : >"$STATE/served"        # from here on others can have tasks: --back asks first
for u in factory.service ccb-helper.service factory-dump.timer$TIMERS; do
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
if [ "$CHANGED$LOOK" = 01 ]; then say "nothing was changed, but something is not as it should be: see LOOK AT above"
elif [ "$CHANGED" = 0 ]; then say "nothing to do: all of it is as it should be"
elif [ -n "$DRY" ]; then say "dry run: nothing was changed"
else say "done. $FIRST looks with: ccbridge factory status"; fi
