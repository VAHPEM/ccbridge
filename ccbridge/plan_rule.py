# -*- coding: utf-8 -*-
"""A plan's step closes by itself when its tasks are finished, and opens again with a new one (README "Plan links").

`finished` runs in the round in which a task ends (`orch_finish.finish_close`: `task finish`, the merge queue; `abandon_task`), `sweep` at
every Factory tick for whatever that round missed. A step closes when it has a task, none of its tasks is open and at least one is done (an
abandoned one does not count; a commit merged into no branch keeps it open, `unmerged`):
evidence (the tasks and their merge commits), proposal and acceptance, as `orchestrator`, and a line
`by rule: ...` in the plan's decisions.md.

Left alone: everything under Stop all or a pause; a closed, orphan or other person's plan, and one whose run is not on this machine; a step
that is blocked, proposed or abandoned; a step of a REQ (its marker, or a tied task's) that nobody has acknowledged (`req ack`); a step a
person opened or rejected after its last task was tied (`by_a_person`).

Steps without a task: `plan_own`. A step with a `verify:` closes only when that passes, in the plan's folder: the checkout must be on the branch the tasks were merged into and
hold their commits. The check may take minutes, so it runs in a process of its own (`main`); red: the step stays open and the board says so once.

Once: `next_step`'s flock of the plan (`step.lock`: one process at a time, a command by hand first), and in the plan's task.json `step_rule`
{step: {tasks, state, text, ts, n}}: the rule acts only when a tied task is not in `tasks`. `claimed`, found under that lock, is a process
that died in it: its step is looked at again and finished."""
import contextlib
import json
import os
import re
import subprocess
import sys
import threading
import time

from . import config, eureka_store, jobs, ledgerio, orch_decisions, orch_trigger, pause, plan_links, plan_own, repoid, stopall, tasks, watch_round, webread, \
    worktree
from .orch_base import OperationFailed, OrchestratorError, ledger_op, refuse_inside_worker
from .plan_ties import GONE, ledger_here, rows, state, tie_new

KEY, DUE = "step_rule", "step_due"
OPEN = ("todo", "in_progress", "active", "pending_verification")        # a step the rule may close
TRIES = 3           # a ledger call that broke off is tried again this often
SAID_FOR = 3600     # s: what the rule could not do is a board item this long
RUNS = object()
WAIT = 10           # s `finished` waits for another process's step on the same plan


# --- ledger -------------------------------------------------------------------------------------------------------------------
def told(done):
    """A line for each finished task: what the evidence says of it."""
    out = []
    for t in done:
        d = t.data
        said = (f"merged into {d.get('base_branch') or 'its branch'} as {d['commit']}" if d.get("merged") and d.get("commit") else
                f"committed as {d['commit']}" + ", not merged" * unmerged(t) if d.get("commit") else "finished without a commit")
        if isinstance(d.get("merged_in"), dict) and d["merged_in"].get("commit"):
            said += f" of its own, in {d['merged_in']['commit']}"
        out.append(f"{t.id}: {said} ({' '.join(str(d.get('title') or '').split())[:120]})")
    return out


def settle(cfg, p, row, summary, content, candidate):
    """Evidence, proposal and acceptance of the step `row`, as `orchestrator`. A step with a `verify:` is accepted by that check alone.
    -> (closed?, why not)."""
    pid, check = row["id"], row.get("verify_cmd")
    r = ledger_op(cfg, p, "evidence", node=pid, summary=summary, content=content, ref="", kind="note")
    r = r if isinstance(r, dict) else {"id": r}
    got = {"status": row["status"]}
    if check or row["status"] != "pending_verification":
        got = ledger_op(cfg, p, "propose", problem=pid, candidate=candidate, evidence=[r.get("duplicate_of") or r.get("id")], summary=summary) or {}
    if got.get("status") == "pending_verification" and not check:
        ledger_op(cfg, p, "verify", problem=pid, accept=True, note=summary)
        return True, ""
    if got.get("status") == "done":
        said = str(got.get("detail") or "").strip()
        with contextlib.suppress(OrchestratorError):        # the step is done all the same
            ledger_op(cfg, p, "evidence", node=pid, summary="its check is green", content=f"$ {check}\n{said}", ref="", kind="output")
        return True, ""
    why = " ".join(str(got.get("detail") or "").split())[:300]
    return False, (f"its check is red: {why or check[:200]}" if check else f"it is {got.get('status')}: {why}")


def reopen_due(cfg, p):
    """The closed steps of `p` that got an open task: open again, logged. The caller holds the rules or the commands off. -> lines."""
    due = [s for s in p.data.get(DUE) or () if isinstance(s, str)]
    if not due:
        return []
    have, out = {r["id"]: r["status"] for r in rows(cfg, p)}, []
    for s in due:
        if have.get(s) == "done" or have.get(s) in GONE:
            who = [t.id for t in _tied(p.data, s) if t.data and t.status() not in tasks.FINAL]
            why = f"{s} opened again: {', '.join(who) or 'a new task'} is tied to it"
            ledger_op(cfg, p, "reopen", node=s, note=why)
            p.log_decision("by rule:", s, f"by rule: {why}", "a step is open while a task of it is")
            out.append(f"  plan {p.id}: {why}")

        def change(d, s=s):
            d[DUE] = [x for x in d.get(DUE) or () if x != s]
        p.update(change)
    return out


# --- which step ---------------------------------------------------------------------------------------------------------------
def _tied(d, step):
    return [tasks.Task(config.tasks_dir() / i) for i in plan_links.of(d.get("links"), step)]


def _finished(ts):
    """The done tasks of `ts` when a step with these may close, else None."""
    if any(not t.data or t.status() not in tasks.FINAL for t in ts):        # a dossier that cannot be read is not known to be finished
        return None
    return [t for t in ts if t.status() == "done"] or None


def unmerged(t):
    """Is the work of the done task `t` a commit on its own branch only? (Made from a detached HEAD: no branch to merge it into.)"""
    d = t.data
    return bool(t.status() == "done" and d.get("worktree") and d.get("commit") and not d.get("merged"))


def _record(d, step):
    r = (d.get(KEY) or {}).get(step) if isinstance(d.get(KEY), dict) else None
    return r if isinstance(r, dict) else {}


def _new(d, step):
    """Is there something the rule has not done for `step` yet?"""
    r = _record(d, step)
    return r.get("state") in ("claimed", "away") or bool(set(plan_links.of(d.get("links"), step)) - set(r.get("tasks") or ()))


def _graph(p):
    return webread.read_graph(os.path.join(p.data["beacon_run"], "graph.json"))


def _free(p, step, done):
    return not by_a_person(p, step) and not _req_waits(p, step, done)


def _candidates(p):
    """The steps to look at in the ledger, from the dossiers and graph.json alone: every tick asks this of every open plan."""
    d = p.data
    out = [s for s in plan_links.steps(d.get("links")) if _new(d, s) and _finished(_tied(d, s))]
    if out:
        have = {n["id"]: n["status"] for n in webread.problems(_graph(p))}
        # done and `claimed`: only the record is to be ended; an open one may have been opened by a person since
        out = [s for s in out if have.get(s) == "done" and _record(d, s).get("state") == "claimed"
               or have.get(s, "todo") in OPEN and _free(p, s, _finished(_tied(d, s)))]
    return sorted(out, key=plan_links.by_name)


def _alone(p, have, ts=None):
    """(the steps without a task to look at, is it time to say what is left?), as `_candidates`. `have`: {step: status}."""
    bare = plan_own.bare_open(p, have)
    claimed = [s for s, st in have.items() if st == "done" and _record(p.data, s).get("state") == "claimed" and not plan_links.of(p.data.get("links"), s)]
    if not bare and not claimed:
        return [], False
    ts = plan_own.members(p, ts)
    done = plan_own.done_of(ts)
    look = [s for s in bare if plan_own.due(_record(p.data, s), done) and _free(p, s, [])]
    return claimed + look, bool(bare) and all(_record(p.data, s).get("state") == "bare" for s in bare) and plan_own.said(p) != bare \
        and all(t.status() in tasks.FINAL for t in ts)


def by_a_person(p, step):
    """Was `step` opened or rejected after its last task was tied: by a command (decisions.md) or in beacon itself (graph.json's events)?
    Only a task that is still tied counts: one taken out again (`--clear`) ends nobody's reopen; a close by hand does."""
    tied, hand, links = 0.0, False, plan_links.of(p.data.get("links"), step)
    for ts, head, text in orch_trigger.entries_text(p):
        op, _, target = head.replace(f" {orch_trigger.UNSURE}", "").partition(" ")
        if head == f"plan link {p.id} {step}":
            m = re.search(rf"^{re.escape(step)} -> ([^\s;]+)", text, re.M)
            if m and m.group(1) in links:
                tied, hand = ts, False
        elif op in ("reopen", "reject") and target == step:
            hand = True
        elif head == f"verify {step}" or head == f"plan done {step}" and re.search(rf"^{re.escape(step)} done$", text, re.M):
            tied, hand = ts, False              # a person closed it since: that answers the reopen
    if hand:
        return True
    return any(node == step and ts >= tied for node, ts in (_graph(p) or {}).get("hand") or ())


def _req_waits(p, step, done):
    """The REQ of `step` (its marker) or of a finished task whose result nobody acknowledged, or that cannot be read, else None."""
    mark = orch_decisions.read(p).get(step) or {}
    for rid in [mark.get("req") if mark.get("kind") == "req" else None] + [t.data.get("req") for t in done]:
        if rid:
            try:
                if not eureka_store.read_req(rid).get("ack"):
                    return rid
            except LookupError:
                return rid
    return None


def _not_in_main(p, done):
    """Why the check of a step cannot say anything about the merged work in the plan's folder, "" when it can."""
    wd = p.data.get("workdir") or ""
    if not os.path.isdir(wd):
        return f"the plan's folder {os.path.basename(wd)} is gone"
    if not worktree.is_repo(wd):
        return ""
    here = repoid.main(wd)
    for t in done:
        d = t.data
        if not d.get("commit") or not d.get("repo") or repoid.main(d["repo"]) != here:
            continue
        on, base = worktree.current_branch(wd), d.get("base_branch")
        if base and on != base:
            return f"the plan's folder is on {on or 'no branch'}, not on {base}"
        if worktree.git(["merge-base", "--is-ancestor", d["commit"], "HEAD"], wd, check=False).returncode:
            return f"the plan's folder does not have the commit of {t.id}"
    return ""


# --- one step -----------------------------------------------------------------------------------------------------------------
def _put(p, step, tied, state_, text="", **more):
    """The record of `step`; only while its tasks are still `tied`. -> written?"""
    ok = []

    def change(d):
        if set(plan_links.of(d.get("links"), step)) != set(tied):
            return
        was = _record(d, step)
        rec = {"tasks": list(tied), "state": state_, "text": text, "ts": time.time(), "n": (was.get("n") or 0) + 1 if was.get("state") == state_ == "claimed" else 1,
               **more}
        d[KEY] = dict(d[KEY] if isinstance(d.get(KEY), dict) else {}, **{step: rec})
        ok.append(rec)
    p.update(change)
    return ok[0] if ok else None


def _end(p, step, tied, state_, text, **more):
    """How the rule's step ended: recorded, logged. -> its line."""
    _put(p, step, tied, state_, text, **more)
    p.log_decision("by rule:", step, f"by rule: {text}", "every task of the step is finished" if tied else "every step with tasks is done")
    return f"plan {p.id}: by rule: {text}"


def _close(cfg, p, row, own, ts=None):
    """The step `row` closed, when the rule may. Under the plan's step.lock. `own`: in the process for checks. `ts`: the plan's tasks, for a
    step without one. -> a line or None; RUNS: its check needs the process."""
    from .orch_board import verifying
    step, d = row["id"], p.data
    tied, rec = plan_links.of(d.get("links"), step), _record(d, step)
    done = _finished(_tied(d, step)) if tied else plan_own.done_of(ts or ())
    if not done or not (_new(d, step) if tied else plan_own.due(rec, done)):
        return None
    more = {} if tied else {"after": [t.id for t in done]}
    good = f"{step} closed: {_names(done)}" if tied else f"{step} closed: its own check is green"
    if row["status"] == "done" and rec.get("state") == "claimed" and set(rec.get("tasks") or ()) == set(tied):       # died right after it
        return _end(p, step, tied, "closed", good, **more)
    if row["status"] not in OPEN:
        return None
    if tied and (alone := [t for t in done if unmerged(t)]):
        return _end(p, step, tied, "unmerged", f"{step} stays open: {_names(alone)}: committed, but merged into no branch; once it is, "
                    f"`ccbridge plan done {p.id} {step} --why \"<where it was merged>\"`")
    if not tied and not row.get("verify_cmd"):
        _put(p, step, tied, "bare", **more)
        return None
    if row.get("verify_cmd"):
        if verifying({"pending": [dict(row, pending_ts=row.get("pending_ts"))], "verify_timeout": row.get("verify_timeout")}):
            return None                     # somebody's own proposal: its check runs
        if why := _not_in_main(p, done):
            text = f"{step} stays open, its check did not run: {why}"
            if rec.get("text") == text:
                return None                 # said; looked at again every round
            return _end(p, step, tied, "away", text, **more)
        if not own:
            return RUNS
    rec = _put(p, step, tied, "claimed", **more)
    if rec is None:                         # a task was tied or cleared at this moment: the next round
        return None
    if rec["n"] > TRIES:
        return _end(p, step, tied, "failed", f"{step} stays open: the ledger did not take it {TRIES} times; `ccbridge plan done {p.id} {step} --why ...`",
                    **more)
    by = f"finished: {_names(done)}" if tied else "every step with tasks is done"
    try:
        ok, why = settle(cfg, p, row, f"by rule: {_names(done) if tied else by}", "\n".join([by] * (not tied) + told(done)), by)
    except OperationFailed as e:
        if not row.get("verify_cmd"):
            raise                           # `claimed` stays: the next round goes on
        ok, why = False, f"its check did not end: {' '.join(str(e).split())[:300]}"
    except OrchestratorError as e:
        ok, why = False, " ".join(str(e).split())[:300]
    if ok:
        row["status"] = "done"
        return _end(p, step, tied, "closed", good, **more)
    return _end(p, step, tied, "red" if row.get("verify_cmd") else "failed", f"{step} stays open, {'its tasks are finished' if tied else by}: {why}", **more)


def _names(done):
    return ", ".join(t.id + (f" ({t.data['commit'][:10]})" if t.data.get("commit") else "") for t in done)


# --- a round -----------------------------------------------------------------------------------------------------------------
def _held(cfg):
    return stopall.stopped() or bool(pause.peek(cfg))


def _todo(p, ts):
    if p.data.get(DUE) or _candidates(p):
        return True
    look, left = _alone(p, {n["id"]: n["status"] for n in webread.problems(_graph(p))}, ts)
    return bool(look or left)


def _steps(cfg, p, own, ts):
    """One look at the steps of `p`, under its step.lock. -> lines."""
    out = reopen_due(cfg, p)
    s = state(cfg, p)
    came = {x["id"]: x.get("pending_ts") for x in s.get("pending") or ()}
    have = {r["id"]: dict(r, pending_ts=came.get(r["id"]), verify_timeout=s.get("verify_timeout")) for r in s.get("problems") or ()}
    runs = []

    def close(steps, ts=None):
        for step in steps:
            if _held(cfg):                  # a check takes minutes: a pause or Stop all may have begun since the last step
                return
            line = _close(cfg, p, have[step], own, ts) if step in have else None
            (runs if line is RUNS else out).extend([step] if line is RUNS else [line] * bool(line))
    close(_candidates(p))
    ts = plan_own.members(p, ts)
    close(_alone(p, {i: r["status"] for i, r in have.items()}, ts)[0], ts)
    if _alone(p, {i: r["status"] for i, r in have.items()}, ts)[1]:
        out += plan_own.left(p, list(have.values()), ts)
    if runs:
        _spawn(p)
        out.append(f"plan {p.id}: by rule: the check of {', '.join(runs)} runs")
    return out


def _plan(cfg, p, wait=0.0, own=False, ts=None):
    """Every step of `p` that may close, or must open again. `ts`: all tasks, when the caller has them. -> lines."""
    from . import next_step, orch_owner, orch_person
    if p.data.get("mode") != "plan" or p.status() in tasks.FINAL or not ledger_here(p) or not orch_person.mine(p):
        return []
    until = time.time() + wait
    while True:
        if not _todo(p, ts) or orch_owner.orphaned(p, time.time(), orch_owner.boot_ts(), cfg)[0]:
            return []
        with next_step._rule_lock([p]) as mine:
            if mine:                        # asked again: a pause or Stop all may have begun while this waited
                return [] if _held(cfg) else _steps(cfg, p, own, ts)
        if time.time() >= until:
            return []
        time.sleep(0.1)


def sweep(cfg):
    """`tick`: tasks whose tie was cut off, then every open plan. -> lines."""
    if _held(cfg):
        return []
    out, ts = [], tasks.all_tasks()
    for t in ts:
        d = t.data
        work = (lambda t=t: [x.strip() for x in tie_new(cfg, t)]) if d.get("step_wanted") else \
            (lambda t=t: _plan(cfg, t, ts=ts)) if d.get("mode") == "plan" and (d.get("links") or d.get(DUE)) else None
        if work is None or time.time() - float(d.get("created_ts") or 0) < 5 and d.get("step_wanted"):      # `task new` is at it
            continue
        try:
            with watch_round.anew():
                out += work()
        except Exception as e:  # noqa: BLE001 - one plan's trouble never stops the tick
            out.append(f"by rule: the steps of {t.id} were not looked at: {' '.join(str(e).split())[:200]}")
    return out


def finished(cfg, t):
    """The task `t` was just finished or abandoned: its plan's steps. Never raises: the task is finished all the same. -> lines."""
    try:
        pid = t.data.get("plan")
        if not pid or _held(cfg):
            return []
        with watch_round.anew():
            return _plan(cfg, tasks.Task(config.tasks_dir() / pid), wait=WAIT)
    except Exception as e:  # noqa: BLE001
        return [f"the steps of its plan were not looked at ({' '.join(str(e).split())[:200]}): the next tick does it"]


def items(ts, now=None):
    """Board items: what the rule could not close, once each (its signal)."""
    now, out = now or time.time(), []
    for p in ts:
        d = p.data
        out += [i] if d.get("mode") == "plan" and (i := plan_own.item(p, now, SAID_FOR)) else []
        for step in d.get(KEY) or () if d.get("mode") == "plan" and isinstance(d.get(KEY), dict) else ():
            r = _record(d, step)
            if r.get("state") in ("red", "failed", "away", "unmerged") and r.get("text") and now - float(r.get("ts") or 0) < SAID_FOR:
                out.append({"id": p.id, "status": "auto", "waits_for_finish": False, "attention": f"by rule: {r['text']}",
                            "signals": [f"auto:step:{p.id}:{step}:{int(r['ts'])}"]})
    return out


# --- the process for a check ------------------------------------------------------------------------------------------------------
def _spawn(p):
    """`python -m ccbridge.plan_rule <plan>`, detached: no round and no merge queue waits for a step's check."""
    from . import mergeq, termlaunch, traceon
    drop = set(termlaunch.SESSION_MARKERS + termlaunch.API_KEYS + ledgerio.PANE_VARS + mergeq.GUARDED)
    env = dict({k: v for k, v in traceon.clean(os.environ).items() if k not in drop}, CCBRIDGE_HOME=str(config.home()))
    env["PYTHONPATH"] = os.pathsep.join(x for x in (str(config.repo_root()), env.get("PYTHONPATH")) if x)
    with open(p.p("step-checks.log"), "ab") as log:
        child = subprocess.Popen([sys.executable, "-m", "ccbridge.plan_rule", p.id], cwd=str(config.home()), stdin=subprocess.DEVNULL, stdout=log,
                                 stderr=log, env=env, start_new_session=True)
    threading.Thread(target=child.wait, daemon=True).start()        # not waited for here; no zombie under a process that lives long


def main(argv=None):
    refuse_inside_worker()
    ref, = sys.argv[1:] if argv is None else argv
    p, cfg = tasks.resolve(ref), config.load()
    lines = [] if _held(cfg) else _plan(cfg, p, wait=60, own=True)
    print(json.dumps({"at": jobs.now_iso(), "lines": lines}, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
