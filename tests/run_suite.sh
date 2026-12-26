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
# Times files (longest first): ${XDG_CACHE_HOME:-~/.cache}/ccbridge/suite-times/, one per part, kept from run to run.
TREE=$(pwd -P)
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)
STARTED=${CCBRIDGE_SUITE_TMP_STARTED-}
unset CCBRIDGE_SUITE_TMP_STARTED        # for this start only, not for a suite that a test starts
PYTEST=(python3 -m pytest -q -p no:cacheprovider)
. "$HERE/sibling.sh"
export CCBRIDGE_MAST_SRC="${CCBRIDGE_MAST_SRC:-$(sibling "$TREE" ccbridge-mast)}"
export CCBRIDGE_TOKAUDIT_SRC="${CCBRIDGE_TOKAUDIT_SRC:-$(sibling "$TREE" ccbridge-tokaudit)}"
[ "${1-}" = "--" ] && shift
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
    [ $# -gt 0 ] || { echo "run_suite: tests/OUTSIDE_BOX names no file" >&2; exit 2; }
    exec python3 tests/run_parallel.py ${FILES[@]+"${FILES[@]}"} -j 2 --times "${TMPDIR:-/tmp}/ccbridge-suite-times-outside.json" "$@"
fi
JOBS=${CCBRIDGE_SUITE_JOBS-}
if [ -z "$JOBS" ]; then
    JOBS=$(($(getconf _NPROCESSORS_ONLN 2>/dev/null || echo 2) / 2))
    [ "$JOBS" -gt 16 ] && JOBS=16
    [ "$JOBS" -lt 1 ] && JOBS=1
fi
case $JOBS in
    0*|*[!0-9]*) echo "run_suite: CCBRIDGE_SUITE_JOBS is a number from 1, not '$JOBS'" >&2; exit 2 ;;
esac
case ${CCBRIDGE_SUITE_TMP:=shared} in
    private|shared) ;;
    *) echo "run_suite: CCBRIDGE_SUITE_TMP is private or shared, not '$CCBRIDGE_SUITE_TMP'" >&2; exit 2 ;;
esac

own_tmp() {     # ids: this script again in a private /tmp; goes on here when it has been started so, or is to stay shared
    [ -n "$STARTED" ] || [ "$CCBRIDGE_SUITE_TMP" = shared ] && return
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
# the parallel parts run in the background: bash runs a trap at once only while it waits
PARTS=()
POOL=""
stop() {        # Ctrl-C / a kill: each run_parallel.py ends every process of its run, then this script ends
    trap '' INT TERM HUP
    [ ${#PARTS[@]} -gt 0 ] && kill -TERM "${PARTS[@]}" 2>/dev/null
    wait
    rm -rf "$POOL"
    exit 130
}

head_line() {   # name, folder, CCBRIDGE_SRC or ""
    echo "== run_suite: $1 tests of $2${3:+ against $3}, $JOBS files at a time"
}

whole() {       # name, folder, CCBRIDGE_SRC or "": starts every test of that folder, in the slots all parts share
    local src=()
    [ -n "$3" ] && src=("CCBRIDGE_SRC=$3")
    env ${src[@]+"${src[@]}"} python3 "$TREE/tests/run_parallel.py" --files -j "$JOBS" --pool "$POOL" --root "$2" \
        ${3:+--absolute} --times "$TIMES/$1.json" tests &
    PARTS+=($!)
}

part() {        # index, name, folder, CCBRIDGE_SRC: waits for that plugin part, prints it, returns its exit code
    wait "${PARTS[$1]}"
    local code=$?
    head_line "$2" "$3" "$4"
    cat "$POOL/$2.out"
    return $code
}

rc=0
if [ $# -eq 0 ] && [ "$JOBS" -gt 1 ]; then
    mast=$(checkout mast CCBRIDGE_MAST_SRC "$CCBRIDGE_MAST_SRC") || exit 2
    tok=$(checkout tokaudit CCBRIDGE_TOKAUDIT_SRC "$CCBRIDGE_TOKAUDIT_SRC") || exit 2
    own_tmp
    mkdir -p "$TIMES" 2>/dev/null       # cannot be made: a run without known times
    trap stop INT TERM HUP
    POOL=$(mktemp -d "${TMPDIR:-/tmp}/ccb-suite-XXXXXX") || exit 2
    head_line core "$TREE" ""
    whole core "$TREE" ""               # printed as it runs; the plugin parts, running beside it, after it
    whole ccbridge-mast "$mast" "$TREE" > "$POOL/ccbridge-mast.out" 2>&1
    whole ccbridge-tokaudit "$tok" "$TREE" > "$POOL/ccbridge-tokaudit.out" 2>&1
    wait "${PARTS[0]}" || rc=1
    part 1 ccbridge-mast "$mast" "$TREE" || rc=1
    part 2 ccbridge-tokaudit "$tok" "$TREE" || rc=1
    rm -rf "$POOL"
    exit $rc
fi
if [ $# -eq 0 ]; then
    mast=$(checkout mast CCBRIDGE_MAST_SRC "$CCBRIDGE_MAST_SRC") || exit 2
    tok=$(checkout tokaudit CCBRIDGE_TOKAUDIT_SRC "$CCBRIDGE_TOKAUDIT_SRC") || exit 2
    own_tmp
    trap 'exit 130' INT     # Ctrl-C reaches the running pytest itself; no further part starts
    echo "== run_suite: core tests of $TREE"
    "${PYTEST[@]}" tests || rc=1
    plugin_tests "$mast" tests || rc=1
    plugin_tests "$tok" tests || rc=1
    exit $rc
fi

own_tmp "$@"
trap 'exit 130' INT     # as above
core=()
mast_ids=()
tok_ids=()
mast=$(checkout mast CCBRIDGE_MAST_SRC "$CCBRIDGE_MAST_SRC" 2>/dev/null) || mast=""
tok=$(checkout tokaudit CCBRIDGE_TOKAUDIT_SRC "$CCBRIDGE_TOKAUDIT_SRC" 2>/dev/null) || tok=""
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
