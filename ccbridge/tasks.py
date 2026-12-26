# -*- coding: utf-8 -*-
"""Tasks: one per request from Ve, each with its own dossier, so several Claude Code sessions can run
at once without their context mixing.

~/.ccbridge/tasks/<id>/
    task.json      repo, workdir (the checkout or a worktree), branch, beacon run, jobs, status
    task.lock      the flock every read-modify-write of task.json holds (`Task.update`)
    spec.md        Ve's request, the answers to the upfront questions, scope, done criteria (in the worker's system prompt)
    checklist.md   the beacon checklist the run was created from
    decisions.md   append-only: every question / verification the orchestrator settled, and why; progress.md: its notes

Config `store` "on": all of these are rows of PostgreSQL (`store_tasks`), behind the same methods; the folder keeps what stays a file.
"""
import contextlib
import json
import math
import os
import re
import shutil
import tempfile
import time
from pathlib import Path

from . import config, jobs, localmodel, repoid, store_freeze, watch_round
from .orch_trailers import tilde

FINAL = ("done", "abandoned")
HELD = "held"        # created without a start (`create_task(start=False)`): no job, no queue place until `task continue`


_switch = {"sig": None, "on": False}


def on():
    """Config `store` is "on". Asked at every read: once in a round (`watch_round`), else config.json is read again only when it changed.
    One that cannot be loaded but says "on" is "on"; else it leaves the answer this process has: never "off" after "on", those writes would go to files."""
    store_freeze.settled()              # a runner waits for the end of an import first
    kept = watch_round.kept()
    if kept is None:
        return on_now()
    if "store" not in kept:
        kept["store"] = on_now()
    return kept["store"]


def on_now():
    p = config.path()
    try:
        st = os.stat(p)
        sig = (str(p), st.st_mtime_ns, st.st_size, st.st_ino)
    except OSError:
        sig = (str(p),)
    if _switch["sig"] != sig:
        try:
            now = config.load().get("store")
        except SystemExit:              # a key of a newer ccbridge, a typo: no reason to end a process that only reads a task
            from . import store
            now = store.said(p)
            if now == "on":             # switched on while this process runs: seen, and kept as the answer it has
                config.GOOD[str(p)] = now
            now = config.GOOD.get(str(p)) or now
            if now is None:
                raise
        _switch.update(on=now == "on", sig=sig)
    return _switch["on"]


def _store():
    from . import store_tasks           # the client is imported only when it connects
    return store_tasks


def store_plans():
    """The module `store_plans`, loaded only with the store on."""
    from . import store_plans as module
    return module


def together(ts=(), undo=None):
    """Store on: everything the block does to tasks is one transaction, the rows of `ts` locked first; no subprocess in it. Off: nothing,
    each write by itself, as ever."""
    return _store().together(ts, undo) if on() else contextlib.nullcontext()


class Task:
    draft = None         # store on: a new task that is not saved yet (`save`)

    def __init__(self, path):
        self.dir = Path(path)
        self.id = self.dir.name

    def p(self, name):
        return self.dir / name

    @property
    def data(self):
        if on():
            return _store().data(self)
        return jobs.read_json(self.p("task.json"), {}) or {}

    @property
    def data_now(self):
        """`data` for a decision under the start lock (`resources.lock`): never from a round's look (`watch_round`)."""
        with watch_round.fresh():
            return self.data

    @store_freeze.whole
    def update(self, _change=None, **fields):
        """Read, change, write task.json under its flock (`task.lock`), so two ccbridge processes never drop each
        other's fields. `_change(data)`: a change computed from the current data inside the lock."""
        if on():
            return _store().update(self, _change, fields)
        with jobs.locked(self.p("task.lock")):
            d = self.data
            if _change:
                _change(d)
            d.update(fields, updated=jobs.now_iso())
            jobs.write_json(self.p("task.json"), d)
        return d

    @contextlib.contextmanager
    def locked(self, *later):
        """For a read-modify-write over more than one task: `data` and `put` inside. Files: the flock of task.json, `later` is not used.
        Store on: a transaction (or the one under way), and the rows of `later` are locked too, in the store's one order."""
        if on():
            with _store().transaction([self, *later]):
                yield
        else:
            with jobs.locked(self.p("task.lock")):
                yield

    def put(self, d):
        """Write the whole of task.json (under `locked`)."""
        if on():
            _store().put(self, d)
        else:
            jobs.write_json(self.p("task.json"), dict(d, updated=jobs.now_iso()))

    def save(self, asked=""):
        """End of a `new_task(draft=True)`. Files: all is written already. Store on: written now, whole or not at all. `asked`: `--model`."""
        if self.draft is not None:
            _store().save(self, asked)

    @contextlib.contextmanager
    def drafting(self, undo=None):
        """Around what happens between `new_task(draft=True)` and `save`: ended while still a draft, its folder goes, and `undo()` takes
        back what the caller made on disk."""
        try:
            yield
        finally:
            if self.draft is not None:
                self.draft = None
                shutil.rmtree(self.dir, ignore_errors=True)
                if undo:
                    undo()

    def add_job(self, job):
        self.update(lambda d: d.update(jobs=list(d.get("jobs") or []) + [job.id]))

    @property
    def jobs(self):
        ids, root = self.data.get("jobs") or [], config.jobs_dir()
        if on():
            return [jobs.Job(root / i) for i in jobs._store().known(ids)]
        return [jobs.Job(root / i) for i in ids if (root / i / "meta.json").exists()]

    @property
    def last_job(self):
        js = self.jobs
        return js[-1] if js else None

    def status(self):
        """queued | running | needs_orchestrator | review | plan | done | abandoned | failed_to_start | waiting_req
        (`task new --after REQ`: no job, no queue place until the REQ ends) | held (created without a start: only
        `task continue` starts it; its first job ends the state) | lost (a token-audit follow-up that was lost:
        stored, final for `tokaudit_tick`). A race-era stored `stopped` with no job shows as `needs_orchestrator`."""
        d = self.data
        st = d.get("status") or "new"
        if st in FINAL or st in ("queued", "failed_to_start", "lost", "waiting_req"):
            return st
        if d.get("mode") == "plan":      # the orchestrator's own work: no Claude Code job
            return "plan"
        j = self.last_job
        if j is None:
            return "needs_orchestrator" if st == "stopped" else st
        js = j.status()
        if js in jobs.ACTIVE:
            return "running"
        if js == "done":
            return "review"         # beacon: no open problems left -> check and finish
        return "needs_orchestrator"  # needs_human, ended, failed, stopped, lost

    def _stored(self, name):
        return on() and (name in _store().BOOKS or name in _store().TEXTS)

    def read(self, name, default=""):
        if self._stored(name):
            return _store().read(self, name, default)
        try:
            return self.p(name).read_text(encoding="utf-8")
        except OSError:
            return default

    def write(self, name, text):
        """The whole text `name` (spec.md, checklist.md)."""
        if self._stored(name):
            _store().write(self, name, text)
        else:
            store_freeze.put_text(self.p(name), text)

    @contextlib.contextmanager
    def as_file(self, name):
        """The path of text `name` for a program that wants a file. Store on: a copy made now, gone at the end."""
        if not self._stored(name):
            yield str(self.p(name))
            return
        d = tempfile.mkdtemp(prefix="ccbridge-")
        try:
            path = os.path.join(d, name)
            text = self.read(name, None)
            if text is not None:
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(text)
            yield path
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def where(self, name):
        """How a message names the text `name`: its path, or whose it is."""
        return f"{name} of {self.id} (`ccbridge task show {self.id}`)" if self._stored(name) else str(self.p(name))

    def stamp(self):
        """Changes whenever the document or the decisions book does."""
        if on():
            return store_plans().stamp(self)
        out = []
        for name in ("task.json", "decisions.md"):
            try:
                out.append(os.stat(str(self.p(name))).st_mtime_ns)
            except OSError:
                out.append(0)
        return tuple(out)

    def logged_at(self):
        """Epoch of the last write to decisions.md, 0.0 without one."""
        if on():
            return store_plans().logged_at(self)
        try:
            return os.path.getmtime(self.p("decisions.md"))
        except OSError:
            return 0.0

    @store_freeze.whole
    def append(self, name, text):
        if self._stored(name):
            _store().append(self, name, text)
            return
        with store_freeze.write(self.p(name)), open(self.p(name), "a", encoding="utf-8") as fh:
            fh.write(text.rstrip("\n") + "\n")

    def log_decision(self, op, target, text, why, attr=True):
        """One entry; its first body line the caller's pane (`orch_trigger.attribution`: `pane=<repo>:<n>; pane_id=..`
        or `pane=-`) unless `attr` is false (the text carries it: a continue's line)."""
        from .orch_trigger import attribution, body
        head = ((on() and _store().head()) or attribution()) + "\n" if attr else ""
        self.append("decisions.md", f"\n## {jobs.now_iso()} · {body(f'{op} {target}', True)}\n{head}"
                                    + body(f"{text.strip()}\n" + (f"Why: {why.strip()}\n" if why else "")))

    def finding(self, rev, f, res):
        """Store on: finding `f` of review `rev` and what became of it, for lists. Files: only `reviews/<rev>/findings.json`."""
        if on():
            store_plans().finding(self, rev, f, res)

    def ask_ve(self, question=None, clear=False):
        """task.json `needs_ve` = {"question", "since"} set (or removed with `clear`) under the task.json flock and
        logged in decisions.md; ValueError for a bad call. -> lines. The orchestrator's `ask_ve` guards it."""
        q = " ".join((question or "").split())
        if clear == bool(q):
            raise ValueError("give a question or --clear, not both" if clear else "give a question, or --clear")
        if q and self.status() in FINAL:
            raise ValueError(f"task {self.id} is {self.status()}: nothing waits for Ve's decision")
        old = {}

        def change(d):
            old["v"] = d.pop("needs_ve", None)
            if q:
                d["needs_ve"] = {"question": q, "since": jobs.now_iso()}
        with together([self]):
            self.update(change)
            was = old["v"].get("question") if isinstance(old["v"], dict) else None
            if on():
                store_plans().ask(self, q)
            if clear and not was:
                return [f"task {self.id}: nothing waited for Ve"]
            self.log_decision("ask-ve", self.id, f"Ve decides: {q}" if q else f"cleared: {was}",
                              "a stop condition: only Ve decides" if q else "Ve decided, or the question no longer stands")
        return [(f"task {self.id} waits for Ve: {q}" + (f" (replaces: {was})" if was else "")) if q
                else f"task {self.id}: Ve's decision cleared ({was})"]

    def note(self, text):
        self.append("progress.md", f"\n## {jobs.now_iso()}\n{text.strip()}\n")


def new_id_base(title):
    return "t" + time.strftime("%m%d-%H%M%S") + "-" + jobs.slug(tilde(title), 24)      # the id goes into commit messages


def utf8_only(text, what="the folder"):
    """`text` (a path: its real path is looked at too), or OrchestratorError when it is not UTF-8 (Linux: a file name is
    bytes). Git's answers, the dossier's texts, beacon and the board cannot carry such a name: no task starts there."""
    try:
        for s in (text, os.path.realpath(text)) if text and what == "the folder" else (text or "",):
            s.encode("utf-8")
    except UnicodeEncodeError:
        from .orch_base import OrchestratorError
        shown = s.encode("utf-8", "backslashreplace").decode("utf-8")
        raise OrchestratorError(f"the name of {what} is not UTF-8: {shown}; rename it first" if what == "the folder"
                                else f"{what} is not UTF-8: {shown}") from None
    return text


def new_task(title, task_id=None, draft=False, **data):
    """`task_id`: exactly this id (FileExistsError when it is taken), else a fresh one. Every dossier (task, plan,
    review) records `owner`: the creating orchestrator's identity (`orch_ident`; a string, never a privilege).
    A title or folder not in UTF-8 is refused before anything is written. `draft`: the caller ends it with `Task.save`."""
    utf8_only(title, "the title")
    if utf8_only(data.get("repo")) and not on():
        repoid.meet(data["repo"])
    if "owner" not in data:
        from . import orch_ident
        try:
            data["owner"] = orch_ident.owner_now()
        except Exception:  # noqa: BLE001 - `ps` failed: the dossier still gets made
            data["owner"] = orch_ident.nobody()
    base = task_id or new_id_base(title)
    if on():
        t = _store().new_task(Task, title, base, bool(task_id), dict(data, status="new", jobs=[], created=jobs.now_iso(), created_ts=time.time()),
                              [(name, f"# {name[:-3]} — {title}") for name in ("decisions.md", "progress.md")])
        if not draft:
            with t.drafting():
                t.save()
        return t
    store_freeze.look()                 # before the folder
    root = config.tasks_dir()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    for i in range(1 if task_id else 100):
        d = root / (base if i == 0 else f"{base}-{i}")
        try:
            d.mkdir(mode=0o700)
        except FileExistsError:
            if task_id:
                raise
            continue
        t = Task(d)
        jobs.write_json(t.p("task.json"), dict(data, id=t.id, title=title, status="new", jobs=[],
                                               created=jobs.now_iso(), created_ts=time.time()))
        for name in ("decisions.md", "progress.md"):
            store_freeze.put_text(t.p(name), f"# {name[:-3]} — {title} ({t.id})\n")
        return t
    raise RuntimeError("could not allocate a task directory")


def all_tasks():
    root = config.tasks_dir()
    if on():
        return [Task(root / i) for i in _store().ids()]
    if not root.is_dir():
        return []
    return sorted((Task(d) for d in root.iterdir() if (d / "task.json").exists()), key=lambda t: t.id)


def resolve(ref=None, ts=None):
    ts = all_tasks() if ts is None else ts
    if not ts:
        raise LookupError("no tasks yet")
    if not ref or ref in ("last", "latest"):
        return ts[-1]
    for t in ts:
        if t.id == ref:
            return t
    for test in (lambda t: t.id.startswith(ref), lambda t: ref in t.id):
        hits = [t for t in ts if test(t)]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            raise LookupError(f"{ref!r} matches {len(hits)} tasks: " + ", ".join(t.id for t in hits[-5:]))
    raise LookupError(f"no task matches {ref!r}")


def open_tasks_on(repo):
    """Unfinished Claude Code tasks whose repository is `repo` (any workdir). Plans are the orchestrator's
    own bookkeeping and never touch the checkout, so they do not count."""
    want = os.path.realpath(repo)
    return [t for t in all_tasks() if t.data.get("mode") != "plan" and t.status() not in FINAL
            and os.path.realpath(t.data.get("repo") or "") == want]


# --- what a task's beacon run spent (a REQ's budget: orch_reqtasks) ------------------------------------
LIMIT_TEXT = re.compile(r"usage limit|rate.?limit|limit reached|hit your (?:[\w-]+ )?limit", re.IGNORECASE)


def _num(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def _session(path):
    """(session id, max total_cost_usd, limited, has a result) of one beacon session file, by the board's rules
    (webeureka): a result event with is_error and status 429 or a usage / rate-limit text ended on a limit."""
    sid, usd, limited, ended = None, None, False, False
    try:
        with open(path, "rb") as f:
            for line in f:
                try:
                    e = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if not isinstance(e, dict):
                    continue
                if isinstance(e.get("session_id"), str) and e["session_id"]:
                    sid = e["session_id"]
                if e.get("type") != "result":
                    continue
                ended = True
                c = _num(localmodel.cost(e))
                if c is not None:
                    usd = max(c, usd or 0.0)
                text = e.get("result")
                limited = e.get("is_error") is True and (
                    e.get("api_error_status") == 429 or (isinstance(text, str) and LIMIT_TEXT.search(text) is not None))
    except OSError:
        pass
    return sid, usd, limited, ended


def run_counts(t) -> dict:
    """One `--req` task's use of its REQ's budget, counted like beacon's budget and the board (webeureka._run_usage), by
    `jobtokens.tally`: sessions = its run's session files minus those that ended on a usage / rate limit and the cut
    sessions (ccbridge itself cut them off: `jobtokens.mark_cut`); usd = per session id the largest total_cost_usd (a
    resumed session reports its running total), at least its largest job's cost_usd (the jobs' sum only when no session
    file holds a cost), plus what the cut sessions spent. `beacon_sessions` / `beacon_usd`: what beacon counts."""
    from . import jobtokens
    run, js = t.data.get("beacon_run"), t.jobs
    rows = [(n,) + _session(os.path.join(run, "sessions", n)) for n in jobtokens.session_names(run)]
    return jobtokens.tally(rows, [j.meta for j in js], [_num((j.result or {}).get("cost_usd")) or 0.0 for j in js])


def run_usage(t) -> tuple:
    """(sessions, usd) of `run_counts`."""
    c = run_counts(t)
    return c["sessions"], c["usd"]
