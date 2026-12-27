# -*- coding: utf-8 -*-
"""A task's own part of runs.json, from its task.json alone (`webruns` makes the document of them): ids, kind, project,
labels, dates, where its repo is now. `records` gives every task's part, derived again only when its task.json, the
renames (`termalias`) or the time zone changed. Nothing here depends on the time, a process or another run. `Names`:
the runs' short names (`names`), kept while the names index is the same."""
import datetime
import math
import os
import re
import threading
import time

from . import boardrows, config, model_table, names, repoid, repoid_now, small_path, termalias, webcache, webread
from .webread import _list, _str

RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
FINAL = ("done", "abandoned")
ACTIVE = ("starting", "running")
REVIEW_PREFIX = "Independent review"
BOARDS_MAX = 4                   # (ccbridge home, runs root) pairs whose parts are kept; the server has one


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
        return "needs_orchestrator" if st == "stopped" else st     # a race-era `stopped` arm, as a plain task
    if jst in ACTIVE:
        return "running"
    return "review" if jst == "done" else "needs_orchestrator"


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
    """A run's `project`: the name of its task's repo (`repoid.label`), "other" without one."""
    repo = _str(d.get("repo"))
    return repoid.label(repo) if repo else "other"


def board_route(d, tid, root):
    """The run board's hash route to a task (`task.json` data `d`, id `tid`): `#/r/<project>/plan/<id>` for a plan,
    `#/r/<project>/run/<id>` for any other run, with project and id exactly as runs.json gives them."""
    return route_of(project_of(repo_now(d)), kind_of(d), run_name(d, os.path.normpath(config.expand(root))) or tid)


def route_of(project, kind, rid):
    from urllib.parse import quote
    return f"#/r/{quote(project, safe='')}/{'plan' if kind == 'plan' else 'run'}/{quote(rid, safe='')}"


def labels(d, kind):
    out = [] if kind == "plan" else ["worktree" if d.get("worktree") else "checkout"]
    out += [name for key, name in (("allow_labhand", "labhand"), ("mast", "mast"), ("allow_mac", "mac"), ("allow_desktop", "desktop"))
            if d.get(key)]
    out += ["small"] if small_path.is_small(d) else []
    return out


def _created(d):
    return ts_of(d.get("created_ts")) or parse_ts(d.get("created"))


def repo_now(d, renames=None):
    """`d` (a task.json, goal, REQ or idea) with `repo` where that repo is after `ccbridge repo rename` (`termalias`)."""
    repo = d.get("repo")
    now = termalias.current(repo, _created(d), repoid_now.rows() if renames is None else renames)
    now = repoid.main(now) if isinstance(now, str) and now and repoid.further(now) else now        # a further clone: the same row
    return d if now == repo else dict(d, repo=now)


def _day(ts):
    return datetime.datetime.fromtimestamp(ts).date()


def _static(d, tid, root):
    """The fields of a run that need only its task.json: (run dict, helper fields)."""
    name = run_name(d, root) or tid
    kind = kind_of(d)
    repo = _str(d.get("repo"))
    links = d.get("links") if kind == "plan" else None
    links = {k: v for k, v in links.items() if isinstance(k, str) and isinstance(v, str)} \
        if isinstance(links, dict) else {}
    plan = d.get("plan")
    is_open = task_status(d, None) not in FINAL          # a job's state never makes a run done or abandoned
    created = _created(d)
    finished = None if is_open else (parse_ts(d.get("finished")) or parse_ts(d.get("updated")))
    run = {"id": name, "kind": kind, "title": _str(d.get("title")) or tid, "status": None, "open": is_open,
           "project": project_of(d), "repo": repo,
           "worktree": bool(d.get("worktree")), "labels": labels(d, kind),
           "plan": plan if isinstance(plan, str) and plan else None, "inferred_plan": None, "links": links,
           "req": _str(d.get("req")) or None, "after_req": _str(d.get("after_req")) or None}
    if kind != "plan":
        run["model"], run["model_why"] = model_table.columns(d)
    updated = max((x for x in (parse_ts(d.get("updated")), finished, created) if x), default=None)
    return run, {"id": name, "tid": tid, "created": created, "finished": finished, "updated": updated,
                 "day": _day(created) if created else None, "iso": {"created": iso(created), "updated": iso(updated),
                                                                    "finished": iso(finished)},
                 "graph": route_of(run["project"], kind, name)}


class Board:
    """What is kept between builds of one board: the tasks' parts (`records`) and values compared by identity."""
    def __init__(self):
        self.tasks, self.same = webcache.Parts(), {}
        self.lock = threading.Lock()                # of both: held while the tasks are read, not for a whole build
        self.building = threading.Lock()            # a whole `webruns.runs_doc`; of what follows
        self.counts = webcache.Parts()              # run id -> its graph's counts
        self.steps = webcache.Parts()               # run id -> its steps' / checks' short names (`step_names`)
        self.names = Names()                        # short names of the runs and the plans' order
        self.dirs = set()                           # the job and run folders the last build read (`forget_gone`)

    def forget_gone(self, dirs):
        """The build read files of the folders `dirs`: what is cached of any other one is dropped."""
        gone, self.dirs = self.dirs - dirs, dirs
        webread.forget(gone)


_boards, _boards_lock = {}, threading.Lock()


def board_of(root):
    """The `Board` of this ccbridge home and runs root (normalised)."""
    key = (str(config.home()), root)
    with _boards_lock:
        b = _boards.pop(key, None) or Board()
        _boards[key] = b                            # the last one used is the last one dropped
        while len(_boards) > BOARDS_MAX:
            del _boards[next(iter(_boards))]
    return b


class Reals(dict):
    """realpath of each repo path, once per build (a link may point elsewhere at the next one); None: not a path."""
    def __missing__(self, path):
        try:
            r = os.path.realpath(path) if path else ""
        except (OSError, ValueError):
            r = None
        self[path] = r
        return r


def records(root, reals):
    """[_record] of every readable task.json (unreadable ones skipped), by task id. Read-only for the caller."""
    base, names, read = str(config.tasks_dir()), boardrows.task_ids(), boardrows.task_reader()
    board, out = board_of(root), []
    renames, zone = repoid_now.merged(termalias.renames()), time.localtime()
    zone = f"{zone.tm_zone} {zone.tm_gmtoff}"       # the dates in a part are local time
    with board.lock:
        renames = webcache.same(board.same, "renames", renames)
        for name in names:
            if not RUN_ID.fullmatch(name):
                continue
            d = read(name)
            if d is None:
                continue
            repo = d.get("repo") if renames else None             # without renames its real path plays no part
            real = reals[repo] if isinstance(repo, str) else None
            out.append(board.tasks.get(name, (d, renames, real, zone), lambda: _record(d, name, root, renames)))
        gone = board.tasks.end()
    webread.forget(f"{base}/{name}" for name in gone)
    return out


def _record(d, tid, root, renames):
    """A task's part of the document, from its task.json alone: {id, d (`repo`: where it is now, `repo_now`), jid,
    run, h}; `run` (None: a shape no ccbridge writes, not shown) has every field of `_static`."""
    d = repo_now(d, renames)
    jl = [j for j in _list(d.get("jobs")) if isinstance(j, str)]
    try:
        run, h = _static(d, tid, root)
    except (TypeError, ValueError, AttributeError, KeyError, OverflowError, OSError):
        run = h = None
    return {"id": tid, "d": d, "jid": jl[-1] if jl else None, "run": run, "h": h}


def newest(recs, reals):
    """The records the board shows, newest first; of two dossiers naming one run dir the newest. A repo that
    is no path at all (`reals` None) is a shape no ccbridge writes, too."""
    rows = sorted((r for r in recs if r["run"] is not None and reals[r["run"]["repo"]] is not None),
                  key=lambda r: (r["h"]["created"] or 0.0, r["run"]["id"]), reverse=True)
    seen, out = set(), []
    for r in rows:
        if r["run"]["id"] not in seen:
            seen.add(r["run"]["id"])
            out.append(r)
    return out


# --- short names (`names`: the single source; nothing here makes a name) -------------------------------------------
class Names:
    """The runs' short names (`ref`, `label`, `label_repo`) and the plans' order per repo, kept while the names index
    is the same object (`names.index` builds it again only when its store or the rename files changed): a build that
    finds it unchanged reads no file and no dossier for a name. A run not numbered yet: its id (`names.label`)."""
    def __init__(self):
        self.ix, self.runs, self.order = None, {}, {}

    def start(self):
        """Once per build: the index now (four stats); another one -> everything made of the old one forgotten."""
        try:
            ix = names.index()
        except Exception:  # noqa: BLE001 - a broken names store must not break the board: ids, as before numbering
            ix = None
        if ix is not self.ix:
            self.ix, self.runs, self.order = ix, {}, {}

    def run(self, tid, rid, title):
        """{ref, label, label_repo} of task `tid` (run `rid`); an unnumbered one's again when its title changed."""
        hit = self.runs.get(tid)
        if hit is None or (hit[0] is not None and hit[0] != title):
            numbered = bool(self.ix) and tid in self.ix["info"]
            try:
                f = {"ref": names.ref(tid) if numbered else rid, "label": names.label(tid),
                     "label_repo": names.label(tid, repo=True)}
            except Exception:  # noqa: BLE001 - as `start`
                f = {"ref": rid, "label": None, "label_repo": None}
            hit = self.runs[tid] = (None if numbered else title, f)
        return dict(hit[1])

    def plan_order(self, repo, plans):
        """Run ids of `repo`'s plans in `names.plans_order` (running first, then the newest P first), then the ones
        not numbered yet as given; `plans`: [(task id, run id, open)] of that repo, made again only when one changed."""
        key = (repo, tuple(plans))
        hit = self.order.get(repo)
        if hit is None or hit[0] != key:
            rid = {tid: r for tid, r, _o in plans}
            try:
                ids = [rid[t] for t in names.plans_order(repo) if t in rid] if self.ix else []
            except Exception:  # noqa: BLE001 - as `start`
                ids = []
            hit = self.order[repo] = (key, ids + [r for _t, r, _o in plans if r not in ids])
        return list(hit[1])


def step_names(kind, g, links):
    """{ledger node id: short name} of a run's checklist problems (and a plan's linked steps): a plan's steps `S<n>`
    (`names.step_label`), a task's checklist problems `C<n>` (`names.check_label`)."""
    short = names.step_label if kind == "plan" else names.check_label
    ids = [n.get("id") for n in webread.problems(g)] + list(links)
    return {i: short(i) for i in ids if isinstance(i, str) and i}
