# -*- coding: utf-8 -*-
"""REQs in the task lifecycle (docs/design/EUREKA.md "orch_reqtasks.py", "State machine" Task, "Watch event lines"):
`task new --req / --after / --base` (`on_create`, `link_task`), the start / finish refusals, the waiting tasks'
release, per-REQ budget usage, the experiment-mode beacon sets, and the watch / board items of REQs and goals.

Locks: nothing here takes an Eureka lock while it holds the start lock or task.lock. `start_refusal`
(under the start lock) and `release_waiting` only READ req.json (atomic files); `link_task` (req.lock) runs after
`create_task`'s task.lock writes; `release_waiting` takes task.lock with no Eureka lock held."""
import datetime
import os
import shutil
import time

from . import config, eureka_pane, eureka_store as store, jobs, orch_reqchain as chain, tasks, worktree
from .orch_base import OrchestratorError
from .orch_reqs import link_task  # noqa: F401 - a REQ's record; re-exported for orchestrator.py

SETTLED_EXTRA = ("inconclusive",)    # beacon's problem status on budget exhaustion: settled (not done) for finish
WAITING = "waiting_req"
NOPANE_AFTER = 300                   # s without an Eureka pane while a REQ is open -> req:nopane (Factory)
UNTAKEN_AFTER = 300                  # s submitted, its Eureka pane running (and not busy with a REQ) -> req:untaken
GOAL_FRESH = 86400                   # s: a locked goal is announced (goal:locked) for a day at most
BUDGET_KEYS = ("experiment_mode", "budget_sessions", "budget_usd", "budget_tokens")


def _req(ref):
    """-> (rid, req.json); OrchestratorError when unknown."""
    try:
        rid = store.resolve_req(ref)
        return rid, store.read_req(rid)
    except LookupError as e:
        raise OrchestratorError(f"unknown REQ {ref}: {e}")


def _rule_missing(r):
    return r.get("kind") == "experiment" and not r.get("rule_sha256")


# --- budgets -------------------------------------------------------------------------------------
def req_tasks(rid):
    return [t for t in tasks.all_tasks() if t.data.get("req") == rid]


def usage(req_id) -> dict:
    """{"sessions", "usd"} used by the REQ's `--req` tasks (`tasks.run_usage`)."""
    sessions, usd = 0, 0.0
    for t in req_tasks(req_id):
        s, u = tasks.run_usage(t)
        sessions, usd = sessions + s, usd + u
    return {"sessions": sessions, "usd": round(usd, 6)}


def remaining(req: dict) -> dict:
    b, u = req.get("budget") or {}, usage(req["id"])
    return {"sessions": max(0, int(b.get("sessions") or 0) - u["sessions"]),
            "usd": max(0.0, round(float(b.get("usd") or 0) - u["usd"], 6)), "used": u}


def exhausted(req: dict) -> bool:
    rem = remaining(req)
    return rem["sessions"] <= 0 or rem["usd"] <= 0


def _budget_text(req, rem=None):
    rem = rem or remaining(req)
    b, u = req.get("budget") or {}, rem["used"]
    return f"sessions {u['sessions']}/{b.get('sessions')} usd {u['usd']:.2f}/{float(b.get('usd') or 0):.2f}"


def req_sets(req: dict, sets=()) -> list:
    """`sets` plus beacon's experiment-mode run config: experiment_mode=true, budget_sessions / budget_usd =
    min(given, remaining), budget_tokens=0 (none). A given value of those keys only lowers the REQ's remaining."""
    rem = remaining(req)
    s, u = _caps(_given(sets), rem["sessions"], rem["usd"])
    return _strip(sets, BUDGET_KEYS) + ["experiment_mode=true", f"budget_sessions={s}", f"budget_usd={u}",
                                        "budget_tokens=0"]


def _given(sets) -> dict:
    """The user's --set values of beacon's budget keys (task.json `req_given`: the caps are recomputed per start)."""
    return {k.strip(): v.strip() for k, _, v in (str(kv).partition("=") for kv in sets or ()) if k.strip() in BUDGET_KEYS}


def _strip(sets, keys):
    return [kv for kv in sets or () if str(kv).partition("=")[0].strip() not in keys]


def _caps(given, sessions, usd) -> tuple:
    """(budget_sessions, budget_usd text) = min(given, cap); a given value <= 0 means none."""
    def num(key, cast, cap):
        try:
            v = cast(given[key]) if key in given else cap
        except ValueError:
            raise OrchestratorError(f"--set {key}={given[key]}: not a number")
        return min(v, cap) if v > 0 else cap
    usd = max(0.01, round(num("budget_usd", float, usd), 2))
    return int(num("budget_sessions", int, sessions)), f"{usd:.2f}".rstrip("0").rstrip(".")


def start_caps(t, d) -> tuple:
    """Beacon's caps for a `--req` task's run at a job start (under the start lock): the run's own use plus what the
    REQ has left, less what its other running `--req` tasks may still spend (the caps they were handed), at most the
    user's given values. -> (sessions, usd text); OrchestratorError when nothing is left."""
    rid = d["req"]
    b, own = store.read_req(rid).get("budget") or {}, (0, 0.0)
    left_s, left_u = int(b.get("sessions") or 0), float(b.get("usd") or 0)
    for o in req_tasks(rid):
        s, u = tasks.run_usage(o)
        held = o.data.get("req_caps") or {}
        if t is not None and o.id == t.id:     # t None: `on_create`, the task does not exist yet
            own = (s, u)
        elif held and o.last_job and o.last_job.status() in jobs.ACTIVE:
            s, u = max(s, int(held.get("sessions") or 0)), max(u, float(held.get("usd") or 0))
        left_s, left_u = left_s - s, left_u - u
    if left_s <= 0 or left_u <= 0:
        raise OrchestratorError(f"the budget of {rid} is used or held by its running tasks: no job start for it now")
    return _caps(d["req_given"] if "req_given" in d else _given(d.get("sets")), own[0] + left_s, own[1] + left_u)


def apply_caps(cfg, t, d) -> None:
    """`start_caps` into the run's beacon config before the job's meta is written: the ledger's config (beacon's
    set_config as orchestrator, like `ccbridge config TASK k=v`) once the run exists, else the sets of `beacon init`."""
    s, u = start_caps(t, d)
    caps, pairs = {"sessions": s, "usd": float(u)}, [("budget_sessions", str(s)), ("budget_usd", u)]
    if os.path.exists(os.path.join(d["beacon_run"], "ledger.db")):
        if caps != d.get("req_caps"):
            from .orch_base import ledger_op
            ledger_op(cfg, t, "set_config", pairs=pairs)
            t.log_decision("config", t.id, ", ".join(f"{k}={v}" for k, v in pairs), f"{d['req']} budget at job start")
    else:
        d["sets"] = _strip(d.get("sets"), ("budget_sessions", "budget_usd")) + [f"{k}={v}" for k, v in pairs]
    d["req_caps"] = caps
    t.update(sets=d.get("sets") or [], req_caps=caps)


# --- task creation / start / finish --------------------------------------------------------------
def on_create(cfg, req=None, after=None, base=None, sets=(), worktree_mode="auto", repo=None) -> dict:
    """`task new --req / --after / --base`, before the task exists: refusals, task.json fields, beacon sets, worktree
    mode. -> {"fields", "sets", "worktree_mode", "waiting", "req_id"}."""
    out = {"fields": {}, "sets": list(sets or ()), "worktree_mode": worktree_mode, "waiting": False, "req_id": None}
    if not (req or after or base):
        return out
    if req and after:
        raise OrchestratorError("--req and --after are exclusive: an Eureka task never waits for a REQ")
    for flag, val in (("--req", req), ("--base", base)):
        if val and worktree_mode == "no":
            raise OrchestratorError(f"{flag} needs a worktree: drop --worktree no")
    real = os.path.realpath(repo) if repo else None
    if req:
        rid, r = _req(req)
        if r.get("state") not in store.OPEN:
            raise OrchestratorError(f"refused: {rid} is {r.get('state')}: `task new --req` needs an open REQ")
        if real and os.path.realpath(r.get("repo") or "") != real:
            raise OrchestratorError(f"refused: {rid} is a REQ of {r.get('repo')}, not of {repo}")
        if _rule_missing(r):
            raise OrchestratorError(f"refused: {rid} is an experiment without a locked rule: `ccbridge req rule "
                                    f"{rid} --file rule.json` first")
        rem = remaining(r)
        if rem["sessions"] <= 0 or rem["usd"] <= 0:
            raise OrchestratorError(f"refused: the budget of {rid} is exhausted ({_budget_text(r, rem)}): answer "
                                    f"`req result {rid} --verdict inconclusive` or cancel")
        out.update(sets=req_sets(r, sets), worktree_mode="yes", req_id=rid)      # a bad --set value refused here
        try:        # what `apply_caps` would refuse at the start, refused before the task / worktree / link exist
            start_caps(None, {"req": rid, "req_given": _given(sets)})
        except OrchestratorError as e:
            raise OrchestratorError(f"refused: {e}")
        out["fields"].update(req=rid, req_given=_given(sets))
    if after:
        rid, r = _req(after)
        out["fields"]["after_req"] = rid
        out["waiting"] = r.get("state") not in store.TERMINAL or not r.get("ack")     # runs after the ack only
        out["req_id"] = rid
    if base:
        if not repo or not worktree.is_repo(repo):
            raise OrchestratorError("--base needs a git repository")
        p = worktree.git(["rev-parse", "--verify", "-q", f"{base}^{{commit}}"], repo, check=False)
        if p.returncode != 0 or not p.stdout.strip():
            raise OrchestratorError(f"--base {base} is not a commit of {repo}")
        out["fields"]["base_req_commit"] = p.stdout.strip()
        out["worktree_mode"] = "yes"
    return out


def first_start(start, t, cfg, window, rid, queued=False) -> tuple:
    """A new task's first start (`start(t, cfg, window=)`, skipped when `queued`), then a `--req` task's REQ link.
    Refused before any job was registered (`apply_caps` under the start lock: another task of the REQ started
    since `on_create`'s check) -> the task, its worktree and branch removed, the REQ never linked."""
    try:
        return (None, []) if queued else start(t, cfg, window=window)
    except OrchestratorError:
        if rid and not t.data.get("jobs"):
            rid, d = None, t.data
            if d.get("worktree") and d.get("branch"):
                worktree.remove(d["repo"], d["workdir"], d["branch"])
                worktree.git(["branch", "-D", d["branch"]], d["repo"], check=False)     # -d refuses an unmerged base
            shutil.rmtree(t.dir, ignore_errors=True)
        raise
    finally:
        if rid:
            link_task(rid, t.id)


def start_refusal(d: dict):
    """Why this task may not start now, or None (called under the start lock: reads only, no Eureka lock)."""
    after, rq = d.get("after_req"), d.get("req")
    if not after and not rq:
        return None
    try:
        if after:
            r = store.read_req(after)
            if r.get("state") not in store.TERMINAL:
                return (f"task waits for {after} ({r.get('state')}): it is released to the queue after {after} "
                        "ends and the Factory's `req ack`")
            if not r.get("ack"):
                return f"task waits for the Factory's `ccbridge req ack {after}`: it is released to the queue then"
            if d.get("status") == WAITING:
                return f"task still waits for {after}: `ccbridge tick` releases it to the queue"
        if rq:
            r = store.read_req(rq)
            if r.get("state") not in store.OPEN:
                return f"{rq} is {r.get('state')}: an Eureka task starts only while its REQ is open"
            if _rule_missing(r):
                return f"{rq} is an experiment without a locked rule: `ccbridge req rule {rq} --file rule.json` first"
            if exhausted(r):
                return f"the budget of {rq} is exhausted ({_budget_text(r)}): no more job starts for it"
    except LookupError:
        return f"unknown REQ {after or rq}"
    return None


def finish_refusal(t, commit: bool):
    rid = t.data.get("req")
    if rid and commit:
        return (f"task {t.id} is an Eureka task ({rid}): it finishes only with --no-commit (nothing was changed)")
    return None


def req_gone(rid) -> bool:
    """True when REQ `rid` is unknown or deleted (its req.json cannot be read)."""
    try:
        store.read_req(rid)
    except LookupError:
        return True
    return False


def release_waiting(cfg, only_req=None) -> list:
    """Every `waiting_req` task whose REQ is terminal (any state) AND acked by the Factory (`req ack --task T|--none`)
    -> queued (queued_ts = now): the Factory decides first (it may update the task's spec, or abandon it, before
    acking). An unknown or deleted REQ never releases: nothing can ack it, and the task must not start without the
    Factory's decision; it stays `waiting_req` and the board's attention (`req_gone`) says to abandon it.
    `only_req`: that REQ's tasks only (the ack's hook). Lines for tick."""
    lines = []
    for t in tasks.all_tasks():
        if t.data.get("status") != WAITING:
            continue
        rid = t.data.get("after_req")
        if only_req is not None and rid != only_req:
            continue
        try:
            r = store.read_req(rid) if rid else None
        except LookupError:
            r = None
        if r is None:
            continue                              # gone: the board tells the Factory to abandon it
        state, acked = (r.get("state") or "unknown"), bool(r.get("ack"))
        if state in store.OPEN or (state in store.TERMINAL and not acked):
            continue
        why, done = f"{rid} {state}" + (", acked" if state in store.TERMINAL else ""), []

        def change(d, why=why, done=done):
            if d.get("status") == WAITING:        # abandoned / released by another process meanwhile: left alone
                d.update(status="queued", queued=jobs.now_iso(), queued_ts=time.time(), queued_reason=why,
                         waiting_for=None)
                done.append(1)
        t.update(change)
        if done:
            lines.append(f"released task {t.id}: {why} (queued)")
    return lines


def caller():
    """(role, repo) of this process: `eureka_role.caller_role()`, skipped (factory) while no Eureka pane host lives."""
    from . import eureka_role
    if not eureka_role.eureka_alive():
        return "factory", None
    return eureka_role.caller_role()


def req_task_filter(repo):
    """only= of an Eureka pane's tick / watch: the `--req` tasks of REQs of its repo."""
    real, cache = os.path.realpath(repo or ""), {}

    def only(t):
        rid = t.data.get("req")
        if not rid:
            return False
        if rid not in cache:
            try:
                cache[rid] = os.path.realpath(store.read_req(rid).get("repo") or "") == real
            except LookupError:
                cache[rid] = False
        return cache[rid]
    return only


def reap_panes(cfg) -> list:
    """Close idle Eureka panes (`eureka_pane.reap`); nothing for an Eureka caller; an error is one line."""
    try:
        from . import eureka_pane
    except ImportError:
        return []
    try:
        return list(eureka_pane.reap(cfg) or [])
    except Exception as e:  # noqa: BLE001 - a pane problem must not stop tick from starting tasks
        return [f"eureka: reap failed: {type(e).__name__}: {e}"]



# --- watch / board items of REQs and goals -------------------------------------------------------
def _age(iso):  # jobs.now_iso writes +HHMM, which fromisoformat rejects before 3.11; %z reads +HHMM and +HH:MM
    try:
        return time.time() - datetime.datetime.strptime(iso, "%Y-%m-%dT%H:%M:%S%z").timestamp()
    except (TypeError, ValueError):
        return 0.0


def _q(text, n=60):
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[:n - 3] + "..."


def pane_alive(repo, ran=False) -> bool:
    """A live Eureka pane host of `repo` (pane states + host identity; no process snapshot). `ran`: one with a turn
    since its host started (a pane at a startup prompt has none; a missing time: none)."""
    from . import eureka_role, orch_base, termwait as w
    real = os.path.realpath(repo or "")
    return any(eureka_role._pane_role(d) == ("eureka", real) and (not ran or (w._time(w._json(d / "activity.json").get(
        "turn")) or 0) >= (w._time(w._json(d / "state.json").get("started")) or float("inf")))
        for d, _t, _s in orch_base._known_pane_hosts().values())


def nopane_reqs() -> set:
    """Ids of open REQs whose repo has had no Eureka pane for `NOPANE_AFTER` s (since the REQ's last change)."""
    alive, out = {}, set()
    for r in (store.all_reqs() if (config.home() / "eureka").is_dir() else []):
        if r.get("state") not in store.OPEN or _age(r.get("updated") or r.get("created")) < NOPANE_AFTER:
            continue
        repo = r.get("repo") or ""
        if repo not in alive:
            alive[repo] = pane_alive(repo)
        if not alive[repo]:
            out.add(r["id"])
    return out


def _next_step(rid, r):
    """What the Factory does with a finished REQ, by verdict (short: the watch line holds `LINE_MAX` characters)."""
    v, ack = r.get("verdict"), f"`req ack {rid}"
    if r.get("state") == "completed" and v in ("adopt", "adopt_conditional"):
        return f"ONE implementation task (criteria: the conditions), {ack} --task T --why ..`"
    if r.get("state") == "completed" and v == "reject":
        return f"waiting tasks keep the old approach, {ack} --none --why ..`"
    if v == "inconclusive":
        return f"`req new --follow-up {rid}` (else ask Ve), {ack} --task T|--none --why ..`"
    return f"the default stands, {ack} --task T|--none --why ..`"


def _done_line(rid, r, w):
    """req_done's line; the waiting tasks' ids give way to their count when the line would be cut."""
    ids, n = (", ".join(w) if w else "none"), f"{len(w)} task(s)"
    for wt, dl in ((ids, 24), (n, 24), (n, 12), (n, 4)):
        line = (f"{rid}: req_done: {r.get('state')} verdict {r.get('verdict')}; default \"{_q(r.get('default'), dl)}\"; "
                f"waiting tasks start after `req ack`: {wt}; `req show {rid}`; next: {_next_step(rid, r)}")
        if len(line) <= 240:
            break
    return line


def _waiting(rid, all_t):
    return [t.id for t in all_t if t.data.get("after_req") == rid and t.status() not in tasks.FINAL]


def eureka_items(cfg, role="factory", repo=None) -> list:
    """Watch / board items of REQs (and, for the Factory, freshly locked goals): {"id", "status", "attention",
    "signals", "waits_for_finish": False, "lines": {signal: watch line}}. Factory: req:input:<k>, req:done:<state>:
    <verdict> (until acked), req:budget, req:nopane, req:untaken, goal:locked, req:wiring, req:follow_up. Eureka
    (its repo only): req:new, req:reply:<k>, req:budget."""
    if not (config.home() / "eureka").is_dir():      # no goal / REQ ever: a watch round creates nothing
        return []
    items, all_t = [], None
    real = os.path.realpath(repo) if repo else None
    nopane = nopane_reqs() if role == "factory" else set()
    reqs = store.all_reqs()       # a pane that ran a turn and works a REQ of its repo is at no prompt: no req:untaken
    busy = {os.path.realpath(r.get("repo") or "") for r in reqs if r.get("state") in ("working", "input_required")}
    for r in reqs:
        rid, st = r["id"], r.get("state")
        if role == "eureka" and os.path.realpath(r.get("repo") or "") != real:
            continue
        name, lines = os.path.basename(r.get("repo") or ""), chain.lines(r, reqs, cfg) if role == "factory" else {}
        inputs = r.get("input") or []
        if st in store.OPEN and r.get("tasks") and exhausted(r):      # no task yet: nothing used
            lines["req:budget"] = (f"{rid}: req_budget_exhausted: {_budget_text(r)}: Eureka returns inconclusive "
                                   "or cancels")
        if role == "eureka":
            if st == "submitted":
                lines["req:new"] = f"{rid}: req_new: {r.get('kind')} on {name}: \"{_q(r.get('question'))}\": " \
                                   f"`ccbridge req show {rid}`"
            for k, q in enumerate(inputs, 1):
                if st in store.OPEN and q.get("answer") is not None:
                    lines[f"req:reply:{k}"] = f"{rid}: req_reply: answer to question {k}: `ccbridge req show {rid}`"
        else:
            if st == "input_required" and inputs and inputs[-1].get("answer") is None:
                k = len(inputs)
                lines[f"req:input:{k}"] = (f"{rid}: req_input: Eureka asks: \"{_q(inputs[-1].get('question'))}\": "
                                           f"`ccbridge req reply {rid} --answer ...`")
            if st in store.TERMINAL and not r.get("ack"):
                all_t = tasks.all_tasks() if all_t is None else all_t
                lines[f"req:done:{st}:{r.get('verdict')}"] = _done_line(rid, r, _waiting(rid, all_t))
            if (st == "submitted" and _age(r.get("created")) >= UNTAKEN_AFTER and pane_alive(r.get("repo")) and not (
                    os.path.realpath(r.get("repo") or "") in busy and pane_alive(r.get("repo"), ran=True))):
                lines["req:untaken"] = (f"{rid}: req_untaken: not taken by Eureka for 5 min; the pane may wait on a "
                                        "prompt (folder trust): ask Ve to answer it in the board's Terminal tab")
            if rid in nopane:
                lines["req:nopane"] = (f"{rid}: req_nopane: no Eureka pane for {name} for 5 min: "
                                       f"`ccbridge eureka open --repo {r.get('repo')}`")
        if lines:
            items.append({"id": rid, "status": st, "attention": "; ".join(lines.values()), "signals": sorted(lines),
                          "waits_for_finish": False, "lines": lines, "kind": "req", "repo": r.get("repo"),
                          "from_task": r.get("from_task"), "blocks": list(r.get("blocks") or [])})
    return items + (_goal_items() + eureka_pane.wiring_items() if role == "factory" else [])


def _goal_items():
    out, reqs = [], None
    for g in store.all_goals():
        if g.get("state") != "locked" or _age(g.get("locked_at")) > GOAL_FRESH:
            continue
        gid = g["id"]
        if g.get("exit") == "build":
            what = "exit build: plan the Factory tasks directly (no discovery REQ)"
        else:
            reqs = store.all_reqs() if reqs is None else reqs
            if any(r.get("goal") == gid for r in reqs):
                continue
            what = "discovery REQs may be created"
        line = f"{gid}: goal_locked: \"{_q(g.get('title'), 50)}\" ({os.path.basename(g.get('repo') or '')}): {what}"
        out.append({"id": gid, "status": "locked", "attention": line, "signals": ["goal:locked"],
                    "waits_for_finish": False, "lines": {"goal:locked": line}, "kind": "goal", "repo": g.get("repo")})
    return out
