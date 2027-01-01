# -*- coding: utf-8 -*-
"""Which file of ccbridge's home is what: section 1 of docs/design/STORE.md as a table for `ccbridge store import`.

`fate(path)` -> (fate, kind) of a path below the home, None for a name no row has: that stops the import. The fate: "table" (`kind`: the
loader of `store_load`), "file" (it stays where it is), "dropped" (a transaction or a row replaces it), "own" (what the import makes itself: never
listed). The first row that fits counts, so an exact name stands above "any other name"; `kind` "other": such a catch-all, counted and printed.
`tests/test_store_fates.py` compares this table with the design's, both ways."""
import re

_ID = "[^/]+"
_ROWS = r"""
own      -            store/freeze(\.lock|\.alive|\.tmp\d+)?
own      -            (before-store|replaced)-[^/]+/.+

table    task         tasks/ID/task\.json
table    text         tasks/ID/(spec|checklist)\.md
table    book         tasks/ID/(decisions|progress)\.md
table    decisions    tasks/ID/decisions\.json
table    review_need  tasks/ID/review_need\.json
dropped  -            tasks/ID/(task|decisions)\.lock
file     findings     tasks/ID/reviews/ID/findings\.json
file     -            tasks/ID/(review\.lock|tree\.lock|step\.want|step\.lock|merge-checks\.log|local-attempt\.patch|worker-handoff\.json|handoff-[^/]+\.sh)
file     -            tasks/ID/(reviews/ID|join)/.+
file     other        tasks/ID/.+

table    job          jobs/ID/meta\.json
table    result       jobs/ID/result\.json
table    stop         jobs/ID/stop\.requested
table    child        jobs/ID/child\.pid
dropped  -            jobs/ID/(meta\.lock|window\.log)
file     -            jobs/ID/(start\.failed|runner\.(lock|pid|log)|stream\.jsonl|stderr\.log|watch\.out|out/[^/]+\.txt|setup\.log)
file     -            jobs/ID/(brief\.md|checklist\.md|append_prompt\.txt|worker_settings\.json|view\.command|REPORT\.md|lab\.log|downloads/.+)
file     other        jobs/ID/.+

file     -            logs/inbox/ID/(now|(idea|handoff)-[^/]+)\.json
table    log          logs/ID/\d{4}-\d\d-\d\d\.jsonl
table    log_repo     logs/ID/repo\.json
dropped  -            logs/\.(rate\.json|day\.json|lock)
file     -            spool/[^/]+\.json
table    messages     orch/messages(-[^/]+)?\.jsonl
table    reads        orch/reads\.json
table    kv           orch/(status|headsup)\.json
dropped  -            orch/((messages|status)\.lock|moving\.json)
file     -            orch/(adopt|reads(-[^/]+)?|headsup|handoff)\.lock
table    cursor       overview/(notified|watch)\.json
table    kv           overview/relayed\.json
dropped  -            overview/relayed\.lock
file     -            overview/watch\.lock|overview-relay\.used|overview/home/.+
file     -            watch/[^/]+\.held\.json|watch/wakes(\.old)?\.jsonl
table    cursor       watch/[^/]+\.json
file     -            watch/[^/]+\.lock
file     -            accounts\.(json|lock)|accounts/.+
table    cards        rulecards\.json
dropped  -            rulecards\.lock|repos\.json\.lock|names\.lock
table    repos        repos\.json
file     -            machine-id
table    names        names\.json
table    cursor       plan-notices\.json

table    ids          eureka/ids\.json
table    goal         eureka/goals/ID/goal\.json
table    text         eureka/goals/ID/(brief|clarifications)\.md
table    req          eureka/reqs/ID/req\.json
table    text         eureka/reqs/ID/(rule\.json|analysis\.json|result\.json|result\.md|handoffs/[^/]+\.md)
table    observations eureka/reqs/ID/observations\.jsonl
file     -            eureka/reqs/ID/evidence/judgment\.md
file     other        eureka/reqs/ID/evidence/.+
table    bg           eureka/reqs/ID/bg\.json
table    idea         eureka/ideas/ID/idea\.json
dropped  -            eureka/(ids|reqs)\.lock|eureka/(goals/ID/goal|reqs/ID/(req|bg)|ideas/ID/idea)\.lock
table    kv           eureka/(sched|sched_ended|sched_closed)\.json|eureka/pane_wait/[^/]+\.json|eureka_billing\.json
file     -            eureka/sched\.lock|eureka_guard\.lock|\.reqbg-gate
dropped  -            eureka_billing\.json\.lock

table    queue        mergeq/ID/state\.json
table    queue_log    mergeq/ID/events\.log
table    suite        mergeq/ID/suite\.json
dropped  -            mergeq/ID/state\.json\.lock
file     -            mergeq/ID/((outside-)?people\.json|(runner|outside)\.(lock|pid|log)|runs/.+|(outside/)?(wt/.+|suite-scope\.json))

table    brake        (pause|stopall)\.json
table    kv           pause-models\.json|stopall-notrec\.json|stray_ack\.json|ab/[^/]+\.json
dropped  -            stray_ack\.lock|ab/[^/]+\.lock|orders/[^/]+\.json
file     -            (pause|stopall)-(private|wait)(-[^/]+)?\.json(\.corrupt)?
file     -            api_(share|rest)\.(json|lock)|ccbridge-anthropic-api\.cred
file     -            api-\d+-\d+-[^/]+/(s|token)
file     -            config\.(json|lock)|resources\.lock|pause(-on|-item|-start|-step|-models)?\.lock|pause-(step|models)\.(log|pid)|queue-round\.(lock|log|pid)
file     -            stopall\.lock|restartall\.lock|stopall\.drive\.lock|stopall-driver\.(log|pid)|stopall-bg/.+|launchlog\.jsonl
file     -            boot\.(json|lock)|clean_stop\.json|recover\.(lock|log)|graph-server\.(start\.json|kick\.json|pid|lock|log)
file     -            run/[^/]+\.(json|lock|sock)|autostart\.log|mergecheck-[^/]+\.lock
file     -            app/(window\.json|app\.log|web/.+|web-cache/.+)
file     -            \.?factory-move(\.new)?/.+
file     -            store/(server\.json|backup\.(json|lock)|[^/]+\.pass)
file     -            public/(tasks|task-[^/]+|merge|resources)\.json
file     -            cleanup/[^/]+\.(json|command)|ccbridge-window\.sh|ccbridge\.terminal|window-requests/.+
file     -            review_check/review_check-[^/]+\.py|vlint/.+|testenv/.+|testsock-[^/]+/s|lab/ID/mcp\.sock
file     -            lab-quarantine/.+
file     other        scratch/.+
file     other        (reports|briefs|worktrees|audits|mast-stage)/.+
file     -            askq/[^/]+\.(json|lock)
file     -            term/.+
"""
_TMP = re.compile(r"(.+?)\.((?:\d+\.)?tmp\d*|[0-9a-f]{32})", re.S)        # an atomic write that was cut off, beside its file
TABLE = []
for _line in _ROWS.strip().splitlines():
    if _line.strip():
        _f, _k, _p = _line.split(None, 2)
        TABLE.append((_f, _k, re.compile(_p.replace("ID", _ID), re.S)))


def _firsts(pattern):
    """The first part of the path, for each alternative of a row's pattern: `a/b|c-[^/]+/d` -> a, c-[^/]+"""
    out, depth, cut = [""], 0, False
    for tok in re.findall(r"\\.|\[\^?[^\]]+\]|.", pattern, re.S):       # an escape, a class, one character
        depth += (tok == "(") - (tok == ")")
        if tok == "|" and not depth:
            out.append("")
            cut = False
        elif tok == "/" and not depth:
            cut = True
        elif not cut:
            out[-1] += tok
    return out


_TOPS = [re.compile(t, re.S) for t in sorted({t for _, _, _rx in TABLE for t in _firsts(_rx.pattern)})]


def top(name):
    """Does a row name `name` as the first part of a path? Then nobody can say that it holds no state."""
    return any(rx.fullmatch(name) for rx in _TOPS)


def fate(path):
    """(fate, kind) of `path`, relative to the home; None: no row names it."""
    m = _TMP.fullmatch(path)
    for f, k, rx in TABLE:
        if rx.fullmatch(path):
            if k == "other" and m and (own := fate(m[1])) and own[1] != "other":
                return "dropped", "-"
            return f, k
    own = fate(m[1]) if m else None
    return own and ("own" if own[0] == "own" else "dropped", "-")
