# -*- coding: utf-8 -*-
"""Which model builds a task (docs/design/STORE.md 2.1, table `routes`; step 5b): one row per choice, only with config `store` on.

- **The choice** is written before a job starts, in the transaction that saves the task (`first`) or changes its model (`again`): the model,
  who chose (`rule`: the config's default, an A/B arm, the short path; `ve`: a person's own shell; `orchestrator`) and why (`model_why`, `model_table`), and what the
  choice was made from (`doc`). No model named: `default`, Claude Code's own.
- **`used`** when the job's runner is up (`started`): the model the job was started with.
- **The rest** when the task ends (`end`) or the next choice is made. `passed`: true for a task that is done; false when a proposal of this
  attempt was refused, or the short path's check failed; else NULL (given up for another reason, never started). `first_try`: no proposal was
  refused. `rounds`: the most verdicts one problem needed. Tokens, cost and time are those of this attempt's jobs.

Only the trusted side writes: all goes through `store_tasks.transaction`, which refuses a worker."""
import json
import os

from . import jobs, jobtokens, tasks                 # `store_tasks` in the functions: `orch_tasks` loads this one with store=off too
from . import store_door_client

DEFAULT = "default"


def _model(d):
    return d.get("model") or DEFAULT


def _choice(d, asked, actor_is_person):
    """(chosen_by, reason) of a new task's model. `asked`: what `--model` said."""
    arm = next((a for a in d.get("ab_all") or [] if (a.get("applied") or {}).get("model")), None)
    if arm:
        return "rule", d.get("model_why") or f"A/B experiment {arm.get('experiment')}: arm {arm.get('arm')}"
    why = (d.get("small") or {}).get("model_why")
    if asked and why in (None, "--model"):
        return "ve" if actor_is_person else "orchestrator", d.get("model_why") or "--model"
    return "rule", d.get("model_why") or (f"the short path: {why}" if why else "the config's default" if d.get("model") else "nothing named one: Claude Code's own default")


def _features(d, checklist):
    """What is known of the work when the model is chosen."""
    return {"kind": "review" if d.get("review_of") else "eureka" if d.get("req") or d.get("after_req") else "task",
            "difficulty": "small" if d.get("small") else None,      # nobody has judged any other
            "problems": sum(1 for ln in checklist.splitlines() if ln.lstrip().startswith("- [ ]")), "holds": list(d.get("holds") or []),
            "jobs": len(d.get("jobs") or [])}                       # those before this attempt


def _insert(tx, row, d, checklist, by, why):
    from . import store_tasks
    tx.run("INSERT INTO routes (task_id, attempt, doc, chosen, chosen_by, reason, person) VALUES (%(t)s, (SELECT coalesce(max(attempt), 0) + 1 "
           "FROM routes WHERE task_id = %(t)s), %(d)s, %(m)s, %(b)s, %(r)s, %(p)s)",
           {"t": row["id"], "d": store_tasks.clean(_features(d, checklist)), "m": _model(d), "b": by, "r": store_tasks.line(why), "p": row["person"]})
    store_tasks.event(tx, row, "handover", f"{row['title']}: {_model(d)} ({why})", from_role="ve" if by == "ve" else "orchestrator",
                      to_role="reviewer" if row["kind"] == "review" else "builder", model=_model(d), trust="orchestrator")


def first(tx, row, d, checklist, asked):
    """For `store_tasks.save`: the choice a new task comes with. Not for a plan: it has no worker."""
    from . import store_tasks
    if d.get("mode") == "beacon":
        _insert(tx, row, d, checklist, *_choice(d, asked, tx._actor == store_tasks._now.who))


def again(t, model, rule=None, what=None, why="", failed=None):
    """`task continue --model`, and the short path's second try (`rule`: why): the model of the next jobs, and its row when it is another one.
    `what`: the open attempt's `facts`, from a caller that opens a transaction around this. `why`: the reason a person gave. `failed`: whether
    the open attempt failed; None: a `rule` says so."""
    if not tasks.on():
        t.update(model=model, model_why=rule or why)
        return
    from . import store_tasks
    what = facts(t) if what is None else what
    with store_tasks.transaction([t]) as tx:
        d = t.update(model=model, model_why=rule or why)
        row = store_tasks.locked_row(t)
        last = tx.one("SELECT chosen, ended FROM routes WHERE task_id = %(t)s ORDER BY attempt DESC LIMIT 1", {"t": t.id})
        if last and last["ended"] is None:
            if last["chosen"] == _model(d):
                return
            _close(tx, t.id, None, what, failed=bool(rule) if failed is None else failed)
        by = "rule" if rule else "ve" if tx._actor == store_tasks._now.who else "orchestrator"
        _insert(tx, row, d, t.read("checklist.md"), by, rule or why or "task continue --model")


def started(t, job, change, **fields):
    """`Task.update` for a job whose runner is up; the open choice gets the model it was started with."""
    if not tasks.on():
        return t.update(change, **fields)
    from . import store_tasks
    with store_tasks.transaction([t]) as tx:
        tx.run("UPDATE routes SET used = %(m)s WHERE task_id = %(t)s AND ended IS NULL", {"m": _model(job.meta), "t": t.id})
        return t.update(change, **fields)


# --- how it went ---------------------------------------------------------------------------------------------------------
def facts(t):
    """What the files of the open attempt say, read before a transaction opens. {} when there is none, or they cannot be read: numbers for a
    statistic never stand in the way of a finish."""
    open_ = open_attempt(t.id)
    if not open_:
        return {}
    d, out = t.data, {}
    try:
        mine = [j for jid in (d.get("jobs") or [])[open_[0]["jobs"] or 0:] for j in t.jobs if j.id == jid]
        used = None
        for j in mine:
            used = jobtokens.add(used, jobtokens.of_job(j))
        out = {"tokens": used and used["total"], "cost_usd": used and used["usd"],
               "work_ms": sum(int(1000 * _seconds(j.meta)) for j in mine) if mine else None}
        out.update(_verdicts(d.get("beacon_run"), open_[0]["at"]))
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        pass
    return out


def open_attempt(tid):
    from . import store_tasks
    return store_tasks.rows("SELECT extract(epoch FROM at)::float8 AS at, (doc ->> 'jobs')::int AS jobs FROM routes WHERE task_id = %(t)s AND ended IS NULL",
                            {"t": tid})


def _seconds(m):
    at, end = m.get("started_ts"), m.get("ended_ts")
    return max(0.0, end - at) if isinstance(at, (int, float)) and isinstance(end, (int, float)) else 0.0


def _verdicts(run, since):
    """{"rounds", "refused"} from the events of the run's graph.json, those after `since`."""
    try:
        with open(os.path.join(run or "", "graph.json"), encoding="utf-8") as f:
            events = json.load(f)["events"]
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    said = [e for e in events if isinstance(e, dict) and e.get("op") == "verify" and e.get("verdict") in ("accepted", "rejected")
            and isinstance(e.get("ts"), (int, float)) and e["ts"] >= since]
    per = {}
    for e in said:
        per[e.get("node")] = per.get(e.get("node"), 0) + 1
    return {"rounds": max(per.values()) if per else None, "refused": any(e["verdict"] == "rejected" for e in said)}


def _close(tx, tid, passed, what, failed=False):
    """The open attempt ends. `passed`: True for a task that is done."""
    refused = what.get("refused")
    tx.run("UPDATE routes SET ended = now(), passed = v.passed, first_try = CASE WHEN v.passed THEN NOT %(refused)s::boolean WHEN NOT v.passed THEN false END, "
           "rounds = %(rounds)s, tokens = %(tokens)s, cost_usd = %(cost_usd)s, work_ms = %(work_ms)s "
           "FROM (SELECT CASE WHEN used IS NULL THEN NULL ELSE %(passed)s::boolean END AS passed FROM routes WHERE task_id = %(t)s AND ended IS NULL) v "
           "WHERE task_id = %(t)s AND ended IS NULL",
           {"t": tid, "refused": refused, "passed": passed if passed else False if failed or refused else None,
            **{k: what.get(k) for k in ("rounds", "tokens", "cost_usd", "work_ms")}})


def end(tx, tid, state, what):
    """For `store_tasks`: the task is `state` now."""
    _close(tx, tid, True if state == "done" else None, what)


store_door_client.wrap(globals())
