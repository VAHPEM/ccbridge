# -*- coding: utf-8 -*-
"""REQ-16's automatic fix round, run by every Factory `tick` (so by every pane's `watch` round), only for repos whose
config `auto_round` is true, or whose WORKFLOW.md has it on (off by default). Two mechanical steps the orchestrator would otherwise type:

(i)  a review task (`review new`: task.json `review_of`) that ended with every problem settled and nothing waiting
     (no question, candidate, proposal) -> `orchestrator.review_apply` for its implementer (B2's code: demos,
     problems with fail-first verifies, `## Round N`, continue, the review finished --no-commit; idempotent per
     finding). Only when the implementer itself could be continued automatically: not `held_back`, its ledger quiet
     (else left to the orchestrator, unclaimed). Claimed once per review task (`auto_review`).
(ii) an implementer whose last job ended needing the orchestrator (job `needs_human` / `ended`; not a stall, the usage
     limit, a failure, a stop or a lost race) and whose only next step is `continue`: no open question, no pending
     candidate, no proposed problem, no `needs_ve`, no error; not held, a plan or a `--req` task; workable problems
     left; a mechanical op (`orch_trigger.TRIGGERS`) logged since the job ended and the last decision at least
     `auto_round_grace` seconds old (the orchestrator may be between two ops) -> `orchestrator.continue_task`.
     Claimed once per job end (`auto_continue` = the job id).

Each claim is taken under the task's task.json flock (`orch_reqclose._claim`'s pattern): two ticks of two panes and
a manual `review apply` / `task continue` give one result (LESSONS "Automatic actions race with manual ones"). The
round starts nothing while a live job waits for the usage limit (as tick's queue), and never accepts or rejects a
candidate (REQ-16 C4: the orchestrator's own verify stays; the one exception, only with `next_step=all`: `review_steps.settle`). Every action is a `tick` line and a `watch` line `<task>: auto: ...` (signal `auto:<kind>:<id>`); its continue is logged `mode=auto`
in decisions.md (`orch_trigger`)."""
import os
import time

from . import accountlimit, orch_trigger, review_check, review_steps, tasks
from .orch_base import WORKER_OPEN, OrchestratorError, ledger_state
from .orch_board import STALL_WHYS

REVIEW_CLAIM = "auto_review"        # review task.json: {"pid", "ts", "impl", "result"}
CONTINUE_CLAIM = orch_trigger.CLAIM  # implementer task.json: {"job", "pid", "ts", "result"}; a manual continue sets it too
RECHECK = 60        # s: a job end / review found not ready asks the ledger again only after this (a watch ticks often)
_LATER = {}         # (task id, job id, trigger epoch) -> when the ledger said "not yet" (this process)
STOP_WHYS = ("usage_limit",) + STALL_WHYS     # a stall is the lighthouse's moment, the usage limit waits for its reset


def _settled(problems):
    """Every problem done or abandoned, at least one done (a candidate or a proposal is not settled)."""
    return bool(problems) and all(p["status"] in ("done", "abandoned") for p in problems) \
        and any(p["status"] == "done" for p in problems)

def auto_round(cfg, window=True):
    """One automatic round. -> (tick lines, watch items)."""
    from . import stopall
    if stopall.stopped():       # Stop all: none
        return [], []
    ts, on = [t for t in tasks.all_tasks() if t.data.get("mode") != "plan" and t.status() not in tasks.FINAL], {}
    for t in ts:                # each repository is asked once: config, WORKFLOW.md
        repo = t.data.get("repo")
        on[repo] = on[repo] if repo in on else orch_trigger.repo_on(cfg, t)
    if not (ts := [t for t in ts if on[t.data.get("repo")]]):
        return [], []
    from . import orch_board, orch_person        # late, looked up at call time (tests patch orch_board.usage_waits)
    waits, lines, items = orch_board.usage_waits(cfg), [], []
    if waits and not accountlimit.second():       # a live job waits for the usage limit: start none, as tick's queue
        return [], []
    for t in ts:
        if accountlimit.behind(waits, t.data.get("repo")):
            continue
        try:
            if not orch_person.mine(t):
                continue
            got = _review(cfg, t, window) if t.data.get("review_of") and t.status() == "review" \
                else _continue(cfg, t, window)
        except Exception as e:  # noqa: BLE001 - one task's trouble never stops the tick: a watch line once, no tick line
            items.append({"id": t.id, "status": "auto", "waits_for_finish": False, "signals": [f"auto:error:{t.id}"],
                          "attention": f"auto: skipped {t.id}: {' '.join(str(e).split())[:200]}"})
            continue
        if got:
            tid, line, sig = got
            lines.append(line)
            items.append({"id": tid, "status": "auto", "waits_for_finish": False, "attention": line, "signals": [sig]})
    return lines, items


def rounds(cfg, window=True):
    """Every automatic step of a tick: the short path's second try (`small_path`, no config switch), then `auto_round`."""
    from . import small_path
    first, second = small_path.fallback(cfg, window), auto_round(cfg, window)
    return first[0] + second[0], first[1] + second[1]


def _quiet(s):
    """The ledger has nothing waiting for the orchestrator: no question, candidate or proposal."""
    return not (s.get("questions") or s.get("pending") or s.get("proposed")
                or any(p["status"] == "proposed" for p in s.get("problems") or ()))


def _claim(t, key, value):
    """Set task.json `key` once, under its flock. -> True when this process took it."""
    got = []

    def change(d):
        cur = d.get(key)
        if isinstance(cur, dict) and (cur.get("job") == value.get("job") if "job" in value else True) \
                and not orch_trigger.void(cur):
            return
        d[key] = dict(value, pid=os.getpid(), ts=time.time())
        got.append(1)
    t.update(change)
    return bool(got)


def _result(t, key, text):
    def change(d):
        if isinstance(d.get(key), dict) and d[key].get("pid") == os.getpid():
            d[key] = dict(d[key], result=text[:300])
    t.update(change)


# --- (i) a settled review is applied -----------------------------------------------------------------------------
def _review(cfg, rev, window):
    if rev.data.get(REVIEW_CLAIM):
        return None
    impl = tasks.resolve(rev.data["review_of"])
    if impl.status() in tasks.FINAL:
        return None
    dest = str(impl.p("reviews") / rev.id)
    src = dest if os.path.isfile(os.path.join(dest, "findings.json")) else os.path.join(rev.data.get("workdir") or "",
                                                                                        "review")
    if review_check.check(src)[1]:      # no folder keeping the contract (yet): the orchestrator's board item says so
        return None
    j = rev.last_job
    if _later((rev.id, j.id if j else None, None)) or held_back(impl):
        return None
    s = ledger_state(cfg, rev)
    waits = ledger_state(cfg, impl)     # its steps without a check command wait for this very review
    if not (_settled(s.get("problems") or []) and _quiet(s)) \
            or not _quiet(waits if cfg.get("next_step") == "off" else review_steps.without(waits)):
        return _later((rev.id, j.id if j else None, None), mark=True)     # the implementer waits: left to the orchestrator
    if not _claim(rev, REVIEW_CLAIM, {"impl": impl.id}) or rev.status() != "review":
        return None
    from . import orchestrator      # late: the facade imports this module's importers; tests patch orchestrator.X
    try:
        with orch_trigger.auto_mode():
            out = orchestrator.review_apply(cfg, impl, rev, window=window)
        got = ((tasks.resolve(impl.id).data.get("reviews") or {}).get(rev.id) or {}).get("findings") or {}
        lost = [fid for fid, res in got.items() if str(res).startswith("not reproduced")]
        open_ = [fid for fid, res in got.items() if str(res).startswith("undecided")]
        line = f"auto: applied review {rev.id} to {impl.id}: " + "; ".join(
            ([f"{', '.join(lost)} not reproduced, no problem made of it: is the demo or the finding wrong?"] if lost else [])
            + ([f"{', '.join(open_)} undecided, yours: apply again or --skip"] if open_ else []) + out[-2:])
    except OrchestratorError as e:      # OperationFailed included: its text names the next step
        line = f"auto: review apply {impl.id} --review {rev.id} did not finish: {' '.join(str(e).split())[-300:]}"
    except Exception as e:  # noqa: BLE001 - the claim says what happened, then auto_round's watch line
        _result(rev, REVIEW_CLAIM, f"auto: review apply failed: {' '.join(str(e).split())[:250]}")
        raise
    _result(rev, REVIEW_CLAIM, line)
    return impl.id, line, f"auto:review:{rev.id}"


# --- (ii) an implementer whose only next step is continue --------------------------------------------------------
def held_back(t):
    """True when no automatic action may start `t` (routes (i) and (ii)): it waits for Ve, is a `--req` task, held,
    a race's loser, in error, or its last job ended on a stall / the usage limit. Its ledger (question, candidate,
    proposal) is asked separately (`_quiet`)."""
    d, j = t.data, t.last_job
    if d.get("needs_ve") or d.get("req") or d.get("race_lost_to") or d.get("status") == tasks.HELD \
            or d.get("finish_error") or d.get("error"):
        return True
    why = ((j.result or {}).get("why") or "") if j else ""
    return any(why.endswith(w) for w in STOP_WHYS)


def continue_ready(cfg, t, now=None):
    """-> (job, trigger op, its epoch) when `t` may be continued automatically now, else None."""
    d, j = t.data, t.last_job
    if t.status() != "needs_orchestrator" or j is None or j.meta.get("kind") != "beacon" or held_back(t) \
            or j.status() not in ("needs_human", "ended"):
        return None
    c = d.get(CONTINUE_CLAIM) or {}
    if c.get("job") == j.id and not orch_trigger.void(c):     # this job end was handled once already
        return None
    ended = orch_trigger.job_end(t)
    op, ts = orch_trigger.trigger(t, ended)
    if not op or ended is None:
        return None
    now = time.time() if now is None else now
    if now - (orch_trigger.last_decision(t, ended) or ts) < float(cfg.get("auto_round_grace", 120)):
        return None
    if _later((t.id, j.id, ts), now):
        return None
    s = ledger_state(cfg, t)
    if not _quiet(s) or not any(p["status"] in WORKER_OPEN for p in s.get("problems") or ()):
        return _later((t.id, j.id, ts), now, mark=True)
    return j, op, ts


def _later(key, now=None, mark=False):
    """`mark`: the ledger said "not yet" for `key` now (-> None). Else: True while that is under RECHECK s old."""
    now = time.time() if now is None else now
    if mark:
        _LATER[key] = now
        return None
    return now - _LATER.get(key, -RECHECK) < RECHECK


def _continue(cfg, t, window):
    ready = continue_ready(cfg, t)
    if not ready:
        return None
    j, op, ts = ready
    if not _claim(t, CONTINUE_CLAIM, {"job": j.id}):
        return None
    if t.last_job.id != j.id or t.status() != "needs_orchestrator":     # a manual continue got there first
        return None
    from . import orchestrator
    try:
        with orch_trigger.auto_mode():
            job, out = orchestrator.continue_task(t, cfg, window=window)
        line = (f"auto: continued {t.id} (trigger {op}, {int(time.time() - ts)} s ago)"
                + (f": job {job.id}" if job else ": " + "; ".join(out)[:200]))
    except OrchestratorError as e:
        line = f"auto: could not continue {t.id}: {' '.join(str(e).split())[:300]}"
    except Exception as e:  # noqa: BLE001 - as in _review: the claim records it, never retried by itself
        _result(t, CONTINUE_CLAIM, f"auto: continue failed: {' '.join(str(e).split())[:250]}")
        raise
    _result(t, CONTINUE_CLAIM, line)
    return t.id, line, f"auto:continue:{j.id}"

