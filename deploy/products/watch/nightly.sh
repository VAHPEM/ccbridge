#!/bin/sh
# The nightly backup:
#   ./nightly.sh [FOLDER]            backup.sh into FOLDER, then only the newest 14 whole backups stay
#   ./nightly.sh --install [FOLDER]  a systemd user timer, 02:40; it runs a copy of these scripts
#   ./nightly.sh --uninstall         removes the timer and the copy; the backups stay
#   ./nightly.sh --status            the last backup, its size, the next one (exit 1: something is wrong)
set -eu
umask 077
export LC_ALL=C
here=$(cd "$(dirname "$0")" && pwd)

default=/backup/postgres/watch
keep=14
old=129600                              # s: 36 hours, as on the board's Machine page
stamp='[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]-[0-9][0-9][0-9][0-9][0-9][0-9]'
data=${XDG_DATA_HOME:-$HOME/.local/share}/watch-backup
units=${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user
unit=watch-backup
files="nightly.sh backup.sh objects.sh versions.env"

usage() { echo "usage: nightly.sh [FOLDER] | --install [FOLDER] | --uninstall | --status" >&2; exit 2; }
whole_path() { case $1 in /*) ;; *) echo "give the whole path of the folder" >&2; exit 2;; esac; }
sc() { systemctl --user "$@"; }
user_bus() { [ -n "${XDG_RUNTIME_DIR:-}" ] || export XDG_RUNTIME_DIR="/run/user/$(id -u)"; }

# A whole backup of backup.sh: DATE-TIME, without .part. Anything else is not ours to count or touch.
is_whole() { [ -d "$1" ] && [ ! -L "$1" ] && [ -f "$1/SHA256SUMS" ]; }

# How many whole backups folder $1 has (found), and the newest one (newest).
look() {
  found=0
  newest=
  for d in "$1"/$stamp; do                # the names sort by time
    if is_whole "$d"; then found=$((found + 1)); newest=$d; fi
  done
}

backup() {
  folder=$1
  whole_path "$folder"
  mkdir -p "$folder"
  chmod 700 "$folder"
  # After a boot the timer can be earlier than the cluster.
  wait=${WATCH_BACKUP_WAIT:-0}
  while [ "$wait" -gt 0 ] && ! kubectl -n watch exec statefulset/clickhouse -- true >/dev/null 2>&1; do
    sleep 10
    wait=$((wait - 10))
  done
  # backup.sh's lock, kept until the old ones are gone: two runs would both remove them.
  if command -v flock >/dev/null; then
    exec 9<"$HOME"
    flock -w "${WATCH_BACKUP_LOCK_WAIT:-600}" 9 || { echo "another backup is still running" >&2; exit 75; }
  fi
  WATCH_BACKUP_LOCKED=1 sh "$here/backup.sh" "$folder" || { rc=$?; echo "the backup failed: nothing was deleted" >&2; exit "$rc"; }

  look "$folder"
  extra=$((found - keep))
  for d in "$folder"/$stamp; do           # oldest first
    [ "$extra" -gt 0 ] || break
    if is_whole "$d"; then
      rm -rf -- "$d"
      extra=$((extra - 1))
    fi
  done
  find "$folder/" -mindepth 1 -maxdepth 1 -type d -name "$stamp.part" -mmin +1440 -exec rm -rf -- {} +
}

# Text inside a unit file: % starts a specifier.
esc() { printf '%s' "$1" | sed 's/%/%%/g'; }

install_timer() {
  folder=$1
  whole_path "$folder"
  nl='
'
  case $folder$data in *'"'*|*\\*|*"$nl"*) echo "a folder name with a quote, backslash or line break" >&2; exit 2;; esac
  kube=$(command -v kubectl) || { echo "kubectl is not on the PATH" >&2; exit 1; }
  user_bus
  sc show-environment >/dev/null || { echo "no systemd user manager to talk to" >&2; exit 1; }
  mkdir -p "$folder" "$data" "$units"
  chmod 700 "$folder" "$data"
  for f in $files; do
    cp "$here/$f" "$data/$f.new"
    chmod 700 "$data/$f.new"
    mv -f "$data/$f.new" "$data/$f"      # a run that is going on keeps the old one
  done
  # --status and the board look here. Its date says since when a backup is due: the same folder is not rewritten.
  if [ ! -f "$data/folder" ] || [ "$(cat "$data/folder")" != "$folder" ]; then
    printf '%s\n' "$folder" > "$data/folder"
  fi

  # ExecStart also expands $, Environment does not.
  run=$(esc "$data/nightly.sh" | sed 's/\$/$$/g')
  into=$(esc "$folder" | sed 's/\$/$$/g')
  {
    printf '[Unit]\nDescription=Nightly backup of Langfuse\n\n[Service]\nType=oneshot\n'
    printf 'Environment="PATH=%s:/usr/local/bin:/usr/bin:/bin"\n' "$(esc "$(dirname "$kube")")"
    if [ -n "${KUBECONFIG:-}" ]; then printf 'Environment="KUBECONFIG=%s"\n' "$(esc "$KUBECONFIG")"; fi
    printf 'Environment="WATCH_BACKUP_WAIT=600"\n'
    printf 'ExecStart=/bin/sh "%s" "%s"\n' "$run" "$into"
    printf 'Nice=19\nIOSchedulingClass=idle\nTimeoutStartSec=2h\n'
  } > "$units/$unit.service"
  printf '%s\n' '[Unit]' 'Description=Nightly backup of Langfuse, 02:40' '' '[Timer]' 'OnCalendar=*-*-* 02:40:00' \
    'Persistent=true' '' '[Install]' 'WantedBy=timers.target' > "$units/$unit.timer"
  sc daemon-reload
  sc enable "$unit.timer"
  sc restart "$unit.timer"
  if [ "$(loginctl show-user "$(id -un)" -p Linger --value 2>/dev/null)" != yes ]; then
    echo "note: the timer runs only while you are logged in; 'loginctl enable-linger' changes that" >&2
  fi
  echo "installed: a backup into $folder every night at 02:40"
}

uninstall_timer() {
  user_bus
  if [ -e "$units/$unit.timer" ]; then sc disable --now "$unit.timer"; fi
  if [ -e "$units/$unit.service" ]; then
    sc stop "$unit.service"
    sc reset-failed "$unit.service" 2>/dev/null || :
  fi
  rm -f "$units/$unit.timer" "$units/$unit.service"
  sc daemon-reload
  for f in $files folder; do rm -f "$data/$f" "$data/$f.new"; done
  if [ -d "$data" ]; then rmdir "$data"; fi
  echo "uninstalled; the backups stay"
}

status() {
  user_bus
  folder=$default
  bad=0
  if [ -f "$data/folder" ]; then folder=$(cat "$data/folder"); fi
  if [ -e "$units/$unit.timer" ] && sc is-active --quiet "$unit.timer"; then
    next=$(sc show "$unit.timer" -p NextElapseUSecRealtime --value)
    echo "next backup: ${next:-not known}"
  else
    echo "next backup: none, the timer is not running (nightly.sh --install)"
    bad=1
  fi
  if sc is-failed --quiet "$unit.service"; then
    echo "the last run FAILED: journalctl --user -u $unit.service"
    bad=1
  fi
  if [ -d "$folder" ] && [ ! -r "$folder" ]; then
    echo "last backup: not known, $folder cannot be read"
    exit 1
  fi
  look "$folder"
  if [ -z "$newest" ]; then
    echo "last backup: none in $folder"
    exit 1
  fi
  age=$(($(date +%s) - $(stat -c %Y "$newest/SHA256SUMS")))
  size=$(du -sh "$newest" | cut -f1)
  echo "last backup: $newest, $size, $((age / 3600)) hours old ($found kept)"
  if [ "$age" -gt "$old" ]; then
    echo "it is OLDER than 36 hours"
    bad=1
  fi
  exit "$bad"
}

case ${1:-} in
  --install) [ $# -le 2 ] || usage; install_timer "${2:-$default}" ;;
  --uninstall) [ $# = 1 ] || usage; uninstall_timer ;;
  --status) [ $# = 1 ] || usage; status ;;
  -*) usage ;;
  *) [ $# -le 1 ] || usage; backup "${1:-$default}" ;;
esac
