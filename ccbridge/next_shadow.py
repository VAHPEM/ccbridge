# -*- coding: utf-8 -*-
"""`next_step` = `shadow`: for each task the rule would have queued, did its orchestrator do the same? (`ccbridge merge shadow`)

task.json `rule_shadow` is a list of cases: {"key", "ts", "tree", "patch", "review", "acts": how many decisions by hand the
book held, "state": "open" | "agree" | "differ", "why"}. The first act by hand on that same work decides: queued unchanged
agrees; a problem, a rejection, a new review, an edit or anything else that says "not yet" differs. A case that is decided
is never written again, so a later act takes no "differ" away.
An act by hand while the checks run again makes no case: it is not counted at all."""
import time

from . import merge_own, next_merge, review_need, tasks

KEY = "rule_shadow"
# the beginning of a decision's heading -> why it differs. What is not here (a note, a rename) says nothing about the merge.
DIFFERS = (
    ("reject", "a step was rejected"), ("reopen", "a step was reopened"), ("problem add", "a problem was added"),
    ("set verify", "the check of a step was changed"), ("accept problem", "a proposed problem was accepted"),
    ("review new", "another review was started"), ("review apply", "findings of a review were applied"),
    ("continue", "its worker was sent on"), ("lead", "its worker got a new lead"), ("pick", "its worker got a next step"),
    ("ask-ve", "it was handed to Ve"), ("merge hold", "it was marked to wait before its merge"),
    ("task abandon", "it was abandoned"))
UNKNOWN = "it was queued, and whether its work was unchanged cannot be read any more"


def _open(t):
    """The case that waits for an act, or None (only the last one can)."""
    cases = t.data.get(KEY) or []
    return cases[-1] if cases and cases[-1]["state"] == "open" else None


def _same(t, case, work):
    return merge_own.same_tree(t.data["workdir"], case["tree"], work.tree) or case["patch"] == merge_own.fingerprint(work)


def _committed(t, case):
    """The commit of the finished task holds the work of `case`; None: it cannot be read."""
    d = t.data
    try:
        return merge_own.same_tree(d["repo"], case["tree"], merge_own.tree_sha(d["repo"], d["commit"])) if d.get("commit") else None
    except (OSError, KeyError, ValueError):
        return None


def _judge(t, case):
    """-> (state, why) by the decisions since; ("open", "") without one that counts."""
    for head in next_merge.by_hand(t)[case["acts"]:]:
        if head.startswith("merge enqueue "):       # `queued` was not there to look at the work: what was merged says it
            same = _committed(t, case)
            return ("agree", "") if same else ("differ", UNKNOWN)
        if head.startswith("task finish "):
            if t.data.get("merged") and _committed(t, case):
                return "agree", ""
            return "differ", "it was finished by hand, not with this work merged"
        for start, why in DIFFERS:
            if head.startswith(start + " "):
                return "differ", f"{why} ({head})"
    return "open", ""


def _decide(t, case, state, why):
    def change(d):
        for c in d.get(KEY) or []:
            if c["key"] == case["key"] and c["state"] == "open":
                c.update(state=state, why=why, decided_ts=time.time())
    if state != "open":
        t.update(change)


def add(t, key, rule):
    """The rule would have queued exactly this work. The same work with main merged in goes on as the same case."""
    case = _open(t)
    if case:
        _decide(t, case, *_judge(t, case))
    new = {"key": key, "ts": time.time(), "tree": rule["tree"], "patch": rule["patch"], "review": rule["review"],
           "acts": len(next_merge.by_hand(t)), "state": "open", "why": ""}

    def change(d):
        cases = d.setdefault(KEY, [])
        if any(c["key"] == key for c in cases):
            return                      # a process that died right after this
        if cases and cases[-1]["state"] == "open" and cases[-1]["patch"] == new["patch"]:
            cases[-1].update(key=key, tree=new["tree"], review=new["review"], acts=new["acts"])
        else:
            for c in cases:
                if c["state"] == "open":
                    c.update(state="differ", why=EDITED, decided_ts=time.time())
            cases.append(new)
    t.update(change)


EDITED = "its work was changed after the rule would have queued it"


def edited(cfg, t):
    """In a round: an act so far, or an edit of the work without a word in the book."""
    case = _open(t)
    if not case:
        return
    state, why = _judge(t, case)
    if state == "open":
        now = review_need.now_tree(cfg, t)
        if case.get("now") == now:
            return
        if _same(t, case, merge_own.look(cfg, t)):
            t.update(lambda d: d[KEY][-1].update(now=now))
            return
        state, why = "differ", EDITED
    _decide(t, case, state, why)


def before_queue(cfg, t):
    """Called by `merge enqueue` by hand before the entry is made (a batch may change the worktree at once). -> what to call
    once it is made. Never raises: the merge does not depend on it."""
    def nothing():
        return None
    try:
        case = _open(t)
        if not case:
            return nothing
        state, why = _judge(t, case)
        if state == "open":
            state, why = ("agree", "") if _same(t, case, merge_own.look(cfg, t)) else ("differ", EDITED)
    except Exception:  # noqa: BLE001 - `_judge` decides it later from what was merged
        return nothing

    def queued():
        try:
            _decide(t, case, state, why)
        except Exception:  # noqa: BLE001 - as above
            pass
    return queued


def report(ts=None):
    """`ccbridge merge shadow`. Reads only."""
    n, out = {"agree": 0, "differ": 0, "open": 0}, []
    for t in tasks.all_tasks() if ts is None else ts:
        for case in t.data.get(KEY) or []:
            state, why = _judge(t, case) if case["state"] == "open" else (case["state"], case["why"])
            n[state] += 1
            if state == "differ":
                when = time.strftime("%Y-%m-%d %H:%M", time.localtime(case["ts"]))
                out.append(f"differs: {t.id}: {why}; the rule would have queued it at {when} (tree {case['tree'][:10]}, "
                           f"review {case['review']})")
    return "\n".join([f"shadow: {n['agree']} agree, {n['differ']} differ, {n['open']} open"] + out)
