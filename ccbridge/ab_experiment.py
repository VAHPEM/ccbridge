# -*- coding: utf-8 -*-
"""The A/B experiment of goal G-4 (docs/ab-experiment.md): config `ab_experiment`, OFF by default. While it is on,
`orch_tasks.create_task` gives each eligible new task an arm by permuted-block randomisation, applies it (the task's
`model` / `sets`) and records it in task.json `ab` (read by agent-usage-coach: a fixed contract).

The block state is `<CCBRIDGE_HOME>/ab/<name>.json`; every draw is a read-modify-write under `<name>.lock` (an innermost
lock, `jobs.locked`), so panes creating tasks at once draw from one block."""
import random
import time

from . import config, jobs, jobtokens, tasks

ROTATION_KEY = "max_session_context_tokens"
# printed by `task new` (when it drew an arm) and `ab status`: the only place orchestrators are told
HINT = ("independent reviews, security reviews, research, docs and REQ work do not belong in the experiment: "
        "create them with `task new --no-ab`")


def settings(cfg):
    return cfg.get("ab_experiment") or {}


def _keys(sets):
    return {str(kv).partition("=")[0].strip() for kv in sets or ()}


def eligible(cfg, model="", sets=(), req=None, after=None, extra=None, no_ab=False):
    """New implementation work whose orchestrator chose neither the model nor anything an arm sets. `model` / `sets`:
    as given by the caller, before any default. `extra`: a race sibling's or a token-audit follow-up's fields."""
    ab = settings(cfg)
    if not ab.get("enabled") or no_ab or model or req or after or extra:
        return False
    ours = {ROTATION_KEY}.union(*(_keys(a.get("sets")) for a in ab["arms"].values()))
    return not ours & _keys(sets)


def draw(ab):
    """The next arm of the experiment. A block holds every arm equally often, in random order; a new one starts when
    it is used up, or when the arms or the block size changed since it was made."""
    d = config.home() / "ab"
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    path, arms = d / f"{ab['name']}.json", sorted(ab["arms"])
    plan = {"experiment": ab["name"], "arms": arms, "block_size": ab["block_size"]}
    with jobs.locked(d / f"{ab['name']}.lock"):
        st = jobs.read_json(path, {})
        st = st if isinstance(st, dict) else {}
        left = st.get("remaining")
        if any(st.get(k) != v for k, v in plan.items()) or not isinstance(left, list) or any(a not in arms for a in left):
            left = []
        if not left:
            left = arms * (ab["block_size"] // len(arms))
            random.SystemRandom().shuffle(left)
        arm = left.pop(0)
        jobs.write_json(path, dict(plan, remaining=left))
    return arm


def assign(cfg, model, sets):
    """Draw an arm for an eligible task and apply it -> (model, sets, the task.json `ab` object)."""
    ab = settings(cfg)
    arm = draw(ab)
    what = ab["arms"][arm]
    applied = {k: what[k] for k in ("model", "sets") if what.get(k)}
    return (applied.get("model") or model, list(sets or ()) + list(applied.get("sets") or ()),
            {"experiment": ab["name"], "arm": arm, "assigned": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
             "applied": applied})


def describe(applied):
    parts = ([f"model {applied['model']}"] if applied.get("model") else []) + list(applied.get("sets") or ())
    return ", ".join(parts) or "nothing changed"


def line(ab):
    """`task new` / `task show`: one line naming a task's arm ("" without one)."""
    if not isinstance(ab, dict) or not ab.get("arm"):
        return ""
    return f"A/B {ab.get('experiment')}: arm {ab['arm']} ({describe(ab.get('applied') or {})})"


def counts(cfg):
    """{arm: [assigned, finished, never ran]} of the configured experiment from the task.json files. Finished = done
    or abandoned after at least one worker session; without one (its start failed) it is `never ran`, which the
    analyzer leaves out too. An arm no longer configured is still listed."""
    ab = settings(cfg)
    out = {arm: [0, 0, 0] for arm in ab["arms"]}
    for t in tasks.all_tasks():
        d = t.data
        got = d.get("ab")
        if isinstance(got, dict) and got.get("experiment") == ab["name"] and isinstance(got.get("arm"), str):
            n = out.setdefault(got["arm"], [0, 0, 0])
            n[0] += 1
            if d.get("status") in tasks.FINAL:
                n[1 if jobtokens.session_names(d.get("beacon_run")) else 2] += 1
    return out
