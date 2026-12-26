#!/bin/bash
# The whole ccbridge suite, run with cwd = a ccbridge tree (config `merge_suite`, repos.json's ccbridge `check`):
#   no arguments: core `tests` once, then the tests of each plugin checkout against THIS tree (CCBRIDGE_SRC=$PWD):
#     env CCBRIDGE_MAST_SRC / CCBRIDGE_TOKAUDIT_SRC, default: beside the main checkout, else in ~.
#     CCBRIDGE_SUITE_JOBS test files at a time (default: half of the threads, at most 16), each in a pytest process of
#     its own (tests/run_parallel.py: standard library, nothing to install). The parts share those slots and are
#     printed one after the other. 1: one plain pytest per part, part after part, one test after the other.
#   arguments = test ids (the merge queue's re-run of the failing ones): exactly those ids, in ONE pytest
#     session per part (the queue asks "do they pass together?"), against this tree.
#     Core ids are relative (`tests/...`); a plugin checkout's ids are printed absolute (`<checkout>/tests/...`) in
#     the FAILED / ERROR lines, so they re-run from this cwd too. A leading `--` is ignored: the queue's command is
#     `tests/run_suite.sh --` (its re-run drops trailing relative paths that exist in the tree: the script itself).
#   --outside [FILE or test id ...]: what the box hides from the merge suite (the user's systemd, Docker), run outside the
#     box after the merge (config `merge_outside`); no FILE: all of `tests/OUTSIDE_BOX`. Core tests only, two files at a time.
#     SIGTERM ends every process of the run (tests/run_parallel.py).
# Exit non-zero if any part fails or a needed checkout is missing (one line naming its variable).
#
# Private /tmp (Linux), only on request: the script starts itself again, once, under bwrap with an empty tmpfs of 4 GB on
#   /tmp (tests/suite_tmp.py). However the run ends, `kill -9` too, the kernel frees it: nothing stays in the shared /tmp.
#     CCBRIDGE_SUITE_TMP=private or shared (default: as before; the merge queue says it, too, ccbridge/mergeq_patch.py).
#   Inside a private /tmp already (the box, a suite in a suite): no second one. Not Linux, no bwrap, bwrap refused, or the
#   tree, a plugin checkout or TMPDIR below /tmp: the shared one, and one line on stderr says why.
# A stop (INT, TERM, HUP) to the whole process group (Ctrl-C) ends the run at any moment, nothing of it stays; whole mode with files
#   side by side: exit code 130, and a stop to the script alone does the same. One pytest after the other, or ids: a stop to the
#   script alone does not reach the pytest that runs.
# Times files (longest first): ${XDG_CACHE_HOME:-~/.cache}/ccbridge/suite-times/, one per part, kept from run to run.

# --- a stop. The first thing here: without a trap bash forgets an INT that comes while it waits for a program that ends by itself
# (`mkdir`). With one it still forgets an INT that comes while it waits for the end of a `$(...)`, and now and then one around a program
# in the foreground: so there is neither until a stop is noted (`step`). An answer is read from `< <(...)`, for whose end bash does
# not wait; no answer: `read` fails.
# The trap only notes the stop and tells the parts; the script looks at the note (`halt`) after each step.
# No `wait` in a trap: one that cuts a `wait` short can lose the end of a part, and a bare `wait` then turns for ever, on the
# CPU (bash 5.3; docs/LESSONS.md, "A stop that bash forgets").
STOPPED=""      # the first stop signal's name
PARTS=()        # the parallel parts that run, or have ended and are not printed yet
POOL=""
SIDE=""         # not empty: whole mode, files side by side
[ "${1-}" = "--" ] && shift
[ $# -eq 0 ] && [ "${CCBRIDGE_SUITE_JOBS-}" != 1 ] && SIDE=1
on_stop() {
    STOPPED=${STOPPED:-$1}
    [ ${#PARTS[@]} -gt 0 ] && kill -TERM "${PARTS[@]}" 2>/dev/null
}
for sig in INT TERM HUP; do trap "on_stop $sig" "$sig"; done

running() {     # pid: does this part still run? The job table alone keeps one whose end was lost, the kernel alone knows a number that
    local nl=$'\n'                      # can be somebody else's by now: both
    case "$nl$(jobs -pr)$nl" in
        *"$nl$1$nl"*) kill -0 "$1" 2>/dev/null ;;
        *) return 1 ;;
    esac
}

halt() {        # goes on when no stop came; else ends the run: each run_parallel.py ends every process of its own
    [ -n "$STOPPED" ] || return 0
    if [ -z "$SIDE" ] && [ "$STOPPED" != INT ]; then
        trap - "$STOPPED"
        kill -s "$STOPPED" $$
    fi
    trap '' INT TERM HUP
    local pid
    for pid in ${PARTS[@]+"${PARTS[@]}"}; do
        while running "$pid"; do        # again and again: one that has only just been forked can lose a signal
            kill -TERM "$pid" 2>/dev/null
            sleep 0.1
        done
    done
    [ -n "$POOL" ] && rm -rf "$POOL"
    exit 130
}

quit() {        # exit code: a step failed, by itself or by a stop
    halt
    exit "$1"
}

IFS= read -r TREE < <(pwd -P)
IFS= read -r HERE < <(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)
halt
STARTED=${CCBRIDGE_SUITE_TMP_STARTED-}
unset CCBRIDGE_SUITE_TMP_STARTED        # for this start only, not for a suite that a test starts
PYTEST=(python3 -m pytest -q -p no:cacheprovider)
. "$HERE/sibling.sh"
[ -n "${CCBRIDGE_MAST_SRC-}" ] || IFS= read -r CCBRIDGE_MAST_SRC < <(sibling "$TREE" ccbridge-mast)
[ -n "${CCBRIDGE_TOKAUDIT_SRC-}" ] || IFS= read -r CCBRIDGE_TOKAUDIT_SRC < <(sibling "$TREE" ccbridge-tokaudit)
export CCBRIDGE_MAST_SRC CCBRIDGE_TOKAUDIT_SRC
if [ "${1-}" = "--outside" ]; then
    shift
    FILES=(--files)
    for id in "$@"; do
        case $id in *::*) FILES=() ;; esac      # single tests: exactly those
    done
    if [ $# -eq 0 ]; then
        while read -r f _; do
            case $f in ''|'#'*) ;; *) set -- "$@" "$f" ;; esac
        done < tests/OUTSIDE_BOX
    fi
    [ $# -gt 0 ] || { echo "run_suite: tests/OUTSIDE_BOX names no file" >&2; quit 2; }
    trap - INT TERM HUP     # as in own_tmp
    halt
    exec python3 tests/run_parallel.py ${FILES[@]+"${FILES[@]}"} -j 2 --times "${TMPDIR:-/tmp}/ccbridge-suite-times-outside.json" "$@"
fi
JOBS=${CCBRIDGE_SUITE_JOBS-}
if [ -z "$JOBS" ]; then
    read -r JOBS < <(getconf _NPROCESSORS_ONLN 2>/dev/null)       # nothing when a stop ends it: no reason for a syntax error below
    JOBS=$((${JOBS:-2} / 2))
    [ "$JOBS" -gt 16 ] && JOBS=16
    [ "$JOBS" -lt 1 ] && JOBS=1
fi
case $JOBS in
    0*|*[!0-9]*) echo "run_suite: CCBRIDGE_SUITE_JOBS is a number from 1, not '$JOBS'" >&2; quit 2 ;;
esac
[ "$JOBS" -gt 1 ] || SIDE=""
halt
case ${CCBRIDGE_SUITE_TMP:=shared} in
    private|shared) ;;
    *) echo "run_suite: CCBRIDGE_SUITE_TMP is private or shared, not '$CCBRIDGE_SUITE_TMP'" >&2; quit 2 ;;
esac

own_tmp() {     # ids: this script again in a private /tmp; goes on here when it has been started so, or is to stay shared
    [ -n "$STARTED" ] || [ "$CCBRIDGE_SUITE_TMP" = shared ] && return
    trap - INT TERM HUP     # from here a stop ends this process by itself: bash would drop it in `exec`
    halt
    exec python3 -I -S "$HERE/suite_tmp.py" start "$HERE/run_suite.sh" "$@"
}

checkout() {    # name variable dir -> prints the checkout (symlinks resolved), or the one line and fails
    if [ -f "$3/ccbridge_$1/__init__.py" ] && [ -d "$3/tests" ]; then
        (cd "$3" && pwd -P)
    else
        echo "run_suite: no ccbridge-$1 checkout at $3 (set $2 to a ccbridge-$1 checkout)" >&2
        return 1
    fi
}

plugin_tests() {    # checkout, pytest args: its tests against this tree; its FAILED / ERROR ids made absolute
    local dir=$1
    shift
    echo "== run_suite: $dir against $TREE"
    (cd "$dir" && CCBRIDGE_SRC="$TREE" "${PYTEST[@]}" "$@") 2>&1 | sed -E "s#^(FAILED|ERROR) tests/#\\1 $dir/tests/#"
    return "${PIPESTATUS[0]}"
}

TIMES=${XDG_CACHE_HOME:-${HOME-}/.cache}/ccbridge/suite-times      # on the disk: a private /tmp goes with its run

head_line() {   # name, folder, CCBRIDGE_SRC or ""
    echo "== run_suite: $1 tests of $2${3:+ against $3}, $JOBS files at a time"
}

whole() {       # name, folder, CCBRIDGE_SRC or "": starts every test of that folder, in the slots all parts share
    local src=()
    [ -n "$3" ] && src=("CCBRIDGE_SRC=$3")
    env ${src[@]+"${src[@]}"} python3 "$TREE/tests/run_parallel.py" --files -j "$JOBS" --pool "$POOL" --root "$2" \
        ${3:+--absolute} --times "$TIMES/$1.json" tests &
    PARTS+=($!)
    halt                                # a stop before that line did not reach this part
}

part() {        # index, name, folder, CCBRIDGE_SRC: waits for that plugin part, prints it, returns its exit code
    wait "${PARTS[$1]}"
    local code=$?
    halt                                # it cut the `wait` short
    head_line "$2" "$3" "$4"
    step cat "$POOL/$2.out"
    halt
    return $code
}

step() {        # program ...: runs it, stays until it has ended, returns its exit code (1: a stop ended it). Not in the foreground: there bash
    local code=""                       # forgets an INT now and then, in the moment the program starts or ends. So it does with a `read`
    {                                   # from a descriptor that stays open (`exec 3<`, a loop): one `read`, with its own `< <(...)`
        read -r code < <("$@" 3>&1 >&4; echo $?)        # the program holds the pipe, too: its end is the end of both
    } 4>&1
    return "${code:-1}"
}

own_dir() {     # a new folder, by `step`. One fresh process ignores the stops, makes it and gives the answer itself (3), so an answer always tells
    # whether the folder is ours. Not a subshell's own `trap ''`: bash 5.3 does not pass an ignored INT on to `mkdir`, 3.2 can still die
    exec sh -c 'trap "" INT TERM HUP; mkdir -m 700 "$1"; echo $? >&3' sh "$1"
}

make_pool() {   # a new folder, its name in POOL. The name is chosen here, before the folder is made: `mktemp` can
    local dir try                       # make one and be stopped before it says the name, and the folder stays
    for try in 1 2 3 4 5 6 7 8 9 10; do
        dir=${TMPDIR:-/tmp}/ccb-suite-$$-$RANDOM$RANDOM
        [ -e "$dir" ] || [ -L "$dir" ] && continue
        if step own_dir "$dir"; then
            POOL=$dir                   # only now: `halt` removes what POOL names
            return 0
        fi
        halt
        [ -e "$dir" ] || [ -L "$dir" ] || return 1      # no such TMPDIR, disk full: `mkdir` has said it
    done
    echo "run_suite: no free name for a folder in ${TMPDIR:-/tmp}" >&2
    return 1
}

rc=0
if [ -n "$SIDE" ]; then
    IFS= read -r mast < <(checkout mast CCBRIDGE_MAST_SRC "$CCBRIDGE_MAST_SRC") || quit 2
    IFS= read -r tok < <(checkout tokaudit CCBRIDGE_TOKAUDIT_SRC "$CCBRIDGE_TOKAUDIT_SRC") || quit 2
    own_tmp
    step mkdir -p "$TIMES" 2>/dev/null       # cannot be made: a run without known times
    halt
    make_pool || quit 2
    halt
    head_line core "$TREE" ""
    whole core "$TREE" ""               # printed as it runs; the plugin parts, running beside it, after it
    whole ccbridge-mast "$mast" "$TREE" > "$POOL/ccbridge-mast.out" 2>&1
    whole ccbridge-tokaudit "$tok" "$TREE" > "$POOL/ccbridge-tokaudit.out" 2>&1
    wait "${PARTS[0]}" || rc=1
    halt
    part 1 ccbridge-mast "$mast" "$TREE" || rc=1
    part 2 ccbridge-tokaudit "$tok" "$TREE" || rc=1
    step rm -rf "$POOL"
    halt                                # it can have ended that `rm` as well
    exit $rc
fi
one_by_one() {  # from here one pytest after the other, in the foreground: Ctrl-C reaches it itself, and no further part starts
    trap 'exit 130' INT
    trap - TERM HUP
    halt
}

if [ $# -eq 0 ]; then
    IFS= read -r mast < <(checkout mast CCBRIDGE_MAST_SRC "$CCBRIDGE_MAST_SRC") || quit 2
    IFS= read -r tok < <(checkout tokaudit CCBRIDGE_TOKAUDIT_SRC "$CCBRIDGE_TOKAUDIT_SRC") || quit 2
    own_tmp
    one_by_one
    echo "== run_suite: core tests of $TREE"
    "${PYTEST[@]}" tests || rc=1
    plugin_tests "$mast" tests || rc=1
    plugin_tests "$tok" tests || rc=1
    exit $rc
fi

own_tmp "$@"
one_by_one
core=()
mast_ids=()
tok_ids=()
IFS= read -r mast < <(checkout mast CCBRIDGE_MAST_SRC "$CCBRIDGE_MAST_SRC" 2>/dev/null)      # empty: none there
IFS= read -r tok < <(checkout tokaudit CCBRIDGE_TOKAUDIT_SRC "$CCBRIDGE_TOKAUDIT_SRC" 2>/dev/null)      # empty: none there
for id in "$@"; do
    if [ -n "$mast" ] && [ "${id#"$mast"/}" != "$id" ]; then
        mast_ids+=("${id#"$mast"/}")
    elif [ -n "$tok" ] && [ "${id#"$tok"/}" != "$id" ]; then
        tok_ids+=("${id#"$tok"/}")
    elif [ "${id#/}" != "$id" ]; then     # absolute but in no checkout found: name both variables, fail
        echo "run_suite: $id is in no plugin checkout (CCBRIDGE_MAST_SRC=$CCBRIDGE_MAST_SRC," \
             "CCBRIDGE_TOKAUDIT_SRC=$CCBRIDGE_TOKAUDIT_SRC)" >&2
        rc=2
    else
        core+=("$id")
    fi
done
if [ ${#core[@]} -gt 0 ]; then
    "${PYTEST[@]}" "${core[@]}" || rc=1
fi
if [ ${#mast_ids[@]} -gt 0 ]; then
    plugin_tests "$mast" "${mast_ids[@]}" || rc=1
fi
if [ ${#tok_ids[@]} -gt 0 ]; then
    plugin_tests "$tok" "${tok_ids[@]}" || rc=1
fi
exit $rc
