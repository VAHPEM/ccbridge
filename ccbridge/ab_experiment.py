# -*- coding: utf-8 -*-
"""The A/B experiments (docs/ab-experiment.md): config `ab_experiment` (the first) and the list `ab_experiments`, OFF
by default. `orch_tasks.create_task` gives each eligible new task an arm of every enabled experiment by permuted-block
randomisation, applies it (the task's `model` / `sets`) and records it in task.json: `ab` (the first assignment),
`ab_all` (every assignment) and `features` (read by agent-usage-coach: a fixed contract).

The block state of an experiment is `<CCBRIDGE_HOME>/ab/<name>.json`; every draw is a read-modify-write under
`<name>.lock` (an innermost lock, `jobs.locked`; config `store` on: the document `ab.<name>`, its row's lock), so panes creating tasks at once draw from one block, and a draw in one
experiment never touches another's state."""
import os
import random
import time

from . import config, jobkill, jobs, jobtokens, repoid, tasks

ROTATION_KEY = "max_session_context_tokens"
BUILDS = ("build", "fix")           # the kinds an experiment on the model takes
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


def sets_model(ab):
    """One of its arms at least sets the model."""
    return any(a.get("model") for a in ab["arms"].values())


def eligible(cfg, model="", sets=(), req=None, after=None, extra=None, no_ab=False, kind=None, open_model=False):
    """The enabled experiments, in config order, that a task may join: new implementation work whose orchestrator
    chose nothing that the experiment's arms set: a named model keeps it out of one whose arms set the model, not of the
    others (its `repos` filter: `in_repos`). `model` / `sets`: as given by the caller, before any default. `extra`: a token-audit follow-up's fields.
    `kind`: a review joins none, and only `BUILDS` one that sets the model. `open_model`: `model` has no listed reason (`model_route`),
    so an arm may change it."""
    if no_ab or kind == "review" or req or after or set(extra or ()) - {"allow_passing", "hold_merge", "step_wanted", "step_none"}:    # marks every task may have
        return []
    out = []
    for ab in experiments(cfg):
        ours = {ROTATION_KEY}.union(*(_keys(a.get("sets")) for a in ab["arms"].values()))
        if ab.get("enabled") and not (sets_model(ab) and (model and not open_model or (kind or "build") not in BUILDS)) and not ours & _keys(sets):
            out.append(ab)
    return out


def in_repos(ab, repo):
    """Whether the experiment takes a task of `repo` (a path): `repos` absent or empty = every repo."""
    names = ab.get("repos") or []
    return not names or repoid.name(repo) in names or repoid.key(str(repo)) in names


def draw(ab):
    """The next arm of the experiment. A block holds every arm equally often, in random order; a new one starts when
    it is used up, or when the arms or the block size changed since it was made."""
    arms, got = sorted(ab["arms"]), []
    plan = {"experiment": ab["name"], "arms": arms, "block_size": ab["block_size"]}

    def take(st):
        st = st if isinstance(st, dict) else {}
        left = st.get("remaining")
        if any(st.get(k) != v for k, v in plan.items()) or not isinstance(left, list) or any(a not in arms for a in left):
            left = []
        if not left:
            left = arms * (ab["block_size"] // len(arms))
            random.SystemRandom().shuffle(left)
        got.append(left.pop(0))
        return dict(plan, remaining=left)
    if tasks.on():                              # with the task it is for: saved together or not at all
        from . import store_kv
        store_kv.change(f"ab.{ab['name']}", take)
        return got[-1]
    d = config.home() / "ab"
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = d / f"{ab['name']}.json"
    with jobs.locked(d / f"{ab['name']}.lock"):
        jobs.write_json(path, take(jobs.read_json(path, {})))
    return got[-1]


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


# --- A/B feature `advice` and `ccbridge advise` (G-9 P2, ~/.ccbridge/briefs/g9-p2-contract.md "ccbridge"): the coach
# runs through config.coach / config.coach_run; ccbridge never calls a model itself
ADVICE_TIMEOUT = 20         # seconds a task start waits for `pretask advise`
ADVICE_LIMIT = 4000         # characters of advice put into the worker prompt
SPLIT_TIMEOUT = 120         # seconds `ccbridge advise` waits for `pretask split`


def _coach_call(co, args, cwd, timeout, need_output=True):
    """-> (CompletedProcess, None) when the coach ran and exited 0 (with output if `need_output`), else (None, why in
    one line)."""
    what = " ".join(args[:2])
    t0 = time.monotonic()
    r = config.coach_run(co, args, cwd=cwd, timeout=timeout)
    if r is None:
        late = time.monotonic() - t0 >= timeout - 0.5
        return None, f"`{what}` timed out after {timeout} s" if late else f"`{what}` could not run"
    if r.returncode != 0:
        return None, config.coach_failed(what, r)
    if need_output and not (r.stdout or "").strip():
        return None, f"`{what}` printed nothing"
    return r, None


def pretask_advice(cfg, t, job, wd):
    """The coach's `pretask advise` for task `t`'s job `job` (working tree `wd`) when its A/B arm has feature
    `advice`, else "" without running the coach. A missing coach, a non-zero exit, a timeout or no output: "" (the
    prompt gets no section, the task still starts). With the feature, one `advice: ...` line goes to runner.log."""
    if "advice" not in (t.data.get("features") or []):
        return ""
    co = config.coach(cfg)
    if co["problem"]:
        jobkill.log(job, [f"advice: none, the coach is not usable: {co['problem']}"])
        return ""
    with t.as_file("spec.md") as spec, t.as_file("checklist.md") as checklist:
        args = ["pretask", "advise", "--repo", wd, "--spec", spec, "--checklist", checklist]
        r, why = _coach_call(co, args, wd if os.path.isdir(wd) else None, ADVICE_TIMEOUT)
    if r is None:
        jobkill.log(job, [f"advice: none, {why}"])
        return ""
    text = r.stdout.strip()
    if len(text) > ADVICE_LIMIT:
        text = text[:ADVICE_LIMIT].rsplit("\n", 1)[0] + f"\n… (cut at {ADVICE_LIMIT} characters)"
    jobkill.log(job, [f"advice: {len(text.splitlines())} lines from the coach's `pretask advise` in the prompt"])
    return text


def advise_split(cfg, plan, repo, as_json=False):
    """`ccbridge advise`: the coach's `pretask split --repo REPO --plan PLAN [--json]` -> (its stdout, None), or
    (None, why in one line) when the plan or repo is missing or the coach did not run cleanly."""
    plan, repo = os.path.abspath(os.path.expanduser(plan)), os.path.abspath(os.path.expanduser(repo))
    if not os.path.isfile(plan):
        return None, f"advise: no plan file {plan}"
    if not os.path.isdir(repo):
        return None, f"advise: no repo folder {repo}"
    co = config.coach(cfg)
    if co["problem"]:
        return None, f"advise: the coach is not usable: {co['problem']}"
    args = ["pretask", "split", "--repo", repo, "--plan", plan] + (["--json"] if as_json else [])
    r, why = _coach_call(co, args, repo, SPLIT_TIMEOUT, need_output=False)
    if r is None:
        return None, f"advise: {why}"
    return r.stdout or "", None
