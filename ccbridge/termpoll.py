# -*- coding: utf-8 -*-
"""The Terminal tab's one poll (`GET /api/term/panes?repo=K`, every 15 s while a repo is open): the panes' entries
plus `repos_version`, a cheap fingerprint of the repo registry files, so the page re-reads the repo list only when a
pane created, renamed or deleted a repo (no poll of its own: Ve does not want a fast timer), `waiting`, every
repo's Claude panes that wait for Ve's answer (`termwait.all_waiting`: {key: [{pane, kind, at}]}), and `quiet`, each
repo's quiet state as of `termidle`'s last look: {key: null | {"kind": "done"|"waiting", "since", "open_tasks", "open_reqs", "asks"}} for
the asked repo and every one with a running Claude pane (a key not in it: null), and `running`, what runs per repo of
the repo list (`termidle.running`: {key: counts}; a key not in it: nothing known to run), and `slots`, the state of
each repo's own panes (`slots`: {key: {"0".."6": word}}: the repo list's marks and the pane headers' word), and
`names`, the titles of the Claude panes among them (`names_of`: the repo list's lines).

While no repo is open the page asks `GET /api/term/panes?markers=1` instead (same rules): the markers alone.

`repos_version` = sha1 of (st_ino, st_size, st_mtime_ns) of `term/repos.json` (create / rename / delete rewrite it
atomically) and `term/rename_status.json` (renaming / failed / renamed / deleting records): two `stat` calls, no
directory walk, no git, no JSON parse. It also rides on the 404 of a repo that is gone (the open repo was renamed or
deleted): the page re-reads the list and follows a rename (`renamed_from`). Standard library only."""
import contextlib
import functools
import hashlib
import os
import re
import time

from . import boardpages, config, eureka_ids, eureka_names, jobs, names, names_store, orch_base, orch_ident, proctree, repoid, termclose, termctx, termidle, \
    tasks, termrestart, termscan, termsess, termwait, webparts, webread


def repos_version():
    """A short opaque string that changes whenever a repo registry file is replaced or rewritten; never raises."""
    parts = []
    try:
        from . import termrepos
        paths = (termrepos.registry_path(), termrepos.status_path())
    except Exception:  # noqa: BLE001 - no registry (termrepos missing): one constant version
        paths = ()
    for p in paths:
        try:
            st = os.stat(p)
            parts.append(f"{st.st_ino}:{st.st_size}:{st.st_mtime_ns}")
        except OSError:
            parts.append("-")
    return hashlib.sha1("|".join(parts).encode()).hexdigest()[:16]


def _one_look(answer):
    """The whole poll at one look at the names (`names.looking`); a config that cannot be read: without."""
    @functools.wraps(answer)
    def run(*args, **kw):
        try:
            look = names.looking()
        except (Exception, SystemExit):  # noqa: BLE001 - as `pane_name`: the poll goes on
            look = contextlib.nullcontext()
        with look:
            return answer(*args, **kw)
    return run


def answer(key, markers, repos, person=None):
    """(status, doc) of GET /api/term/panes for `person`. The panes are live processes: a store that is away takes their names, not them."""
    def make():
        rows = repos()
        return markers_answer(rows, person) if markers and not key else panes_answer(key, {r["key"]: r["path"] for r in rows}.get, rows, person)
    try:
        return boardpages.run(make, lane=boardpages.PANES, page=False)
    except orch_base.OrchestratorError as e:            # `store.Down`, and no list kept yet
        return 503, {"error": str(e)}


@_one_look
def markers_answer(listing, person=None):
    """(status, doc) of `GET /api/term/panes?markers=1`; `listing`: the repo list ([{"key", "path"}]);
    `person` (here and below): whose panes these are, default whose process this is."""
    return 200, {"repos_version": repos_version(), "waiting": eureka_waiting(termwait.all_waiting(), listing, me=person),
                 "quiet": termidle.states(),
                 "running": termidle.running(listing), **slots_and_names(listing, person)}


@_one_look
def panes_answer(key, repo_path, listing=(), person=None):
    """(status, doc) of `GET /api/term/panes?repo=key`; `repo_path(key)` -> the repo's path or None; `listing`: the
    repo list, for `running`."""
    if not key:
        return 400, {"error": "repo required"}
    rp = repo_path(key)
    if rp is None:
        return 404, {"error": "unknown repo", "repos_version": repos_version()}
    try:
        with termscan.one_table():                        # one `ps` however many stale panes
            panes = [termctx.pane_entry(key, rp, p) for p in termsess.listed(key)]
            idle = {w["pane"]: w for w in termwait.no_watch(key)}
    except (termsess.TermError, OSError) as e:
        return 500, {"error": f"{type(e).__name__}: {e}"[:300]}
    for e in panes:
        e.update(pane_title(rp, e.get("pane"), person))
        if e.get("pane") in idle:                         # its own ended or waiting task, and nothing wakes it
            e["no_watch"] = {k: idle[e["pane"]][k] for k in ("since", "tasks")}
    return 200, {"repo": key, "panes": panes, "plan_labels": plan_labels(rp), "repos_version": repos_version(),
                 "waiting": eureka_waiting(termwait.all_waiting(), listing, {key: rp}, person),
                 "quiet": dict({key: None}, **termidle.states()),
                 "running": termidle.running(listing), **slots_and_names([{"key": key, "path": rp}, *listing], person)}


def slots_and_names(listing, person=None):
    s = slots(listing)
    return {"slots": s, "names": names_of(listing, s, person)}


def names_of(listing, slots, person=None):
    """{repo key: {pane: {"name", "plans"}}} of the Claude panes in `slots`, named as their cards are (`pane_title`: what
    `names` caches, no dossier read when nothing changed); a pane without a name is left out. Never raises."""
    out = {}
    for r in listing:
        key, rp = r.get("key"), r.get("path")
        if key in out or key not in slots or not isinstance(rp, str) or not rp:
            continue
        got = {p: n for p in slots[key] if p != "0" for n in [pane_title(rp, int(p), person)] if n}
        if got:
            out[key] = got
    return out


def slots(listing):
    """{repo key: {pane: word}} of the repos of `listing` that have panes: the terminal ("0") "open" while it runs; a
    Claude pane that exists "working" (its turn or a subagent runs), "idle", "running" (no hook record: unknown) or
    "stopped". Who waits for Ve is `waiting`'s. Small files, read again only when they changed,
    and the pid check, no process; never raises."""
    out = {}
    for r in listing:
        key, got = r.get("key"), {}
        if not isinstance(key, str) or key in out:
            continue
        for p in (*termclose.CLAUDE, 0):
            try:
                if p and not termclose.exists(key, p):
                    continue
                d = termsess.pane_path(key, p)
                runs = termwait.alive(webread.read_json(str(d / "state.json")) or {}, ps=False)
                act = p and runs and webread.read_json(str(d / "activity.json"))
                if p or runs:
                    got[str(p)] = ("open" if not p else "stopped" if not runs else "running" if not act else
                                   "working" if act.get("agents") or termrestart._turn(act) else "idle")
            except (OSError, ValueError, termsess.TermError):
                pass
        if got:
            out[key] = got
    return out


def eureka_waiting(waiting, listing, more=None, me=None):
    """`waiting` with "label" = the Eureka's name (`eureka_names.name`) on each waiting pane 7 of a repo whose path
    `listing` ([{"key", "path"}]) or `more` ({key: path}) gives (the repo list's marker names it); nothing else read."""
    paths = dict(more or {})
    for key, ws in waiting.items() if isinstance(waiting, dict) else ():
        for w in ws if isinstance(ws, list) else ():
            if not (isinstance(w, dict) and w.get("pane") == 7):
                continue
            if key not in paths:
                paths.update((r.get("key"), r.get("path")) for r in listing if isinstance(r, dict))
            try:
                if isinstance(paths.get(key), str) and paths[key]:
                    w["label"] = eureka_names.name(paths[key], None, me=me)
            except Exception:  # noqa: BLE001 - the marker then says "pane 7"
                pass
    return waiting


_JOINED = re.compile(r"^P[0-9]+(?: \+ P[0-9]+)+$")
PLANS_MAX = 200


def _repo_name(rp):
    """The repo's name as identities carry it (`orch_ident.pane_of_dir`: basename of the realpath). `names` gets the
    name, never the path: a path lookup reads the rename record on every call, the name only the cached index."""
    real = os.path.realpath(rp)
    return os.path.basename(real) or real


def _plans_of(rp):
    """The name, for `names.plans_order`; the path where a name says too little: a further clone, or two repositories of that name."""
    name = _repo_name(rp)
    return rp if repoid.further(rp) or repoid.name(rp) != name or len(repoid.named(name)) > 1 else name


def pane_name(rp, pane, person=None):
    """What the Home page calls a pane (the Terminal: `pane_title`): {"name", "plans"} of an orchestrator pane (1-6: `<repo>/p<N>`, 7: `<repo>/eureka`, the identity `orch_ident`
    gives it), from `names` (index + task.json files, each cached by its stat): `name` = `owner_label` with its plan's
    whole title (`_uncut`: the page cuts what has no room), plans []. Two or more open plans: the one it works on now
    (`_works_on`) and how many more ("P2: <title> +2"), `plans` = the full labels of all of them. The shell (0) and
    anything unknown: {} (the page keeps its own title). An Eureka pane (7, `e:<owner>`): `eureka_names.pane_name`,
    plans []. Never raises (a names failure: no name)."""
    if pane == 7 or eureka_ids.is_owned(pane):
        try:
            return {"name": eureka_names.pane_name(rp, pane, me=person), "plans": []}
        except Exception:  # noqa: BLE001 - as below: the page keeps its title
            return {}
    if not isinstance(pane, int) or not 1 <= pane <= 7:
        return {}
    repo = _repo_name(rp)
    try:
        ident = orch_ident.pane_name(repo, pane, person)
        name = names.owner_label(ident, me=person)
        if _JOINED.match(name):
            return _several(ident, repo)
        return {"name": _uncut(name, ident, person), "plans": []}
    except Exception:  # noqa: BLE001 - a broken store / dossier must not break the poll: the page keeps its title
        return {}


# C0, DEL, C1; the characters that set or override a direction; line separators; lone surrogates
_CTRL = re.compile("[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069\ud800-\udfff]")


def _clean(title):
    """A plan's title on one line, control and direction characters removed: anybody's text in the page."""
    return " ".join(_CTRL.sub("", " ".join(str(title or "").split())).split())


def _unread():
    """Is there a plan record that is there but could not be read (store off: `names` takes it for no record; store on
    raises)? Asked after `names.owned_live`, of what that call cached: no file is read. A plan whose folder is gone is none."""
    if tasks.on():
        return False
    ix, root = names.index(), str(config.tasks_dir())
    if ix["unread"]:
        return True
    for tid, i in ix["info"].items():
        if i["kind"] != "plan":
            continue
        st, d = names._dossiers.get(tid) or (None, None)
        if d:
            continue
        if st:                          # there, and not a dossier
            return True
        try:
            os.stat(f"{root}/{tid}/task.json")
        except (FileNotFoundError, NotADirectoryError):
            continue                    # deleted
        except OSError:                 # its folder may not be entered
            return True
        return True                     # there again since the look: the next poll reads it
    return False


def pane_title(rp, pane, person=None):
    """{"name", "plans"} of a pane's card and its line in the repo list. A Claude pane (1-6): "<n> · <plan's title>", of
    several open plans the one it works on (`_works_on`) and " +<how many more>", with none "<n> · free"; `plans`: every
    open plan's number and whole title (the tooltip), each with its repository when one is not the pane's. Any other pane:
    `pane_name`. One look at what `names` caches, no process; never raises (a names failure or a plan record that cannot
    be read: {}, never "free")."""
    if type(pane) is not int or not 1 <= pane <= 6:
        return pane_name(rp, pane, person)
    try:
        home = _repo_name(rp)
        ident = orch_ident.pane_name(home, pane, person)
        owned = names.owned_live(ident)
        if not owned:
            return {} if _unread() else {"name": f"{pane} · free", "plans": []}
        rows = dict(owned)
        try:
            on = rows[_works_on(ident, list(rows))] if len(owned) > 1 else owned[0][1]
        except Exception:  # noqa: BLE001 - a garbled dossier or job: the first plan, the list stays
            on = owned[0][1]
        mixed = any(i["repo"] != home for i in rows.values())
        tips = []
        for _tid, i in owned:
            title = _clean(i["title"])
            tips.append((f"{_clean(i['repo'])} " if mixed else "") + i["plan"] + (f": {title}" if title else ""))
        more = f" +{len(owned) - 1}" if len(owned) > 1 else ""
        return {"name": _fit(f"{pane} · {_clean(on['title']) or on['plan']}", more), "plans": tips}
    except Exception:  # noqa: BLE001 - a broken store / dossier must not break the poll: the page keeps its title
        return {}


_shown = {}     # pane identity -> the plan its name carried at the last look


def _several(ident, home):
    """`pane_name` of a pane with two or more open plans. A plan of another repository than the pane's (`home`) has its
    repository's name before it; in `plans`, where repositories mix, every label names its own."""
    owned = names.owned_live(ident)
    rows = dict(owned)
    mixed = any(i["repo"] != home for i in rows.values())
    plans = [names.label(t, repo=mixed) for t, _i in owned]
    try:
        i = rows[_works_on(ident, list(rows))]
    except Exception:  # noqa: BLE001 - a garbled dossier or job: the first plan, the list stays
        i = owned[0][1]
    title = " ".join(str(i["title"]).split())
    head = (f"{i['repo']} " if i["repo"] != home else "") + i["plan"] + (f": {title}" if title else "")
    more = len(owned) - 1                                   # 0: the others ended since the name was looked up
    if not more:
        return {"name": head, "plans": []}
    return {"name": _fit(head, f" +{more}"), "plans": plans}


NAME_MAX = 200          # the page keeps this much of a name (`term_base.str200`: UTF-16 units)


def _fit(head, tail):
    """head + tail, `head` cut with "…" so that the page's cut leaves `tail` whole."""
    units = lambda s: len(s.encode("utf-16-le", "surrogatepass")) // 2  # noqa: E731
    if units(head + tail) <= NAME_MAX:
        return head + tail
    head = head[:NAME_MAX]
    while units(head + "…" + tail) > NAME_MAX:
        head = head[:-1]
    return head.rstrip() + "…" + tail


def _works_on(ident, plans):
    """The plan of `plans` (ids by number) worked on now: the latest start among the jobs that run, else the latest
    change (`_rank`), else the first. The last answer stays until another plan is strictly ahead."""
    ranks = {p: _rank(work) for p, work in names.works_of(plans).items()}
    best, was = max(plans, key=ranks.get), _shown.get(ident)        # max: of equals the lowest number
    if was in ranks and not ranks[best] > ranks[was]:
        best = was
    _shown[ident] = best
    return best


def _rank(work):
    """`work`: a plan's (`names.works_of`). (start of the latest job of its tasks and reviews that runs, 0) or, none running, (0, when one of them
    last changed or had its job end); (0, 0): nothing known."""
    start = changed = 0
    for _tid, d in work:
        at = d.get("updated") or d.get("created")
        changed = max(changed, (isinstance(at, str) and _when(at)) or 0)
        jl = d.get("jobs")
        if d.get("status") in names_store.FINAL or not isinstance(jl, list) or not jl or not isinstance(jl[-1], str):
            continue                                            # one job at a time: the last one
        folder = f"{config.jobs_dir()}/{jl[-1]}"
        m = jobs.Job(folder).meta if tasks.on() else webread.read_json(f"{folder}/meta.json")
        if not m:
            continue
        if m.get("status") in jobs.ACTIVE and _runs(folder, m):
            start = max(start, webparts.ts_of(m.get("started_ts")) or webparts.ts_of(m.get("created_ts")) or 0)
        else:
            changed = max(changed, webparts.ts_of(m.get("ended_ts")) or 0)
    return (start, 0) if start else (0, changed)


_when = functools.lru_cache(maxsize=16384)(webparts.parse_ts)


def _runs(folder, m):
    """A job recorded as active still runs: its runner lives (before it has one: its starter does, or it is seconds
    old). Asks the kernel about the pid only, never `ps`."""
    pid = webread.read_pid(f"{folder}/runner.pid") or m.get("runner_pid")
    if not pid:
        if m.get("status") != "starting":
            return False
        if time.time() - (webparts.ts_of(m.get("created_ts")) or 0) < 20:
            return True
        pid = m.get("starter_pid")
    if type(pid) is not int or pid <= 1:
        return False
    try:
        proctree.probe(pid)
    except (OSError, OverflowError):
        return False
    return True


_ONE = re.compile(r"^(?P<done>✓ )?(?:(?P<repo>.+?) )?(?P<p>P[0-9]+): ")


def _uncut(name, ident, me=None):
    """`owner_label` cuts a title at 60 characters; the pane's name has all of it. In doubt: `name`."""
    if not name.endswith("…"):
        return name
    m = _ONE.match(names.owner_label(ident, repo=True, me=me))
    try:
        title = names.index()["info"][names.resolve(m.group("p"), repo=m.group("repo"))]["title"] if m else ""
    except Exception:  # noqa: BLE001 - two repos of one name: the short name is still right
        title = ""
    return f"{m.group('done') or ''}{m.group('p')}: {' '.join(title.split())}" if title else name


def plan_labels(rp):
    """The Terminal plans panel's rows: [{"id", "label": "P<n>: <title>"}] of the repo in `names.plans_order` (running
    first, then newest P first), at most PLANS_MAX; a names failure: []."""
    try:
        return [{"id": t, "label": names.label(t)} for t in names.plans_order(_plans_of(rp))[:PLANS_MAX]]
    except Exception:  # noqa: BLE001 - the poll goes on; the panel then shows the board's titles
        return []
