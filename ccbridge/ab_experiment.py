# -*- coding: utf-8 -*-
"""The A/B experiments (docs/ab-experiment.md): config `ab_experiment` (the first) and the list `ab_experiments`, OFF
by default. `orch_tasks.create_task` gives each eligible new task an arm of every enabled experiment by permuted-block
randomisation, applies it (the task's `model` / `sets`) and records it in task.json: `ab` (the first assignment),
`ab_all` (every assignment) and `features` (read by agent-usage-coach: a fixed contract).

The block state of an experiment is `<CCBRIDGE_HOME>/ab/<name>.json`; every draw is a read-modify-write under
`<name>.lock` (an innermost lock, `jobs.locked`), so panes creating tasks at once draw from one block, and a draw in one
experiment never touches another's state."""
import os
import random
import time

from . import config, jobs, jobtokens, tasks

ROTATION_KEY = "max_session_context_tokens"
# printed by `task new` (when it drew an arm) and `ab status`: the only place orchestrators are told
HINT = ("independent reviews, security reviews, research, docs and REQ work do not belong in the experiment: "
        "create them with `task new --no-ab`")


def settings(cfg):
    return cfg.get("ab_experiment") or {}


def experiments(cfg):
    """Every configured experiment in config order: `ab_experiment` first, then `ab_experiments`."""
    return [settings(cfg)] + list(cfg.get("ab_experiments") or [])


def find(cfg, name=None):
    """The experiment called `name` (None: the first, `ab_experiment`), else None."""
    every = experiments(cfg)
    return every[0] if name is None else next((ab for ab in every if ab.get("name") == name), None)


def _keys(sets):
    return {str(kv).partition("=")[0].strip() for kv in sets or ()}


def eligible(cfg, model="", sets=(), req=None, after=None, extra=None, no_ab=False):
    """The enabled experiments, in config order, that a task may join: new implementation work whose orchestrator
    chose neither the model nor anything the experiment's arms set (its `repos` filter: `in_repos`). `model` / `sets`:
    as given by the caller, before any default. `extra`: a race sibling's or a token-audit follow-up's fields."""
    if no_ab or model or req or after or extra:
        return []
    out = []
    for ab in experiments(cfg):
        ours = {ROTATION_KEY}.union(*(_keys(a.get("sets")) for a in ab["arms"].values()))
        if ab.get("enabled") and not ours & _keys(sets):
            out.append(ab)
    return out


def in_repos(ab, repo):
    """Whether the experiment takes a task of `repo` (a path): `repos` absent or empty = every repo."""
    names = ab.get("repos") or []
    return not names or os.path.basename(os.path.normpath(str(repo))) in names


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


def assign(exps, model, sets):
    """Draw an arm of each experiment in `exps` (from `eligible`, filtered by `in_repos`) and apply it -> (model, sets,
    `ab_all`: one {experiment, arm, assigned, applied, features} per experiment). `config.check_abs` made sure no two
    enabled experiments set the same thing, so no arm undoes another's."""
    sets, out = list(sets or ()), []
    for ab in exps:
        arm = draw(ab)
        what = ab["arms"][arm]
        applied = {k: what[k] for k in ("model", "sets") if what.get(k)}
        model = applied.get("model") or model
        sets += list(applied.get("sets") or ())
        out.append({"experiment": ab["name"], "arm": arm,
                    "assigned": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "applied": applied,
                    "features": sorted(set(what.get("features") or ()))})
    return model, sets, out


def fields(ab_all):
    """task.json fields of a new task from its assignments: `ab` (the first, exactly as before `ab_all`: no
    `features`) only when there is one, `ab_all`, and `features` (the sorted union)."""
    first = {k: v for k, v in ab_all[0].items() if k != "features"} if ab_all else None
    return dict({"ab": first} if first else {}, ab_all=list(ab_all),
                features=sorted({f for a in ab_all for f in a.get("features") or ()}))


def assignments(d):
    """A task's assignments from its task.json data: `ab_all`, else (a task made before it) [`ab`]."""
    got = d.get("ab_all")
    if isinstance(got, list):
        return [a for a in got if isinstance(a, dict)]
    return [d["ab"]] if isinstance(d.get("ab"), dict) else []


def describe(applied):
    """What an arm (or an assignment's `applied`, given its `features`) changes, in words."""
    parts = ([f"model {applied['model']}"] if applied.get("model") else []) + list(applied.get("sets") or ())
    parts += [f"features {', '.join(applied['features'])}"] if applied.get("features") else []
    return ", ".join(parts) or "nothing changed"


def line(ab):
    """`task new` / `task show`: one line naming a task's arm in one experiment ("" without one)."""
    if not isinstance(ab, dict) or not ab.get("arm"):
        return ""
    what = dict(ab.get("applied") or {}, features=ab.get("features") or [])
    return f"A/B {ab.get('experiment')}: arm {ab['arm']} ({describe(what)})"


def lines(d):
    """`task show`: one line per experiment the task is in (task.json data `d`)."""
    return [x for x in (line(a) for a in assignments(d)) if x]


def counts(cfg, ab=None):
    """{arm: [assigned, finished, never ran]} of experiment `ab` (None: `ab_experiment`) from the task.json files.
    Finished = done or abandoned after at least one worker session; without one (its start failed) it is `never ran`,
    which the analyzer leaves out too. An arm no longer configured is still listed."""
    ab = ab or settings(cfg)
    out = {arm: [0, 0, 0] for arm in ab["arms"]}
    for t in tasks.all_tasks():
        d = t.data
        for got in assignments(d):
            if got.get("experiment") != ab["name"] or not isinstance(got.get("arm"), str):
                continue
            n = out.setdefault(got["arm"], [0, 0, 0])
            n[0] += 1
            if d.get("status") in tasks.FINAL:
                n[1 if jobtokens.session_names(d.get("beacon_run")) else 2] += 1
            break                                       # one arm per experiment and task
    return out
