#!/bin/bash
# Ends every pod within 20 seconds, databases in good order. Runs after k3s has stopped: at shutdown (otherwise a
# program that ignores the stop signal holds the machine for 90 seconds) and in admin.sh --undo.
# Only what hangs below the container starter of k3s is touched, never a container of Docker.
starters=$(pgrep -f '^/var/lib/rancher/k3s/data/[^/]+/bin/containerd-shim')
[ -n "$starters" ] || exit 0
parents=$(echo $starters | tr ' ' ,)
pkill -INT -P "$parents" -x postgres            # its own "stop now, cleanly"
for pid in $(pgrep -P "$parents"); do
    [ "$(cat "/proc/$pid/comm" 2>/dev/null)" = postgres ] || kill -TERM "$pid" 2>/dev/null
done
for _ in $(seq 40); do
    [ -n "$(pgrep -P "$parents")" ] || break
    sleep 0.5
done
pkill -KILL -P "$parents"
kill -KILL $starters 2>/dev/null
sleep 1
exit 0
