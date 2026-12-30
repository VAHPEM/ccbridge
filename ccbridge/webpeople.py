# -*- coding: utf-8 -*-
"""What of runs.json depends on who reads it (`webruns.runs_doc`): a plan's owner as this person sees it and which plans are orphans
to them, whose each run is, and `me`, by which the pages show the filter Mine / All and leave out what this person may not do (`people`: false: config `people_page` is off).
`mark` adds the last two only while there is more than one person: with one, the document is what it was. Also `viewing`: the
store's reads of a request answer as its person sees them. Standard library only."""
import contextlib
import time

from . import config, orch_ident, tasks

PLAN_TTL = 15.0                   # s: orphans / derived owners found again at most this often (silences are minutes)
TEXT_MAX = 200
OPEN_KEEP = 60.0                  # s: a page the store let this person see so lately stays open when the store goes away
OPEN_MAX = 500
_open = {}                        # (home, person, id) -> when the store last said "not somebody else's private one" (monotonic)
_plan_views = {}                  # (home, person) -> (monotonic time, {orphan plan task ids}, {plan task id: derived owner})


@contextlib.contextmanager
def viewing(person):
    """Within it, in this thread, what the store reads is what `person` may see (private repositories), whoever's process this is."""
    if not tasks.on():
        yield
        return
    from . import store_tasks
    was, store_tasks._now.who = store_tasks._now.who, person
    try:
        yield
    finally:
        store_tasks._now.who = was


def place(person, rid):
    """Where the store has `rid`, a task, a plan or the run of one (its run's folder may have another name), for `person` now
    (`store_people.place`), and what that says of their lists. "shut": in a private repository of somebody else; its page says so (403) instead of "no such". When
    the store cannot be asked: (None, None) for a page it let this person see within the last `OPEN_KEEP` s, and on while that page keeps
    asking (a repository becomes private only in the store); StoreError for every other one, never "open". Store off: the same."""
    if not tasks.on():                      # without the store no repository is anybody's own
        return None, None
    from . import store, store_people, store_tasks
    key, at = (str(config.home()), person, rid), time.monotonic()
    try:
        where, sight = store_people.place(store_tasks._Rows(), person, rid)
    except store.StoreError:
        seen = _open.get(key)
        if seen is None or at - seen > OPEN_KEEP:
            raise
        where = sight = None
    _open.pop(key, None)                    # the newest last
    if where != "shut":
        _open[key] = time.monotonic()
        for old in list(_open)[:-OPEN_MAX]:
            _open.pop(old, None)
    return where, sight


def viewer():
    """Whom the store's reads of this thread are for, when a request says it (`viewing`); None: this process's person, or files."""
    if not tasks.on():
        return None
    from . import store_tasks
    return store_tasks._now.who


def forget_plan_views():
    _plan_views.clear()


def plan_views(person):
    """({orphan plan task ids}, {plan task id: derived owner}: filled by `plan_fields`) of this home as `person` sees them, found again
    after `PLAN_TTL` s. Never fails the board: no orphans when the check fails."""
    key, at = (str(config.home()), person), time.monotonic()
    hit = _plan_views.get(key)
    if hit and 0 <= at - hit[0] < PLAN_TTL:
        return hit[1], hit[2]
    from . import orch_owner
    try:
        orphans = {o["plan"] for o in orch_owner.orphans(config.load(), pid=person)}
    except Exception:  # noqa: BLE001 - the orphan check is a view: the board shows the rest
        orphans = set()
    _plan_views[key] = (at, orphans, {})
    return orphans, _plan_views[key][2]


def plan_fields(tid, d, views, person=None):
    """{owner, next, orphan} of plan `tid` (task.json `d`) for its run."""
    from . import orch_owner
    orphans, derived = views
    own = d.get("owner")
    if not (isinstance(own, str) and own):
        if tid not in derived:
            derived[tid] = orch_owner.derived_owner(tasks.Task(config.tasks_dir() / tid))[0]
        own = derived[tid]
    seen = orch_ident.shown(own, me=person)            # more than one person: whose it is, for the page
    return {**({"owner_shown": seen[:TEXT_MAX]} if seen != own else {}), "owner": own[:TEXT_MAX], "next": orch_owner.next_text(d) or None, "orphan": tid in orphans}


def other(run, person):
    """The person whose `run` (one of runs.json) is, when that is somebody else than `person`; else None, always with one person."""
    who = run.get("person", person)
    return who if who != person else None


def whose(run, owners):
    """The person whose `run` is: its plan's owner's, else its own owner's. `owners`: {a task's id, and its run's (the
    folder may have another name): the owner its task.json names}."""
    own = owners.get(run.get("plan")) if run["kind"] != "plan" else run.get("owner")
    return orch_ident.person_of(own or owners.get(run["id"]))


def closed(doc, person):
    """`doc` without the name of a repository that is private to somebody else. Its tasks are no rows for `person` already; this is one without a
    task, known by a conversation or an entry of the Terminal's list alone. What it used still counts in the sums, under "other". StoreError when the
    store cannot say it: no page, never the name."""
    if not tasks.on():
        return doc
    from . import repoid, store_repos, websums
    usage, ids = doc["usage"], {}
    paths = {r.get("repo") or "" for r in (*doc["repos"], *usage["other_repos"])} - {""}
    asked = {x for p in paths for x in (p, repoid.key(p))} | {r["repo"] for p in usage.get("people") or () for r in p["repos"] if r.get("repo")}
    shut = set(store_repos.closed_to(sorted(asked), person)) if asked else set()
    if not shut:
        return doc

    def hidden(row):
        path = row.get("repo") or ""
        if path not in ids:
            ids[path] = bool(path) and (path in shut or repoid.key(path) in shut)
        return ids[path]
    gone = {n for r in (*doc["repos"], *usage["other_repos"]) if hidden(r) for n in (r["project"], repoid.name(r["repo"]), repoid.label(r["repo"]))}
    repos, others = ([r for r in rows if not hidden(r)] for rows in (doc["repos"], usage["other_repos"]))
    names = {r["project"] for r in (*repos, *others)}
    usage = dict(usage, other_repos=others, by_repo=[r for r in usage["by_repo"] if r["project"] in names])
    if "people" in usage:
        people = []
        for row in usage["people"]:
            stay, rest = [], []
            for r in row["repos"]:
                (rest if r["repo"] in shut or not r["repo"] and r["name"] in gone or r["name"] == "other" and not r["repo"] else stay).append(r)
            if rest:
                sums = {}
                for r in rest:
                    for w in r.keys() - {"repo", "name"}:
                        websums.merge(sums.setdefault(w, websums.empty()), r[w])
                stay.append({"repo": "", "name": "other", **sums})
            people.append(dict(row, repos=stay))
        usage["people"] = people
    return dict(doc, repos=repos, usage=usage)


def mark(doc, person, owners):
    """`doc` with `me`, each run's `person`, and only this person's own questions in `needs`; unchanged with one person."""
    from . import boardpeople
    me = boardpeople.me(person)
    if me is None:
        return doc
    if not config.load()["people_page"]:
        me = dict(me, people=False)                             # the page is switched off
    elif person == orch_ident.FIRST:
        from . import people_alerts
        people_alerts.met()
    of = {}
    for run in doc["runs"]:
        of[run["id"]] = run["person"] = whose(run, owners)
    doc["needs"] = [n for n in doc["needs"] if n.get("who") != "ve" or of.get(n.get("run"), person) == person]
    for repo in doc["repos"]:
        repo["needs"] = sum(n["project"] == repo["project"] and n["who"] == "ve" for n in doc["needs"])
    return dict(doc, me=me)
