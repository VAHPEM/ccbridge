#!/bin/bash
# The whole ccbridge suite, run with cwd = a ccbridge tree (config `merge_suite`, repos.json's ccbridge `check`):
#   no arguments: core `tests` once, then the tests of each plugin checkout against THIS tree (CCBRIDGE_SRC=$PWD):
#     env CCBRIDGE_MAST_SRC / CCBRIDGE_TOKAUDIT_SRC, default: beside the main checkout, else in ~. Serial.
#   arguments = test ids (the merge queue's re-run of the failing ones): exactly those ids, against this tree.
#     Core ids are relative (`tests/...`); a plugin checkout's ids are printed absolute (`<checkout>/tests/...`) in
#     the FAILED / ERROR lines, so they re-run from this cwd too. A leading `--` is ignored: the queue's command is
#     `tests/run_suite.sh --` (its re-run drops trailing relative paths that exist in the tree: the script itself).
# Exit non-zero if any part fails or a needed checkout is missing (one line naming its variable).
TREE=$(pwd -P)
PYTEST=(python3 -m pytest -q -p no:cacheprovider)
. "$(dirname "${BASH_SOURCE[0]}")/sibling.sh"
export CCBRIDGE_MAST_SRC="${CCBRIDGE_MAST_SRC:-$(sibling "$TREE" ccbridge-mast)}"
export CCBRIDGE_TOKAUDIT_SRC="${CCBRIDGE_TOKAUDIT_SRC:-$(sibling "$TREE" ccbridge-tokaudit)}"
[ "${1-}" = "--" ] && shift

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

rc=0
if [ $# -eq 0 ]; then
    mast=$(checkout mast CCBRIDGE_MAST_SRC "$CCBRIDGE_MAST_SRC") || exit 2
    tok=$(checkout tokaudit CCBRIDGE_TOKAUDIT_SRC "$CCBRIDGE_TOKAUDIT_SRC") || exit 2
    echo "== run_suite: core tests of $TREE"
    "${PYTEST[@]}" tests || rc=1
    plugin_tests "$mast" tests || rc=1
    plugin_tests "$tok" tests || rc=1
    exit $rc
fi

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
