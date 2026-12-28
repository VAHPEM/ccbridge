# -*- coding: utf-8 -*-
"""Where the run board's pages get tasks, jobs, books, merge logs and Eureka's records: the files (config `store` off, as ever) or the tables
(on, `store_board.py`; docs/design/STORE.md row 4). The page builders (`webparts`, `webruns`, `boardfacts`, `webplans`, `mapfacts`, `webeureka`)
ask here and give the same document either way. What it gives is shared and the same object while nothing changed: read only.

`page()` stands around the making of one page. Store off: nothing. On: `watch_round.page`, one look for all its questions, and a server that is
away is a `store.StoreError` at its end, never an empty page."""
import contextlib
import functools
import json
import os

from . import config, tasks, watch_round
from .mapread import entries
from .webread import read_json

KINDS = {"goals": ("goal", "goal.json"), "reqs": ("req", "req.json"), "ideas": ("idea", "idea.json")}


def _rows():
    from . import store_board               # only with the store on
    return store_board


def page(wait=False):
    return watch_round.page(wait) if tasks.on() else contextlib.nullcontext()


def whole(make):
    """The function `make` as one page, which waits for the store as a command does."""
    @functools.wraps(make)
    def run(*a, **k):
        with page(True):
            return make(*a, **k)
    return run


# --- tasks -------------------------------------------------------------------------------------------------------------
def task_ids():
    """Every task, plan and review there is for this person, sorted (files: every name in the folder)."""
    return list(_rows().tasks()) if tasks.on() else entries(config.tasks_dir())


def task(tid):
    """A task's document, None without a readable one."""
    return _rows().tasks().get(tid) if tasks.on() else read_json(f"{config.tasks_dir()}/{tid}/task.json")


def task_reader():
    """`task` for a loop over many: where the rows or files are is asked once, not for each."""
    if tasks.on():
        return _rows().tasks().get
    base = str(config.tasks_dir())
    return lambda tid: read_json(f"{base}/{tid}/task.json")


def away(run):
    """The run belongs to a task that is hidden or in somebody else's private repository. (Files: such a task's record is gone.)"""
    return tasks.on() and _rows().away(run)


def log(tid):
    """-> (what changes with it, a function that gives the text) of a task's decisions book; None without one."""
    if tasks.on():
        got = _rows().log(tid)
        return got and (got[0], lambda: got[1])
    return _book(str(config.tasks_dir() / tid / "decisions.md"))


def log_reader():
    """`log` for a loop over many, as `task_reader`."""
    if tasks.on():
        return log
    base = str(config.tasks_dir())
    return lambda tid: _book(f"{base}/{tid}/decisions.md")


def _book(p):
    try:
        st = os.stat(p)
    except OSError:
        return None

    def read():
        with open(p, encoding="utf-8", errors="replace") as fh:
            return fh.read(4 * 1024 * 1024)
    return (st.st_mtime_ns, st.st_size, st.st_ino), read


# --- jobs --------------------------------------------------------------------------------------------------------------
def ready(ids=None):
    """Before a loop over the jobs `ids` (None: all): the store is asked once for them."""
    if tasks.on():
        _rows().ready(ids)


def job_ids():
    """The jobs of this person's lists, sorted."""
    return _rows().job_ids() if tasks.on() else entries(config.jobs_dir())


def places(folder):
    """The names among which are all jobs that take one of the machine's places, whoever's; `folder`: the jobs folder."""
    if tasks.on():
        return _rows().live_ids()
    try:
        return os.listdir(folder)
    except OSError:
        return []


def away_jobs():
    """The jobs that run, or belong to no task, and are on none of this person's lists (`store_holds.away`): they count, no page says their ids."""
    return _rows().away_jobs() if tasks.on() else frozenset()


def meta(jid, folder=None):
    return _rows().meta(jid) if tasks.on() else read_json(f"{folder or config.jobs_dir()}/{jid}/meta.json")


def meta_reader(ids, folder):
    """`meta` for a loop over many, as `task_reader`; `ids`: the store is asked once for them (`ready`)."""
    if tasks.on():
        return _rows().meta_reader(ids)
    return lambda jid: read_json(f"{folder}/{jid}/meta.json")


def result_reader(ids, folder):
    """`result` for a loop over many, as `meta_reader`."""
    if tasks.on():
        return _rows().meta_reader(ids, results=True)
    return lambda jid: read_json(f"{folder}/{jid}/result.json")


def sight():
    """`store_people.sight_of` this person's lists in the page's look; None: files."""
    return _rows().sight() if tasks.on() else None


def result(jid):
    return _rows().result(jid) if tasks.on() else read_json(f"{config.jobs_dir()}/{jid}/result.json")


def said(since, kinds=("needs-ve",)):
    """The `ccbridge log` lines of `kinds` written since `since`. Store on only: the day files' readers read them themselves."""
    return _rows().said(since, kinds)


# --- the merge queue, Eureka ---------------------------------------------------------------------------------------------
def eureka(kind):
    """[(its folder's name, the document)] of "goals", "reqs" or "ideas"; files: in no order, unreadable ones left out."""
    if tasks.on():
        return [(d["id"], d) for d in _rows().eureka(KINDS[kind][0])]
    base = config.home() / "eureka" / kind
    got = ((n, read_json(str(base / n / KINDS[kind][1]))) for n in entries(base))
    return [(n, d) for n, d in got if d is not None]


def req_text(rid, name, most=None):
    """(a text file of a REQ, whether `most` cut its beginning off): its last `most` bytes. None: there is none."""
    if tasks.on():
        got = _rows().req_files().get((rid, name))
        raw = None if got is None else got.encode("utf-8")
        return None if raw is None else (raw[-most:] if most else raw, bool(most) and len(raw) > most)
    try:
        with open(config.home() / "eureka" / "reqs" / rid / name, "rb") as fh:
            start = fh.seek(max(0, fh.seek(0, os.SEEK_END) - most)) if most else 0
            return fh.read(most) if most else fh.read(), start > 0
    except OSError:
        return None


def req_json(rid, name):
    if not tasks.on():
        return read_json(str(config.home() / "eureka" / "reqs" / rid / name))
    got = req_text(rid, name)
    try:
        doc = json.loads(got[0]) if got else None
    except (ValueError, RecursionError):
        return None
    return doc if isinstance(doc, dict) else None
