# -*- coding: utf-8 -*-
"""May a task go into the merge queue, and from there to main, by rule (config `next_step` = `all`)? One function decides:
`why_not(cfg, t, entry=None)` -> None (it may) or one plain sentence: why it waits for its orchestrator.

Asked before queueing (`entry` None: M3's step), by `merge enqueue` for a rule's entry, by the queue's runner before it
tears anything down and again right before main moves (`merge_gate`). Reads only. An error, or anything that cannot be read,
is a reason, never None. The conditions stand in docs/ARCHITECTURE.md, "Merge by rule".

A rule's entry carries `rule` = {"tree": what finish would commit, on which the checks passed (`merge_checks.run_again`),
"patch": the own patch's fingerprint, "review": the review that saw it, "since": epoch before the checks ran}.
Written elsewhere and only read here: task.json `hold_merge` and `step_verdicts` (absent: not set), `allow_passing` (the ids
whose check was allowed to pass before the work; absent: not known, so the task waits)."""
import os
import re

from . import (jobs, merge_own, mergeq, next_step, orch_auto, orch_review, orch_trigger, review_delta, review_need, small_path, tasks,
               verify_all, watch_round, workflow_file)
from .orch_base import ledger_state

MAX_ROUNDS = 3          # a WORKFLOW.md may say another number (`review_rounds_max`)
# Every file that decides or tests a merge, in any repository; added to `review_risk_paths` whatever the config says.
MERGE_RISK = tuple(f"ccbridge/{x}" for x in (
    "next_*.py", "cli_next.py", "review_*.py", "orch_auto.py", "orch_review.py", "orch_merge.py", "orch_finish.py", "merge*.py",
    "config.py", "worktree.py", "repoid*.py", "repoaddr.py", "harness.py", "cli_merge.py", "ledgerio.py", "orch_problems.py",
    "orch_trigger.py", "cli_tasks.py", "cli_ledger.py", "verify_all.py", "workflow_file.py", "orchestrator_rules/**")) + (
    workflow_file.NAME, "**/.claude/**", "**/CLAUDE.md", "tests/run_suite.sh", "tests/suite_tmp.py", "tests/premerge.py", "tests/run_parallel.py",
    "tests/conftest.py")
_DECIDED = re.compile(rf"(verify|reject|reopen)( {re.escape(orch_trigger.UNSURE)})? (P\d+)\b")     # a heading of decisions.md
_SETTLED = re.compile(r"(P\d+)$|skipped: \S")       # what became of a finding: a problem, or the orchestrator's skip


def _line(e):
    return " ".join(str(e).split())[:300] or type(e).__name__


def why_not(cfg, t, entry=None):
    """None: `t` may merge by rule now; else why not, in one sentence. Never raises."""
    try:
        with watch_round.anew():        # nothing from the round around it: the state as it is now
            return next((why for part in _parts(cfg, t, entry) for why in part if why), None)
    except (Exception, SystemExit) as e:  # noqa: BLE001 - not known is never yes
        return f"it could not be checked whether it may merge by rule ({type(e).__name__}: {_line(e)})"


def _parts(cfg, t, entry):
    """The conditions, the cheap ones first; each part yields reasons ("" or None: this one holds)."""
    d = t.data
    yield _switch(cfg, t, entry)
    yield _kind(d, entry)
    yield _ended(t, d)
    log = book(t)
    yield _hand(cfg, t, entry, log)
    state = ledger_state(cfg, t)
    yield _ledger(state)
    reviews = review_need.reviews_of(t.id)
    last = last_review(t, reviews)
    yield _reviews(t, d, reviews, last)
    yield _findings(t, d, reviews, state)
    yield _checks(t, d, state, log, last)
    work = merge_own.look(cfg, t)
    yield _risk(cfg, d, work)
    yield _covered(t, last, reviews, work)
    yield _entry(t, entry, last, work, state)


# --- 8, 6: the switch, what holds everything, the repository -------------------------------------------------------------
def _switch(cfg, t, entry):
    if cfg.get("next_step") != "all":
        yield f"config next_step is {cfg.get('next_step') or 'not set'}, not all: no rule merges"
    if held := next_step.held(cfg, t):
        yield f"nothing starts by rule now: {held}"
    repo = t.data.get("repo")
    if not mergeq.queue_on(cfg, repo) or not mergeq.suite_command(cfg, repo):
        yield "its repository has no merge queue with a suite"
    if not review_need.risk_globs(cfg, repo):
        yield "its repository has no list of risk paths of its own (WORKFLOW.md or config review_risk_paths)"
    if entry is None:
        from .orch_merge import merge_pending
        if t.id in merge_pending():
            yield "it is in the merge queue already"


# --- 7: work that is not for main, or not for a rule -----------------------------------------------------------------------
def _kind(d, entry):
    if held := d.get("hold_merge"):
        yield "it is marked to wait before its merge" + (f": {_line(held)}" if isinstance(held, str) else "")
    if d.get("mode") != "beacon" or d.get("review_of"):
        yield "it is a plan or a review, not a task that changes the repository"
    if not d.get("worktree") or not d.get("base_branch") or not d.get("workdir"):
        yield "it has no worktree on a branch"
    auto = d.get("mast_auto")
    if d.get("mast") or d.get("mast_wiring") or d.get("untrusted") or (auto and (
            not isinstance(auto, dict) or auto.get("on") or auto.get("reasons") or auto.get("repo_test"))):
        yield "it works with untrusted data"
    if d.get("allow_labhand") or d.get("had_labhand") or d.get("holds"):
        yield "it uses the lab or holds a machine"
    if d.get("token_audit"):
        yield "it is a token audit"
    if small_path.is_small(d):
        yield "it is of the short path, which has no review"
    if d.get("req"):
        yield f"it is a task for {d['req']}, which finishes without a commit"
    if d.get("no_commit") or (entry or {}).get("no_commit"):
        yield "it is meant to finish without a commit"


# --- 1: ended by itself, nothing open ----------------------------------------------------------------------------------------
def _ended(t, d):
    if d.get("needs_ve"):
        yield "it waits for a decision of Ve"
    j = t.last_job
    if t.status() not in ("review", "needs_orchestrator") or j is None or j.status() not in next_step.ENDED:
        yield f"its last job did not end by itself (task {t.status()}, job {j.status() if j else 'none'})"
    if err := d.get("finish_error") or d.get("error"):
        yield f"an earlier step on it failed: {_line(err)}"
    if orch_auto.held_back(t):
        yield "it is held, or its last job stopped at a stall or a usage limit"


def _ledger(s):
    probs = s["problems"]
    if not probs:
        yield "its ledger has no problem"
    if s["questions"]:
        yield "a question of its worker is open"
    if s["pending"] or s["proposed"]:
        yield "a candidate or a proposed problem waits for a decision"
    integrity = s.get("integrity")
    if not (isinstance(integrity, (list, tuple)) and integrity and integrity[0] is True):
        yield "its ledger does not pass its own integrity check"
    left = [f"{p['id']} is {p['status']}" for p in probs if p["status"] != "done"]
    if left:
        yield f"not every problem is done: {', '.join(left[:5])}"


# --- 8: a person came in between -----------------------------------------------------------------------------------------------
def book(t):
    """[(epoch, "op target")] of decisions.md. Empty or unreadable: ValueError (it begins with the task's title)."""
    text = t.read("decisions.md")
    if not text.strip():
        raise ValueError("its decisions cannot be read")
    got = orch_trigger.entries(t)
    if len(got) != len(orch_trigger._HEAD.findall(text)):
        raise ValueError("a time in its decisions cannot be read")
    return got


def _hand(cfg, t, entry, log):
    if next_step._wanted([t]):
        yield "a command by hand is running on it"
    if entry is None:
        import time
        if next_step.quiet_from(cfg, t) > time.time():
            yield "its last decision by hand is only a moment old"
        return
    since = (entry.get("rule") or {}).get("since") or entry["enqueued_ts"]
    for ts, head in log:
        if ts >= int(since) and not head.startswith("by rule"):      # whole seconds in the book
            yield f"a command by hand came after the rule's decision ({head})"


# --- 2, 9: who settled each step -----------------------------------------------------------------------------------------------
def accepted(log):
    """-> (every problem ever accepted by hand, also where the ledger's answer did not come; those whose acceptance is known
    and was not taken back since: {problem: epoch of the last one})."""
    ever, stands = set(), {}
    for ts, head in log:
        if not (m := _DECIDED.match(head)):
            continue
        op, unsure, pid = m.groups()
        if op == "verify":
            ever.add(pid)
        if op == "verify" and not unsure:
            stands[pid] = ts
        elif op != "verify":
            stands.pop(pid, None)
    return ever, stands


def _checks(t, d, state, log, last):
    by_hand, settled = accepted(log)
    noted = d.get("allow_passing")
    if not isinstance(noted, list):
        yield "it is not recorded whether a check was allowed to pass before the work (task.json allow_passing)"
    passing = {str(x) for x in noted}
    verdicts = d.get("step_verdicts") or {}
    for p in state["problems"]:
        pid = p["id"]
        if p.get("verify_cmd"):
            if pid in by_hand:
                yield f"{pid} has a check command but was accepted by hand"
            if pid in passing:
                yield f"the check of {pid} was allowed to pass before the work was done"
        elif pid not in settled:
            v = verdicts.get(pid)
            if not v:
                yield f"{pid} has no check command, and it is not recorded who settled it"
            if v["verdict"] != "holds":
                yield f"the reviewer did not say that {pid} holds"
            if v["review"] != last.id or v["tree"] != review_need.pre_tree(t, last.id):
                yield f"{pid} was settled by a review of earlier work, not by the last one"


# --- 3, 4: the reviews ------------------------------------------------------------------------------------------------------------
def _taken(t, rid):
    f = t.p("reviews") / rid / "pre" / "TAKEN"
    return f.stat().st_mtime if f.is_file() else 0.0


def last_review(t, reviews):
    """The closed review whose snapshot is the newest, None without one."""
    done = [(_taken(t, r.id), r.id, r) for r in reviews if r.status() == "done"]
    return max(done, key=lambda x: x[:2])[2] if done else None


def _reviews(t, d, reviews, last):
    if any(r.status() not in tasks.FINAL for r in reviews):
        yield "a review of it is not closed yet"
    if last is None:
        yield "no independent review of it is closed"
    from . import next_back
    if next_back.unreviewed(t, last):
        yield "it went back to its worker after its last review: the new work has none"
    trees = {review_need.pre_tree(t, r.id) or r.id for r in reviews if r.status() == "done"}
    most = workflow_file.get(d.get("repo"), "review_rounds_max") or MAX_ROUNDS
    if len(trees) > most:
        yield f"it took {len(trees)} review rounds, more than {most}"


def _findings(t, d, reviews, state):
    for severity, became, text in unsettled(t, d, reviews, state):
        if severity != "low" or became.startswith("undecided"):
            yield text


def unsettled(t, d, reviews, state):
    """(severity, what was recorded, one sentence) of each finding that is neither a problem nor a skip; severity None: a review whose
    findings are not known. Every round, also an earlier or an abandoned one: a clean later review settles no finding."""
    known, told = {p["id"] for p in state["problems"]}, d.get("reviews") or {}
    byid, closed = {r.id: r for r in reviews}, {r.id for r in reviews if r.status() == "done"}
    for rid in sorted({r.id for r in reviews} | set(told)):
        at = t.p("reviews") / rid / "findings.json"
        if rid not in closed and rid not in told and not at.exists():       # abandoned, never applied: its own folder has them
            r = byid[rid]
            if not os.path.isdir(r.data.get("workdir") or ""):
                if r.last_job:
                    yield None, "", f"review {rid} was abandoned and its folder is gone: what it found is not known"
                continue                # it never ran
            at = os.path.join(orch_review._source(r), "findings.json")
            if not os.path.lexists(at):
                continue                # abandoned before it said anything
        found = jobs.read_json(at, None)
        if not isinstance(found, list) or not all(isinstance(f, dict) and isinstance(f.get("id"), str) for f in found):
            yield None, "", f"the findings of review {rid} cannot be read"
            continue
        became = (told.get(rid) or {}).get("findings") or {}
        for f in found:
            res = str(became.get(f["id"]) or "")
            m = _SETTLED.match(res)
            if not m or (m.group(1) and m.group(1) not in known):
                yield f.get("severity"), res, (f"finding {f['id']} ({f.get('severity')}) of review {rid} is not settled: "
                                               f"neither a problem nor a skip ({_line(res or 'nothing recorded')})")


def chain(t, last, reviews):
    """What the reviews up to `last` were not shown of the work they are about, whatever changed since."""
    byid, r, seen, newer = {x.id: x for x in reviews}, last, set(), None
    while r is not None:                # a review of a fix round leans on the one before it
        if r.id in seen or r.status() != "done" or not _taken(t, r.id):
            yield f"the reviews do not cover all of its work: {r.id} is not closed or has no snapshot"
            return
        seen.add(r.id)
        if newer and (lost := merge_own.hidden(t, r.id, newer)):
            yield (f"review {newer} of a fix round was not shown that the task's own lines changed their order or place since "
                   f"{r.id}: {', '.join(lost[:5])}" + (" and more" if len(lost) > 5 else ""))
        if base := r.data.get("review_base"):
            try:
                review_need._git(["merge-base", "--is-ancestor", base, review_delta.ref_base(t, r.id)], t.data["workdir"])
            except review_need.GitError:
                yield f"review {r.id} saw only the part of its work since {base[:10]}"
        since = r.data.get("review_since")
        if since and since not in byid:
            yield f"the review {since}, on which {r.id} builds, cannot be found"
        newer, r = r.id, byid.get(since) if since else None


def _covered(t, last, reviews, work):
    yield from chain(t, last, reviews)
    if new := merge_own.unseen(t, last.id, work):
        yield f"its work is not what review {last.id} saw: {', '.join(new[:5])}" + (" and more" if len(new) > 5 else "")


# --- 5: risk paths -----------------------------------------------------------------------------------------------------------------
def risky(cfg, repo, paths):
    """The `paths` on a risk path of the repository or of MERGE_RISK (`*.md` and `.claude/` too)."""
    rx = [review_need.glob_re(g) for g in (*review_need.risk_globs(cfg, repo), *MERGE_RISK)]
    return [p for p in paths if any(r.match(p.replace("\n", " ")) for r in rx)]     # `.` matches no line break


def _risk(cfg, d, work):
    if not work.changes:
        yield "it changes nothing"
    if hit := risky(cfg, d["repo"], sorted(work.changes)):
        yield f"it changes a file on a risk path: {', '.join(hit[:5])}" + (" and more" if len(hit) > 5 else "")


# --- the entry -------------------------------------------------------------------------------------------------------------------------
def rule_of(work, review_id, since):
    return {"tree": work.tree, "patch": merge_own.fingerprint(work), "review": review_id, "since": since}


def _entry(t, entry, last, work, state):
    d = t.data
    if entry is None:
        return
    rule = entry.get("rule")
    if not isinstance(rule, dict) or not all(isinstance(rule.get(k), str) and rule[k] for k in ("tree", "patch", "review")):
        yield "its queue entry does not say on which work the rule decided"
    if not merge_own.same_tree(d["workdir"], rule["tree"], work.tree) or (
            rule["tree"] == work.tree and rule["patch"] != merge_own.fingerprint(work)):
        yield "its work changed since its checks ran for the merge queue"
    if rule["review"] != last.id:
        yield f"another review than {rule['review']} is the last one now"
    yield verify_all.why(t, state, work.tree)
