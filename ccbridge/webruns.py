# -*- coding: utf-8 -*-
"""The run board's data (Contract B v2, `GET /api/runs.json`), from plain file reads: every task.json under
~/.ccbridge/tasks, its last job's meta.json / result.json, and <beacon_runs>/<run>/graph.json (beacon writes it).

Each file is parsed once per (mtime_ns, size) (`webread`: capped, graph.json cached slim); no subprocess and no
`ps` per request: a job recorded as live counts as running while its runner pid exists (`os.kill(pid, 0)`). A file being rewritten (partial /
malformed JSON) reads as missing: that run's fields go null or it is skipped, never a 500. Times come from
task.json (created_ts / created, updated, finished), never from file mtimes. `webapi` serves the result."""
import datetime
import math
import os
import re
import time

from . import config, resources, termalias, termwait, webusage
from .webread import graph_counts, problems, read_graph, read_json  # noqa: F401 - re-exported

RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
FINAL = ("done", "abandoned")
ACTIVE = ("starting", "running")
SETTLED = ("done", "abandoned", "inconclusive")      # inconclusive: settled, not done (beacon)
RUNS_MAX = 5000
ACTIVITY_DAYS = 14
TEXT_MAX = 200
REVIEW_PREFIX = "Independent review"

def _alive(pid):
    try:
        pid = int(pid or 0)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except OSError:               # gone, or another user's process: never one of our runners
        return False
    return True


def _pid_file(path):
    try:
        with open(path) as fh:
            return int(fh.read().strip() or 0) or None
    except (OSError, ValueError):
        return None


def job_state(jid):
    """-> (meta or None, cheap status): the recorded status; a live one whose runner pid is gone reads `lost`
    (a starting job without a runner yet stays `starting`)."""
    if not isinstance(jid, str) or not RUN_ID.fullmatch(jid):
        return None, None
    d = config.jobs_dir() / jid
    m = read_json(str(d / "meta.json"))
    if m is None:
        return None, None
    st = m.get("status") or "unknown"
    if not isinstance(st, str):
        st = "unknown"
    if st in ACTIVE:
        pid = _pid_file(d / "runner.pid") or m.get("runner_pid")
        if pid and not _alive(pid):
            st = "lost"
    return m, st


def task_status(d, jst):
    """`tasks.Task.status` from the task's data and its last job's cheap status."""
    st = d.get("status") or "new"
    if not isinstance(st, str):
        st = "new"
    if st in FINAL or st in ("queued", "waiting_req", "failed_to_start", "lost"):
        return st
    if d.get("mode") == "plan":
        return "plan"
    if jst is None:
        return st
    if jst in ACTIVE:
        return "running"
    return "review" if jst == "done" else "needs_orchestrator"


def _list(v):
    return v if isinstance(v, list) else []


def _str(v):
    return v if isinstance(v, str) else ""


def _num(v):
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def ts_of(v):
    """A plausible unix time (finite, 0 < t < 1e11) from a number / numeric string, else None (fromtimestamp
    raises on 1e20, nan, inf: one garbled field must not 500 the board)."""
    x = _num(v)
    return x if math.isfinite(x) and 0 < x < 1e11 else None


def parse_ts(s):
    """Unix time of an ISO-8601 string as ccbridge writes it (`jobs.now_iso`: +0100 offsets) or None."""
    if not isinstance(s, str) or not s:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S.%f%z"):
        try:
            return ts_of(datetime.datetime.strptime(s, fmt).timestamp())
        except (ValueError, OverflowError, OSError):
            continue
    return None


def iso(ts):
    return datetime.datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds") if ts else None


def load_tasks():
    """[{id, d, jid, meta, jst, status}] for every readable task.json (unreadable ones skipped); `repo` in `d` is
    where the repo is now (`repo_now`)."""
    root = config.tasks_dir()
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return []
    out, renames = [], termalias.renames()
    for name in names:
        if not RUN_ID.fullmatch(name):
            continue
        d = read_json(str(root / name / "task.json"))
        if d is None:
            continue
        d = repo_now(d, renames)
        jl = [j for j in _list(d.get("jobs")) if isinstance(j, str)]
        meta, jst = job_state(jl[-1]) if jl else (None, None)
        out.append({"id": name, "d": d, "jid": jl[-1] if jl else None, "meta": meta, "jst": jst,
                    "status": task_status(d, jst)})
    return out


class _T:
    """What `resources.blockers` reads of a task: its id and data."""
    def __init__(self, tid, data):
        self.id, self.data = tid, data


def queued_reasons(ts):
    held = {}
    for t in ts:
        m = t["meta"]
        if m and t["jst"] in ACTIVE:
            job = _T(t["jid"], m)
            for r in (h for h in _list(m.get("holds")) if isinstance(h, str)):
                held.setdefault(r, []).append((job, _str(m.get("task")) or t["id"]))
    queued = sorted((t for t in ts if t["status"] == "queued"),
                    key=lambda t: (_num(t["d"].get("queued_ts") or t["d"].get("created_ts")), t["id"]))
    qobjs = [_T(t["id"], {"holds": [h for h in _list(t["d"].get("holds")) if isinstance(h, str)]}) for t in queued]
    out = {}
    for t in queued:
        holds = [h for h in _list(t["d"].get("holds")) if isinstance(h, str)]
        if holds:
            out[t["id"]] = resources.reason(resources.blockers(t["id"], holds, held, qobjs)) or None
    return out


def run_name(d, root):
    """The beacon run dir name of a task when its run lies directly under beacon_runs, else None."""
    run = _str(d.get("beacon_run"))
    if run and os.path.dirname(os.path.normpath(run)) == os.path.normpath(root):
        name = os.path.basename(os.path.normpath(run))
        if RUN_ID.fullmatch(name):
            return name
    return None


def kind_of(d):
    if d.get("mode") == "plan":
        return "plan"
    return "review" if _str(d.get("title")).startswith(REVIEW_PREFIX) else "task"


def project_of(d):
    """A run's `project`: the basename of its task's repo, "other" without one."""
    repo = _str(d.get("repo"))
    return os.path.basename(os.path.normpath(repo)) if repo else "other"


def board_route(d, tid, root):
    """The run board's hash route to a task (`task.json` data `d`, id `tid`): `#/r/<project>/plan/<id>` for a plan,
    `#/r/<project>/run/<id>` for any other run, with project and id exactly as runs.json gives them."""
    return route_of(project_of(repo_now(d)), kind_of(d), run_name(d, os.path.normpath(config.expand(root))) or tid)


def route_of(project, kind, rid):
    from urllib.parse import quote
    return f"#/r/{quote(project, safe='')}/{'plan' if kind == 'plan' else 'run'}/{quote(rid, safe='')}"


def labels(d, kind):
    out = [] if kind == "plan" else ["worktree" if d.get("worktree") else "checkout"]
    out += [name for key, name in (("allow_labhand", "labhand"), ("mast", "mast"), ("allow_mac", "mac"),
                                   ("race", "race")) if d.get(key)]
    return out


def _created(d):
    return ts_of(d.get("created_ts")) or parse_ts(d.get("created"))


def repo_now(d, renames=None):
    """`d` (a task.json, goal, REQ or idea) with `repo` where that repo is after `ccbridge repo rename` (`termalias`)."""
    repo = d.get("repo")
    now = termalias.current(repo, _created(d), renames)
    return d if now == repo else dict(d, repo=now)


def infer_plan(t, plans):
    """The single plan on the task's repo created before it and not finished before it was created, else None."""
    c = t["created"]
    if c is None or not t["repo"]:
        return None
    hits = [p for p in plans if p["repo"] == t["repo"] and p["created"] is not None and p["created"] < c
            and (p["finished"] is None or p["finished"] >= c)]
    return hits[0]["id"] if len(hits) == 1 else None


def secs(a, b, whole_minutes):
    """int seconds from a to b (>= 0); rounded down to whole minutes for an open run, so runs.json (and its ETag)
    changes at most once a minute while nothing on disk changes."""
    s = int(max(0.0, b - a))
    return s - s % 60 if whole_minutes else s


def _job(t, now, is_open):
    m = t["meta"]
    if m is None:
        return None
    start = ts_of(m.get("started_ts")) or ts_of(m.get("created_ts")) or now
    end = ts_of(m.get("ended_ts")) or now
    return {"id": t["jid"], "state": t["jst"], "elapsed_s": secs(start, end, is_open)}


def _base(t, root):
    """The fields of a run that need no other run: (run dict, graph dict or None, helper fields)."""
    d, tid = t["d"], t["id"]
    name = run_name(d, root) or tid
    kind = kind_of(d)
    repo = _str(d.get("repo"))
    links = d.get("links") if kind == "plan" else None
    links = {k: v for k, v in links.items() if isinstance(k, str) and isinstance(v, str)} \
        if isinstance(links, dict) else {}
    plan = d.get("plan")
    st = t["status"]
    is_open = st not in FINAL
    created = _created(d)
    finished = None if is_open else (parse_ts(d.get("finished")) or parse_ts(d.get("updated")))
    run = {"id": name, "kind": kind, "title": _str(d.get("title")) or tid, "status": st, "open": is_open,
           "project": project_of(d), "repo": repo,
           "worktree": bool(d.get("worktree")), "labels": labels(d, kind),
           "plan": plan if isinstance(plan, str) and plan else None, "inferred_plan": None, "links": links,
           "req": _str(d.get("req")) or None, "after_req": _str(d.get("after_req")) or None}
    g = read_graph(os.path.join(root, name, "graph.json"))
    run.update(graph_counts(g))
    helper = {"id": name, "tid": tid, "repo": _real(repo), "created": created,
              "finished": finished,
              "updated": max((x for x in (parse_ts(d.get("updated")), finished, created) if x), default=None)}
    return run, g, helper


_reals = {}


def _real(path):
    """realpath of a repo path, memoised (a plan's --workdir may be the unresolved form of a task's repo top)."""
    if not path:
        return ""
    r = _reals.get(path)
    if r is None:
        r = _reals[path] = os.path.realpath(path)
    return r


def _cut(s):
    s = " ".join(_str(s).split())
    return s if len(s) <= TEXT_MAX else s[:TEXT_MAX - 1] + "…"


def needs_of(run, g, t):
    """The items of one open run waiting for someone (Contract B v2 NEED): `who` "ve" only for the decision
    `ccbridge task ask-ve` flags in task.json `needs_ve`; every other kind is the orchestrator's queue."""
    if not run["open"]:
        return []
    base = {"run": run["id"], "project": run["project"]}
    out = []
    ve = t["d"].get("needs_ve")
    if isinstance(ve, dict) and _str(ve.get("question")).strip():
        out.append(dict(base, kind="decision", node=None, text=_cut(_str(ve.get("question"))), who="ve"))
    base = dict(base, who="orchestrator")
    for q in _list(g.get("questions")) if isinstance(g, dict) else []:
        if isinstance(q, dict):
            out.append(dict(base, kind="question", node=_str(q.get("node")) or None,
                            text=_cut(f"question #{q.get('id')}: {_str(q.get('question'))}")))
    probs = problems(g)
    for n in probs:
        if n.get("status") == "pending_verification":
            out.append(dict(base, kind="verify", node=_str(n.get("id")) or None,
                            text=_cut(f"{_str(n.get('id'))} waits for verification: {_str(n.get('title'))}")))
        elif n.get("status") == "proposed":
            out.append(dict(base, kind="proposal", node=_str(n.get("id")) or None,
                            text=_cut(f"{_str(n.get('id'))} proposed, waits for accept / reject: "
                                      f"{_str(n.get('title'))}")))
    st = run["status"]
    if st == "held":            # `tasks.HELD`: a token-audit follow-up nobody has started; board.js words this kind
        out.append(dict(base, kind="audit_followup", node=None, text=_cut(
            "token audit: apply safe changes waiting for this repo's orchestrator: `ccbridge task continue " + run["id"] + "`")))
    settled = bool(probs) and all(n.get("status") in SETTLED for n in probs)
    if not any(n["who"] == "orchestrator" for n in out) and (st == "review" or (st in ("plan", "needs_orchestrator") and settled)):
        out.append(dict(base, kind="finish", node=None,
                        text="all problems settled: check the work, then `ccbridge task finish " + run["id"] + "`"))
    elif st in ("needs_orchestrator", "failed_to_start"):
        why = ""
        if t["jid"]:
            res = read_json(str(config.jobs_dir() / t["jid"] / "result.json")) or {}
            why = _str(res.get("why")) or _str((t["meta"] or {}).get("why"))
        why = why or t["jst"] or ""
        text = f"failed to start: {_str(t['d'].get('error'))}" if st == "failed_to_start" else \
            f"job ended ({why}): read `ccbridge digest {t['jid']}`, then continue or finish"
        out.append(dict(base, kind="job_ended", node=None, text=_cut(text)))
    return out


def _day(ts):
    return datetime.datetime.fromtimestamp(ts).date()


def repos_of(runs, helpers, needs, now):
    """One REPO per project with runs, newest `updated` first."""
    today = _day(now)
    by = {}
    for r in runs:
        by.setdefault(r["project"], []).append(r)
    out = []
    for proj, rs in by.items():                       # rs: newest created first (runs is sorted)
        act = [0] * ACTIVITY_DAYS
        upd = 0.0
        for r in rs:
            h = helpers[r["id"]]
            upd = max(upd, h["updated"] or 0.0)
            if h["created"]:
                age = (today - _day(h["created"])).days
                if 0 <= age < ACTIVITY_DAYS:
                    act[ACTIVITY_DAYS - 1 - age] += 1
        out.append((upd, {"project": proj, "repo": next((r["repo"] for r in rs if r["repo"]), ""),
                          "runs": len(rs), "running": sum(1 for r in rs if r["status"] == "running"),
                          "needs": sum(1 for n in needs if n["project"] == proj and n["who"] == "ve"),
                          "waiting_on_orchestrator": sum(1 for n in needs if n["project"] == proj
                                                         and n["who"] == "orchestrator"), "updated": iso(upd),
                          "active_plans": [{"id": r["id"], "title": r["title"], "done": r["done"],
                                            "total": r["total"]} for r in rs if r["kind"] == "plan" and r["open"]],
                          "last_run": {"id": rs[0]["id"], "title": rs[0]["title"], "status": rs[0]["status"]},
                          "activity": act}))
    out.sort(key=lambda u: (u[0], u[1]["project"]), reverse=True)
    return [u for _, u in out]


def slots(ts):
    try:
        mx = int(config.load()["max_parallel"])
    except (SystemExit, Exception):      # noqa: BLE001 - a broken config.json must not break the board
        mx = 3
    running = 0
    try:
        names = os.listdir(config.jobs_dir())
    except OSError:
        names = []
    for jid in names:
        _, st = job_state(jid)
        running += st in ACTIVE
    return {"running": running, "max": mx}


def runs_doc(root, now=None):
    """The runs.json dict (Contract B v2) without "generated" (`webapi.runs_body` adds it)."""
    now = time.time() if now is None else now
    root = os.path.normpath(config.expand(root))
    ts = load_tasks()
    reasons = queued_reasons(ts)
    rows = []
    for t in ts:
        try:
            run, g, h = _base(t, root)
        except (TypeError, ValueError, AttributeError, KeyError, OverflowError, OSError):   # a shape no ccbridge
            continue                                                                        # writes: skip
        rows.append((run, g, h, t))
    rows.sort(key=lambda x: (x[2]["created"] or 0.0, x[0]["id"]), reverse=True)
    seen, uniq = set(), []
    for row in rows:                                   # two dossiers naming one run dir: the newest wins
        if row[0]["id"] not in seen:
            seen.add(row[0]["id"])
            uniq.append(row)
    rows = uniq[:RUNS_MAX]
    plans = [h for run, _, h, _ in rows if run["kind"] == "plan"]
    plans.sort(key=lambda h: h["created"] or 0.0)
    member = {}
    for run, _, _, _ in rows:
        if run["kind"] == "plan":
            for tid in run["links"].values():
                member.setdefault(tid, run["id"])
    runs, helpers, needs = [], {}, []
    for run, g, h, t in rows:
        if run["kind"] != "plan":
            run["plan"] = run["plan"] or member.get(run["id"]) or member.get(h["tid"])
            if run["plan"] is None:
                run["inferred_plan"] = infer_plan(h, plans)
        end = h["finished"] if not run["open"] and h["finished"] else now
        run.update(job=_job(t, now, run["open"]), ctx=None, queued_reason=reasons.get(t["id"]),
                   created=iso(h["created"]), updated=iso(h["updated"]), finished=None if run["open"] else iso(h["finished"]),
                   duration_s=secs(h["created"], end, run["open"]) if h["created"] else None,
                   graph=route_of(run["project"], run["kind"], run["id"]), data=f"/api/run/{run['id']}.json")
        runs.append(run)
        helpers[run["id"]] = h
        needs += needs_of(run, g, t)
    repos = repos_of(runs, helpers, needs, now)
    usage = webusage.annotate(root, runs, repos, now)
    return {"schema": "ccbridge.runs/2", "slots": slots(ts), "repos": repos, "runs": runs, "needs": needs,
            "usage": usage, "terminal_waiting": termwait.repo_count()}
