# -*- coding: utf-8 -*-
"""The record of a task's checks run again (`ccbridge verify-all <task>`; `merge_checks.run_all` runs them), who reads it, and what is
left for the orchestrator to read itself (docs/ARCHITECTURE.md "Checks run again").

`<task dossier>/verify-all.json` = {"tree": what finish would commit, on which they ran, "started", "seconds", "changed": the files that
changed meanwhile, "checks": [one row per done problem with a check command: "problem", "title", "key": of the command and the candidate, "cmd",
"ok", "exit", "timed_out", "limit", "seconds", "said": the last line, "files": named by the check or its output, "passed": the tree of its last
pass, "since": the files changed after that pass, "broke": when it was first seen red after that pass]}. It counts for exactly that tree and those commands.

`why(t, state, tree)` -> None or why the record does not let the task merge: `merge_rule` asks for a rule's entry, `by_hand` for
`merge enqueue`. `report` prints it; its `read` part is all that the orchestrator opens itself."""
import hashlib
import os
import re
import shlex
import time

from . import handoff_wrap, jobs, ledgerio, merge_own, review_need
from .orch_base import ledger_state

NAME = "verify-all.json"
SHOW = 8                # file names on one line of a failed check
# a whole run of path characters, tried once: linear in the text, also for a blob on one line (no path is longer than 4096)
_PATH = re.compile(r"(?<![\w@+./-])[\w@+./-]{1,4096}(?![\w@+./-])")


def line(e, n=300):
    return " ".join("".join(c if c.isprintable() else " " for c in str(e)).split())[:n]


def command(t, p):
    """The problem's own check (never the coach's wrapper), with the candidate beacon gave it."""
    cmd = p["verify_cmd"]
    if handoff_wrap.is_wrapped(cmd):
        cmd = (t.data.get("handoff_verify") or {})[p["id"]]
    return f"BEACON_CANDIDATE={shlex.quote(str(p.get('candidate') or ''))}; export BEACON_CANDIDATE\n{cmd}"


def key(t, p):
    return hashlib.sha256(command(t, p).encode("utf-8", "surrogateescape")).hexdigest()


def checked(state):
    """The problems whose check runs again."""
    return [p for p in state["problems"] if p["status"] == "done" and p.get("verify_cmd")]


def read(t):
    rec = jobs.read_json(t.p(NAME), None)
    return rec if isinstance(rec, dict) and rec.get("tree") and isinstance(rec.get("checks"), list) else None


# --- one row ----------------------------------------------------------------------------------------------------------------------
def files_named(wd, text, changed=()):
    """The files of `wd` that `text` names, those the task changed first."""
    root, out = os.path.realpath(wd), []
    for m in dict.fromkeys(_PATH.findall(text)):
        full = os.path.realpath(os.path.join(root, m.rstrip(".")))      # a sentence may end after it
        rel = os.path.relpath(full, root)
        if full.startswith(root + os.sep) and rel not in out and os.path.isfile(full):
            out.append(rel)
    return sorted(out, key=lambda x: x not in changed)


def _between(wd, old, new):
    """The files that differ, None: not known (git dropped the old tree)."""
    try:
        return [] if old == new else sorted(merge_own.changes(wd, old, new))
    except Exception:  # noqa: BLE001 - only a hint is lost
        return None


def row(t, p, r, limit, work, before):
    """`r`: `ledgerio.run_check`'s answer; `before`: the record this one replaces."""
    d, ok, k = t.data, r["exit"] == 0 and not r["timed_out"], key(t, p)
    if d.get("untrusted") or d.get("mast"):
        said = "its output is not shown, the task works with untrusted data"
    else:
        said = line((r["tail"].splitlines()[-1:] or ["no output"])[0])
    old = next((x for x in (before or {}).get("checks") or () if x["problem"] == p["id"] and x["key"] == k), {})
    out = {"problem": p["id"], "title": line(p.get("title") or "", 120), "key": k, "cmd": line(command(t, p).split("export BEACON_CANDIDATE\n", 1)[1]),
           "ok": ok, "exit": r["exit"], "timed_out": r["timed_out"], "limit": limit, "seconds": round(r["seconds"], 1), "said": said,
           "passed": work.tree if ok else old.get("passed")}
    if not ok:
        out["files"] = files_named(d["workdir"], command(t, p) + "\n" + r["tail"], work.changes)
        if out["passed"]:
            out["broke"] = (not old["ok"] and old.get("broke")) or time.time()
            out["since"] = _between(d["workdir"], out["passed"], work.tree)
    return out


def red(x):
    """One failed row in one sentence."""
    if x["timed_out"]:
        return f"the check of {x['problem']} did not end within {x['limit']:g} s when it ran again"
    return f"the check of {x['problem']} fails when it runs again (exit {x['exit']}: {x['said']})"


# --- who reads it -------------------------------------------------------------------------------------------------------------------
def why(t, state, tree, forgiven=None):
    """None: every check of `state` passed on `tree`; else why not, in one sentence. `forgiven`: {problem accepted by hand: when}: its check
    may be red. When the same check passed before, a later edit broke it: only an acceptance after it was seen red covers that."""
    need, forgiven = checked(state), forgiven or {}
    if not need:
        return None
    rec, run = read(t), f"run `ccbridge verify-all {t.id}`"
    if rec is None:
        return f"its checks did not run again: {run}"
    if rec.get("changed"):
        return f"its work changed while its checks ran again ({_few(rec['changed'])}): {run}"
    try:
        same = merge_own.same_tree(t.data["workdir"], rec["tree"], tree)
    except review_need.GitError:            # the old tree is gone
        same = False
    if not same:
        diff = _between(t.data["workdir"], rec["tree"], tree)
        return "its work changed since its checks ran again" + (f" ({_few(diff)})" if diff else "") + f": {run}"
    rows = {x["problem"]: x for x in rec["checks"]}
    for p in need:
        x = rows.get(p["id"])
        if x is None or x["key"] != key(t, p):
            return f"the check of {p['id']} is new or was changed since the checks ran again: {run}"
        # whole seconds in the book: an acceptance in the second of the red run does not count
        if not x["ok"] and p["id"] in forgiven and x.get("passed") and not forgiven[p["id"]] > (x.get("broke") or float("inf")):
            return (f"{red(x)}; it passed before, so its acceptance by hand does not cover this (if the work is right: reopen "
                    f"{p['id']}, accept it again, then {run})")
        if not x["ok"] and p["id"] not in forgiven:
            return red(x)
    return None


def accepted(t):
    """{problem: when} of each acceptance by hand that stands: the orchestrator judged them, whatever their check says."""
    from . import merge_rule
    try:
        return merge_rule.accepted(merge_rule.book(t))[1]
    except ValueError:                      # not readable: nobody accepted anything
        return {}


def by_hand(cfg, t):
    """`why` for a `merge enqueue` by hand. A task without a ledger, or without a check, has nothing to run."""
    try:
        state = ledger_state(cfg, t)
    except ledgerio.LedgerOpError:          # one that exists and cannot be read is refused by `finish_checks`
        return None
    if not checked(state):
        return None
    return why(t, state, merge_own.look(cfg, t).tree, accepted(t))


# --- what the orchestrator sees -------------------------------------------------------------------------------------------------------
def _few(names):
    return ", ".join(line(x) for x in names[:SHOW]) + (f" (+{len(names) - SHOW} more)" if len(names) > SHOW else "")


def _unjudged(t, state, last):
    """The problems no check speaks for and nobody judged yet."""
    hand, said = accepted(t), t.data.get("step_verdicts") or {}
    for p in state["problems"]:
        if p["status"] == "abandoned":
            continue
        if p["status"] != "done":
            yield f"{p['id']} is {p['status']}: " + ("its check did not run again" if p.get("verify_cmd") else "it has no check command, judge it")
        elif not p.get("verify_cmd") and p["id"] not in hand:
            v = said.get(p["id"]) or {}
            if last is None or v.get("verdict") != "holds" or v.get("review") != last.id or v.get("tree") != review_need.pre_tree(t, last.id):
                yield f"{p['id']} has no check command and neither you nor the last review judged it: judge it"


def to_read(cfg, t, state, work, rec):
    """[what the orchestrator must read itself, its files in full]. What cannot be told is something to read."""
    from . import merge_rule
    out = [f"{x['problem']}: its check failed" + (f"; files: {_few(x['files'])}" if x.get("files") else "")
           + (f"; changed since it last passed: {_few(x['since'])}" if x.get("since") else "")
           for x in (rec or {}).get("checks") or () if not x["ok"]]
    try:
        reviews = review_need.reviews_of(t.id)
        last = merge_rule.last_review(t, reviews)
        out += _unjudged(t, state, last)
        for rid, r in sorted((t.data.get("reviews") or {}).items()):
            out += [f"finding {fid} of review {rid} was {line(res, 160)}: {t.p('reviews') / rid / (fid + '.md')}"
                    for fid, res in sorted((r.get("findings") or {}).items()) if str(res).startswith(("not reproduced", "undecided"))]
        out += [text for _sev, res, text in merge_rule.unsettled(t, t.data, reviews, state) if not res.startswith(("not reproduced", "undecided"))]
        if hit := merge_rule.risky(cfg, t.data["repo"], sorted(work.changes)):
            out.append(f"on a risk path: {', '.join(map(line, hit))}")
        if last is None:
            unseen = sorted(work.changes)
        else:
            out += list(merge_rule.chain(t, last, reviews))
            unseen = merge_own.unseen(t, last.id, work)
        if unseen:
            out.append(f"no independent review saw: {', '.join(map(line, unseen))}")
    except Exception as e:  # noqa: BLE001 - not known is never "nothing to read"
        out.append(f"the whole diff: what the reviews saw could not be told ({type(e).__name__}: {line(e)})")
    return out


def report(cfg, t, state, work):
    """-> (lines, may it merge by its checks). Of the stored record, for the work as it is now."""
    rec, no = read(t), why(t, state, work.tree, accepted(t))
    rows, out = (rec or {}).get("checks") or [], []
    if rec:
        out.append(f"{t.id}: {sum(x['ok'] for x in rows)} of {len(rows)} checks pass (tree {rec['tree'][:10]}, {rec['started']}, {rec['seconds']:g} s)")
    for x in rows:
        how = "ok" if x["ok"] else f"FAILED, no end within {x['limit']:g} s" if x["timed_out"] else f"FAILED, exit {x['exit']}: {x['said']}"
        out.append(f"{x['problem']} {how} ({x['seconds']:g} s) {x['title']}")
        if not x["ok"]:
            out.append(f"   check: {x['cmd']}")
    lines = [ln for f in work.files.values() for ln in f[1]]
    plus = sum(ln[:1] == "+" for ln in lines)
    out.append(f"change: {len(work.changes)} files, +{plus} -{len(lines) - plus}")
    out.append(f"merge: blocked: {no}" if no else "merge: its checks do not block it")
    todo = to_read(cfg, t, state, work, rec)
    if not todo:
        return out + ["read: nothing, the checks and the review cover it"], not no
    return out + ["read these, nothing else:"] + [f"- {x}" for x in todo] + [
        f"one file: git -C {shlex.quote(t.data['workdir'])} diff {work.base[:12]} -- FILE"], not no
