# -*- coding: utf-8 -*-
"""The run board's data (Contract B v2, `GET /api/runs.json`), from plain file reads: every task.json under
~/.ccbridge/tasks, its last job's meta.json / result.json, and <beacon_runs>/<run>/graph.json (beacon writes it).

Each file is parsed once per (mtime_ns, size, inode) (`webread`: capped, graph.json cached slim); no subprocess and no
`ps` per request: a job recorded as live counts as running while its runner pid exists (`proctree.probe`). A file being
rewritten (partial / malformed JSON) reads as missing: that run's fields go null or it is skipped, never a 500. Times
come from task.json, never from file mtimes, except the end of a job that died without recording one (`_last_activity`).

Incremental (`webcache`): a build stats every file, but derives a task's own part (`webparts`) again only when its
task.json, the renames or the time zone changed; usage likewise (`webusage`). A part holds nothing that depends on the
time, a process or another run: job states, durations, plans, queue reasons and needs are made by every build. Parts are
never handed out: each build copies them, so the document of one build is its caller's to change.

A plan's run also carries `owner` (task.json `owner`, else derived), `next` (its next action, one line, as data) and
`orphan` (`orch_owner.orphans` lists it): orphans and derived owners are found at most once per `PLAN_TTL` s per home
(`plan_views`: it reads every task.json and may run one `ps` for the pane hosts), never per poll or per plan."""
import os
import time

from . import (billing, boardrows, config, helper_quiet, pause, proctree, repoid, resources, tasks, termguard, termwait, traceon, usage_people, webcache,
               webparts, webread, webusage)
from .webparts import (ACTIVE, FINAL, RUN_ID, _day, _num, board_route, iso, kind_of, labels, parse_ts,  # noqa: F401
                       project_of, repo_now, route_of, run_name, task_status, ts_of)                # - re-exported
from .webread import _list, _str, graph_counts, problems, read_graph, read_json  # noqa: F401 - re-exported

SETTLED = ("done", "abandoned", "inconclusive")      # inconclusive: settled, not done (beacon)
RUNS_MAX = 5000
ACTIVITY_DAYS = 14
STARTING_GRACE = 20               # s: as `jobs.Job.status`
TEXT_MAX = 200
PLAN_TTL = 15.0                   # s: orphans / derived owners found again at most this often (silences are minutes)
_plan_views = {}                  # home -> (monotonic time, {orphan plan task ids}, {plan task id: derived owner})


def _alive(pid):
    try:
        pid = int(pid or 0)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    try:
        proctree.probe(pid)
    except OSError:               # gone, or another user's process: never one of our runners
        return False
    return True


def job_state(jid, jobs=None, m=None):
    """-> (meta or None, cheap status): the recorded status; a live one whose runner pid is gone reads `lost`
    (a starting job without a runner yet stays `starting` while younger than `STARTING_GRACE` s or its starter lives). `jobs`: the jobs folder, `m`: its meta, when the caller has them."""
    if not isinstance(jid, str) or not RUN_ID.fullmatch(jid):
        return None, None
    d = f"{jobs or config.jobs_dir()}/{jid}"
    m = boardrows.meta(jid, jobs) if m is None else m
    if m is None:
        return None, None
    st = m.get("status") or "unknown"
    if not isinstance(st, str):
        st = "unknown"
    if st in ACTIVE:
        pid = webread.read_pid(d + "/runner.pid") or m.get("runner_pid")
        if pid and not _alive(pid):
            st = "lost"
        elif not pid and st == "starting" and _num(m.get("created_ts")) < time.time() - STARTING_GRACE \
                and not _alive(m.get("starter_pid")):
            st = "lost"           # jobs' rule (`Job.status`): no runner after 20 s and its starter gone (no `ps` here)
    return m, st


class _T:
    """What `resources.blockers` reads of a task: its id and data."""
    def __init__(self, tid, data):
        self.id, self.data = tid, data


def _arbiter_view(ts, queued, cfg, now):
    """`queued` (FIFO) in `resources.arbiter_order` and {task id: waiter + "level"}, like `resources.queued_view`
    but from the already-read records (owner's last start: its tasks' latest jobs); arbiter fifo: as is, {}."""
    if not queued or resources.is_fifo(cfg):
        return queued, {}
    cache, last = {t["id"]: t["d"] for t in ts if isinstance(t.get("d"), dict)}, {}
    for t in ts:
        if t["meta"]:
            o = t["d"].get("owner") or "?"
            last[o] = max(last.get(o, 0.0), _num(t["meta"].get("started_ts") or t["meta"].get("created_ts")))
    ws = [dict(resources.waiter(t["d"], t["d"].get("queued_ts") or t["d"].get("created_ts"), cache, last), task=t)
          for t in queued]
    order = resources.arbiter_order(ws, now, cfg)
    for w in order:
        w["level"] = resources.LEVELS[resources.effective_level(w, now, cfg)]
    return [w["task"] for w in order], {w["task"]["id"]: w for w in order}


def queued_reasons(ts, cfg=None, now=None, bare=()):
    """{queued task id: why it waits for its holds (`resources.explain`, the arbiter's order), else None}. `bare`: the live
    jobs of no task (`slots`)."""
    cfg = config.load() if cfg is None else cfg
    now = time.time() if now is None else now
    held = {}
    live = [(t["jid"], t["meta"], t["id"]) for t in ts if t["meta"] and t["jst"] in ACTIVE]
    for jid, m, tid in live + [(jid, m, None) for jid, m in bare]:
        for r in resources.reach(resources.claims(m)):
            held.setdefault(r, []).append((_T(jid, m), _str(m.get("task")) or tid))
    queued = sorted((t for t in ts if t["status"] == "queued"),
                    key=lambda t: (_num(t["d"].get("queued_ts") or t["d"].get("created_ts")), t["id"]))
    queued, info = _arbiter_view(ts, queued, cfg, now)
    qobjs = [_T(t["id"], t["d"]) for t in queued]
    out, away = {}, boardrows.away_jobs() if any(resources.claims(t["d"]) for t in queued) else ()
    for t in queued:
        if holds := resources.claims(t["d"]):
            why = [(r, resources.AWAY, resources.AWAY) if j in away else (r, tid, j) for r, tid, j in resources.blockers(t["id"], holds, held, qobjs)]
            out[t["id"]] = resources.explain(t["id"], why, info, cfg, now) or None
    return out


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


def _last_activity(job, run):
    """When a job that died without an end last wrote something: the newest mtime of its own output files and of its
    run's activity log and session files; None without any."""
    paths = [f"{job}/{n}" for n in ("runner.log", "stream.jsonl", "stderr.log", "watch.out")]
    paths += [f"{run}/activity.jsonl"] + [f"{run}/sessions/{n}" for n in webcache.listing(run + "/sessions")]
    out = None
    for p in paths:
        try:
            out = max(out or 0.0, os.stat(p).st_mtime)
        except OSError:
            pass
    return out


def _job(t, now, is_open, job, run):
    """`job`, `run`: its own folder and its run's. In a closed run only a live job runs until `now`, in whole minutes;
    one that died without an `ended_ts` ended at its last activity, so it no longer changes the document."""
    m = t["meta"]
    if m is None:
        return None
    start = ts_of(m.get("started_ts")) or ts_of(m.get("created_ts")) or now
    end = ts_of(m.get("ended_ts"))
    if end is None and not is_open and t["jst"] not in ACTIVE:
        end = _last_activity(job, run) or t["h"]["finished"] or start
    return {"id": t["jid"], "state": t["jst"], "elapsed_s": secs(start, end or now, is_open or end is None),
            **({"billing": billing.label(m)} if m.get("billing") else {})}       # api / subscription (why), never a key


def repo_paths(root):
    """[(project, [its runs' repo paths, newest run first, each once])] in the order of runs.json's `repos`: what
    `/api/term/repos` needs, from the task.json files alone (no job, graph or session file is even looked at)."""
    reals = webparts.Reals()
    by = {}
    for r in webparts.newest(webparts.records(os.path.normpath(config.expand(root)), reals), reals)[:RUNS_MAX]:
        e = by.setdefault(r["run"]["project"], [0.0, {}])
        e[0] = max(e[0], r["h"]["updated"] or 0.0)
        if r["run"]["repo"]:
            e[1].setdefault(r["run"]["repo"])
    order = sorted(by, key=lambda p: (by[p][0], p), reverse=True)
    return [(p, list(by[p][1])) for p in order]


def registry():
    """The Terminal registry's repos (`termrepos.registered`: [{"path", "created_ts"?, ...}]); [] while it is missing,
    broken or `termrepos` does not import. Re-read only when the file changed (`termrepos._load`), so a repo
    registered, renamed or deleted shows at the next build like on the Terminal tab."""
    try:
        from . import termrepos            # it imports more of ccbridge than a runs build needs: only when asked
        return [r for r in termrepos.registered() if isinstance(r, dict) and isinstance(r.get("path"), str)]
    except Exception:  # noqa: BLE001 - a broken registry never hides the board's repos
        return []


def listed_repos(projects, registered):
    """THE repos both tabs list (Repositories: runs.json `repos`; Terminal: `webterm.repos`), one definition so they
    match. `projects`: [(project, [its repo paths, newest first])]; `registered`: registry rows ({"path", ...}).
    -> [(project, path, ok, extra)]; `extra` None for a project's own row (its runs), else the row of a repo with no
    runs of its own: a registry row, or {} for a project's older listable path (two folders of one name, R1 F3):
    - each project once: its newest listable path; else a listable registered path of the project's name (the repo
      moved: one row, the registered path, the project's runs); else its newest path ("" without one), `ok` False;
      then its other listable paths;
    - then each listable registered path whose `termguard.repo_key` no row holds, under its name (`repoid.label`).
    The only difference allowed between the tabs: an `ok` False row (folder gone, no registered match) is on the
    Repositories tab alone, marked missing with its "Remove from list"; the Terminal tab cannot open it. One
    `termguard.listable` (one stat) per distinct path, no subprocess."""
    seen, held, out = {}, set(), []

    def ok(p):
        if p not in seen:
            seen[p] = termguard.listable(p)
        return seen[p]

    def add(proj, path, extra):
        if (key := termguard.repo_key(path)) not in held or extra is None:
            held.add(key)
            out.append((proj, path, True, extra))

    for proj, paths in projects:
        good = [p for p in paths if ok(p)]
        if not good:
            good = [r["path"] for r in registered if ok(r["path"])
                    and repoid.label(r["path"]) == proj][:1]
        if not good:
            out.append((proj, paths[0] if paths else "", False, None))
        for n, path in enumerate(good):
            add(proj, path, None if n == 0 else {})
    for r in registered:
        if ok(r["path"]):
            add(repoid.label(r["path"]), r["path"], r)
    return out


def _cut(s):
    s = " ".join(_str(s).split())
    return s if len(s) <= TEXT_MAX else s[:TEXT_MAX - 1] + "…"


def needs_of(run, g, t, held=None):
    """The items of one open run waiting for someone (Contract B v2 NEED): `who` "ve" only for the decision
    `ccbridge task ask-ve` flags in task.json `needs_ve`; every other kind is the orchestrator's queue. `held`: `pause.board_view()`."""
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
    probs, short = problems(g), run.get("steps") or {}       # the node's short name S<n> / C<n> in the text
    for n in probs:
        if n.get("status") == "pending_verification":
            out.append(dict(base, kind="verify", node=_str(n.get("id")) or None,
                            text=_cut(f"{short.get(_str(n.get('id'))) or _str(n.get('id'))} waits for verification: "
                                      f"{_str(n.get('title'))}")))
        elif n.get("status") == "proposed":
            out.append(dict(base, kind="proposal", node=_str(n.get("id")) or None,
                            text=_cut(f"{short.get(_str(n.get('id'))) or _str(n.get('id'))} proposed, waits for accept / reject: "
                                      f"{_str(n.get('title'))}")))
    st = run["status"]
    if st == "held":            # `tasks.HELD`: a token-audit follow-up nobody has started; board.js words this kind
        out.append(dict(base, kind="audit_followup", node=None, text=_cut(
            "token audit: apply safe changes waiting for this repo's orchestrator: `ccbridge task continue " + run["id"] + "`")))
    settled = bool(probs) and all(n.get("status") in SETTLED for n in probs)
    if not any(n["who"] == "orchestrator" for n in out) and (st == "review" or (st in ("plan", "needs_orchestrator") and settled)):
        out.append(dict(base, kind="finish", node=None,
                        text="all problems settled: check the work, then `ccbridge task finish " + run["id"] + "`"))
    elif st in ("needs_orchestrator", "failed_to_start") and not pause.stops(t["jid"], t["jst"], held):
        why = ""
        if t["jid"]:
            res = boardrows.result(t["jid"]) or {}
            why = _str(res.get("why")) or _str((t["meta"] or {}).get("why"))
        why = why or t["jst"] or ""
        text = f"failed to start: {_str(t['d'].get('error'))}" if st == "failed_to_start" else \
            f"job ended ({why}): read `ccbridge digest {t['jid']}`, then continue or finish"
        out.append(dict(base, kind="job_ended", node=None, text=_cut(text)))
    return out


def repos_of(runs, helpers, needs, now, registered=()):
    """One REPO per project with runs, one per other folder of a project's name and one per registered repo no
    project holds (`listed_repos`: the Terminal tab's list too), newest `updated` first (a registered repo without
    runs: its `created_ts`)."""
    today = _day(now)
    by = {}
    for r in runs:
        by.setdefault(r["project"], []).append(r)
    projects = [(p, list(dict.fromkeys(r["repo"] for r in rs if r["repo"]))) for p, rs in by.items()]
    out = []
    for proj, repo, ok, reg in listed_repos(projects, list(registered)):
        row = {"project": proj, "repo": repo, "listable": ok}
        if ok:
            row["term_key"] = termguard.repo_key(repo)
        else:
            row["unlisted"] = termguard.unlisted_why(repo, ok)
        if reg is not None:                            # no runs of its own: what the page needs of a row, all empty
            ts = reg.get("created_ts")
            upd = float(ts) if isinstance(ts, (int, float)) and not isinstance(ts, bool) else 0.0
            if not reg:                                # a project's older folder: next to its project's row
                upd = max((helpers[r["id"]]["updated"] or 0.0 for r in by[proj]), default=0.0)
            out.append((upd, {**row, "runs": 0, "running": 0, "needs": 0, "waiting_on_orchestrator": 0,
                              "updated": iso(upd), "active_plans": [], "last_run": None,
                              "activity": [0] * ACTIVITY_DAYS}))
            continue
        rs = by[proj]                                 # newest created first (runs is sorted)
        act = [0] * ACTIVITY_DAYS
        upd = 0.0
        for r in rs:
            h = helpers[r["id"]]
            upd = max(upd, h["updated"] or 0.0)
            if h["day"]:
                age = (today - h["day"]).days
                if 0 <= age < ACTIVITY_DAYS:
                    act[ACTIVITY_DAYS - 1 - age] += 1
        out.append((upd, {**row,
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


def slots(jobs, states):
    """-> ({running, max}, the names in the jobs folder `jobs`, [(id, meta)] of the live jobs of no task); `states`: the job
    states the build already has."""
    try:
        mx = int(config.load()["max_parallel"])
    except (SystemExit, Exception):      # noqa: BLE001 - a broken config.json must not break the board
        mx = 3
    running, bare = 0, []
    try:
        names = boardrows.places(jobs)
    except OSError:
        names = []
    for jid in names:
        m, st = states.get(jid) or job_state(jid, jobs)
        if st in ACTIVE:
            running += 1
            bare += [] if m.get("task") else [(jid, m)]
    return {"running": running, "max": mx}, names, bare


def forget_plan_views():
    _plan_views.clear()


def plan_views():
    """({orphan plan task ids}, {plan task id: derived owner}: filled by `plan_fields`) of this home, found again
    after `PLAN_TTL` s. Never fails the board: no orphans when the check fails."""
    key, at = str(config.home()), time.monotonic()
    hit = _plan_views.get(key)
    if hit and 0 <= at - hit[0] < PLAN_TTL:
        return hit[1], hit[2]
    from . import orch_owner
    try:
        orphans = {o["plan"] for o in orch_owner.orphans(config.load())}
    except Exception:  # noqa: BLE001 - the orphan check is a view: the board shows the rest
        orphans = set()
    _plan_views[key] = (at, orphans, {})
    return orphans, _plan_views[key][2]


def plan_fields(tid, d, views):
    """{owner, next, orphan} of plan `tid` (task.json `d`) for its run."""
    from . import orch_ident, orch_owner
    orphans, derived = views
    own = d.get("owner")
    if not (isinstance(own, str) and own):
        if tid not in derived:
            derived[tid] = orch_owner.derived_owner(tasks.Task(config.tasks_dir() / tid))[0]
        own = derived[tid]
    seen = orch_ident.shown(own)            # more than one person: whose it is, for the page
    return {**({"owner_shown": seen[:TEXT_MAX]} if seen != own else {}), "owner": own[:TEXT_MAX], "next": orch_owner.next_text(d) or None, "orphan": tid in orphans}


@boardrows.whole
def runs_doc(root, now=None):
    """The runs.json dict (Contract B v2) without "generated" (`webapi.runs_body` adds it)."""
    root = os.path.normpath(config.expand(root))
    board = webparts.board_of(root)
    with board.building:
        return _runs_doc(root, board, time.time() if now is None else now)


def _runs_doc(root, board, now):
    reals, jobs, states = webparts.Reals(), str(config.jobs_dir()), {}
    ts, recs = [], webparts.records(root, reals)
    boardrows.ready([r["jid"] for r in recs if r["jid"]])
    for r, jid in ((r, r["jid"]) for r in recs):
        if jid and jid not in states:
            states[jid] = job_state(jid, jobs)
        meta, jst = states[jid] if jid else (None, None)
        ts.append(dict(r, meta=meta, jst=jst, status=task_status(r["d"], jst)))
    used, names, bare = slots(jobs, states)
    reasons = queued_reasons(ts, bare=bare)
    rows = []
    for t in webparts.newest(ts, reals)[:RUNS_MAX]:
        t["repo"] = reals[t["run"]["repo"]]
        rows.append((dict(t["run"], status=t["status"]), read_graph(f"{root}/{t['run']['id']}/graph.json"), t))
    plans = [dict(t["h"], repo=t["repo"]) for run, _, t in rows if run["kind"] == "plan"]
    plans.sort(key=lambda h: h["created"] or 0.0)
    member = {}
    for run, _, _ in rows:
        if run["kind"] == "plan":
            for tid in run["links"].values():
                member.setdefault(tid, run["id"])
    runs, helpers, needs, held = [], {}, [], pause.board_view()
    views = plan_views() if any(run["kind"] == "plan" for run, _, _ in rows) else None
    board.names.start()
    for run, g, t in rows:
        h = t["h"]
        if run["kind"] == "plan":
            run.update(plan_fields(t["id"], t["d"], views))
        run.update(board.counts.get(run["id"], (g,), lambda: graph_counts(g)))
        run.update(board.names.run(t["id"], run["id"], run["title"]), steps=dict(board.steps.get(
            run["id"], (g, run["kind"], "\n".join(run["links"])), lambda: webparts.step_names(run["kind"], g, run["links"]))))
        if run["kind"] != "plan":
            run["plan"] = run["plan"] or member.get(run["id"]) or member.get(h["tid"])
            if run["plan"] is None:
                run["inferred_plan"] = infer_plan(dict(h, repo=t["repo"]), plans)
        end = (None if run["open"] else h["finished"]) or now       # closed without any date (by hand): until now
        run.update(job=_job(t, now, run["open"], f"{jobs}/{t['jid']}", f"{root}/{run['id']}"), ctx=None, queued_reason=reasons.get(t["id"]), **h["iso"],
                   duration_s=secs(h["created"], end, run["open"]) if h["created"] else None,
                   graph=h["graph"], data=f"/api/run/{run['id']}.json")
        run["labels"], run["links"] = list(run["labels"]), dict(run["links"])
        runs.append(run)
        helpers[run["id"]] = h
        needs += needs_of(run, g, t, held)
    repos = repos_of(runs, helpers, needs, now, registry())
    ps = {}                               # a project's plans in `names.plans_order`, per folder newest first
    for r in runs:
        if r["kind"] == "plan":
            ps.setdefault(r["project"], {}).setdefault(r["repo"], []).append((helpers[r["id"]]["tid"], r["id"], r["open"]))
    for x in repos:                       # several folders of one project: running plans of every folder first
        fs = ps.get(x["project"], {})
        order = [i for path, p in fs.items() for i in board.names.plan_order(path, p)]
        live = {rid for p in fs.values() for _t, rid, o in p if o} if len(fs) > 1 else ()
        x["plan_order"] = sorted(order, key=lambda i: i not in live) if live else order
    usage = usage_people.annotate(webusage.annotate(root, runs, repos, now, reals), root, ts, [t for _run, _g, t in rows], now)
    traceon.annotate(cfg := config.load(), rows, states, ACTIVE, jobs)      # `live` while a job runs, `trace`
    helper_quiet.annotate(cfg, root, rows, jobs, now)
    usage["api"] = billing.board(cfg)         # the usage box: API billing on/off, today's API jobs and spend
    from . import termidle                # it imports this module
    board.counts.end()
    board.steps.end()
    board.forget_gone({f"{jobs}/{n}" for n in names} | {f"{root}/{r['id']}" for r in runs})
    return {"schema": "ccbridge.runs/2", "slots": used, "repos": repos, "runs": runs, "needs": needs,
            "usage": usage, "terminal_waiting": termwait.repo_count(), "terminal_quiet": termidle.quiet_count()}
