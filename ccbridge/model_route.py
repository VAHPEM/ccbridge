# -*- coding: utf-8 -*-
"""What a task may get opus for (`--opus-for`, the closed list `model_table.OPUS_FOR`), and when it gets opus by itself.

- **`checked`** (`task new`, `task continue`): any model that is not of the family local, haiku or sonnet needs an entry; the free text
  stays as the note behind it (`model_why` = "<entry>: <note>"). `risk-path`: the note names a path on a risk path of the
  repository. `failed-rounds`: only when `failed` counts them.
- **`failed`**: a problem that is open now and failed `FAILED_ROUNDS` times on sonnet: its candidate was rejected, or a job ended
  with it open. Counted since the task's jobs run on sonnet without a break. A job that was stopped, lost, crashed, waits for a
  person or ended at a usage limit is no failed round.
- **`escalated`**: the change to opus that `task continue` makes then, logged in decisions.md by `localmodel.set_model`; `by_itself`:
  the same for a continue that no command started (automatic rounds, the merge queue, recovery)."""
import json
import os
import re

from . import accountended, model_table, orch_trigger

CHEAP = ("local", "haiku", "sonnet")
# The headings of decisions.md that say a problem began: `orch_problems` (by hand, also half done; accepted), `next_back._booked` (by rule).
BEGAN = r"(?:(?:by rule: )?problem add(?: \(partial\))?|accept problem) "


def needs_entry(model):
    return bool(model) and model_table.family(model) not in CHEAP


def open_model(args):
    """`task new` names opus without an entry: refused, unless an A/B experiment on the model takes the task."""
    return needs_entry(args.model) and getattr(args, "opus_for", None) is None and not getattr(args, "small", False) \
        and getattr(args, "kind", None) != "review"


def checked(cfg, args, repo, why, t=None):
    """-> the reason to store, or a refusal with the table. `t`: the task that goes on."""
    entry, model = getattr(args, "opus_for", None), args.model
    if not needs_entry(model):
        if entry is not None:
            model_table.refuse("--opus-for goes only with --model opus; nothing was changed")
        return why
    if entry not in model_table.OPUS_FOR:
        said = "--opus-for is missing" if entry is None else f"--opus-for {entry}: not on the list"
        model_table.refuse(f"{said}: --model {model} needs an entry of the closed list, any other task runs on sonnet; nothing was changed")
    if entry == "risk-path" and not _names_risk(cfg, repo, why):
        model_table.refuse("--opus-for risk-path: --model-why names no file on a risk path of the repository; nothing was changed")
    if entry == "failed-rounds" and not (t and failed(t)):
        model_table.refuse("--opus-for failed-rounds: no problem of this task failed twice on sonnet; nothing was changed")
    return f"{entry}: {why}" if why else entry


def _names_risk(cfg, repo, why):
    from . import merge_rule
    return bool(merge_rule.risky(cfg, model_table.top(repo), [w.strip("`'\"(),;:").rstrip(".") for w in why.split()]))


def graph(t):
    """(nodes, events) of the run's graph.json; empty when it cannot be read."""
    try:
        with open(os.path.join(t.data.get("beacon_run") or "", "graph.json"), encoding="utf-8") as f:
            g = json.load(f)
        return g.get("nodes") or [], g.get("events") or []
    except (OSError, ValueError, AttributeError):
        return [], []


def _ts(v):
    return float(v) if isinstance(v, (int, float)) else 0.0


def failed(t):
    """-> "P1: its candidate was rejected 2 times on sonnet", or "" (module doc)."""
    from .orch_base import WORKER_OPEN
    mine = []
    for j in reversed(t.jobs):
        if model_table.family(j.meta.get("model")) != "sonnet":
            break
        mine.append(j)
    if not mine or t.data.get("review_of"):
        return ""
    since = _ts(mine[-1].meta.get("started_ts"))
    nodes, events = graph(t)
    said = [e for e in events if isinstance(e, dict) and e.get("op") == "verify"]
    book = [(ts, head.strip()) for ts, head in orch_trigger.entries(t) if ts >= int(since)]
    ends = [_ts(j.meta.get("ended_ts")) for j in mine if j.status() == "ended" and not _limit(j)]
    for n in nodes:
        pid = str(n.get("id")) if isinstance(n, dict) else ""
        if not re.fullmatch(r"P\d+", pid) or n.get("status") not in WORKER_OPEN:
            continue
        of = [e for e in said if e.get("node") == pid]
        no = max(sum(1 for e in of if e.get("verdict") == "rejected" and _ts(e.get("ts")) >= since),
                 sum(1 for _, head in book if head == f"reject {pid}"))
        if no >= model_table.FAILED_ROUNDS:
            return f"{pid}: its candidate was rejected {no} times on sonnet"
        born = max([ts for ts, head in book if re.match(rf"{BEGAN}{pid}\b", head)], default=0.0)
        left = [at for at in ends if at >= born and not _accepted(of, at)]
        if len(left) >= model_table.FAILED_ROUNDS:
            return f"{pid}: {len(left)} jobs on sonnet ended with it open"
    return ""


def _limit(job):
    """Did a usage limit or the API budget end the job, not the work?"""
    r = job.result or {}
    return r.get("why") == accountended.WHY or bool(r.get("api_ceiling") or r.get("api_refused"))


def _accepted(verdicts, at):
    """Was the last verdict before `at` an acceptance (the problem was reopened later)?"""
    past = [e for e in verdicts if _ts(e.get("ts")) <= at]
    return bool(past) and max(past, key=lambda e: _ts(e.get("ts"))).get("verdict") == "accepted"


def escalated(t):
    """The reason to take opus now, or ""."""
    if model_table.family(t.data.get("model")) != "sonnet":
        return ""
    why = failed(t)
    return f"failed-rounds: {why}; ccbridge took opus by itself" if why else ""


def by_itself(t, cfg):
    """`continue_task` without a change of its own: the escalation, logged in decisions.md. A task that cannot take opus
    (its billing) goes on as it is, with a note."""
    from . import localmodel
    from .orch_base import OrchestratorError
    rule = escalated(t)
    if not rule:
        return
    try:
        localmodel.change(t, cfg, "opus", rule=rule)()
    except (OrchestratorError, ValueError) as e:        # `billing.Refused` is a ValueError
        t.note(f"model: stays {t.data.get('model')}, opus was refused: {e}")
