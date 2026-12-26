# -*- coding: utf-8 -*-
"""`ccbridge store import`, step "load" (docs/design/STORE.md 4): the files of the old layout become rows, in memory. Nothing is written here and no
server is asked, so `--dry-run` runs the same code.

`Load(source, files, read, ...)`: `rows` {table: [row]} in the order of the foreign keys (`TABLES`), `n` {path: rows}, `allowed` {what the round trip may
differ in: how often}, `bad` [what stops the import: a path and why, never a content]. This module: the list of repositories, tasks, plans, jobs;
`store_load_more`: everything else. `store_export` makes the files again.

- **The repositories come first** (`Repos`): the rows of repos.json as they are, and one for every other folder any record names, before a row names a
  repository. Without a repos.json nothing is joined by its `origin`: two old folders with one origin stay two.
- What a table has no place for is kept in `kv` as `import/<path>` (`keep`), so the way back has it.
- Every row's `ref`, `actor` and time come from the file alone: the same source gives the same rows."""
import contextlib
import datetime
import hashlib
import json
import math
import os
import re
import time

from . import names_store, orch_ident, repoaddr, repoid_rows, store, store_tasks

TABLES = ("repos", "tasks", "jobs", "texts", "notes", "decisions", "findings", "names", "goals", "reqs", "ideas", "bg_runs", "merge_batches", "merge_queue",
          "messages", "events", "cursors", "counters", "kv")
KEYS = {"repos": ("key",), "tasks": ("id",), "jobs": ("id",), "texts": ("owner", "name"), "notes": ("ref",), "decisions": ("task_id", "step"),
        "findings": ("review_id", "id"), "names": ("item_id",), "goals": ("id",), "reqs": ("id",), "ideas": ("id",), "bg_runs": ("req_id", "name"),
        "merge_batches": ("repo", "id"), "merge_queue": ("repo", "task_id"), "messages": ("id",), "events": ("ref",), "cursors": ("reader",),
        "counters": ("name",), "kv": ("key",)}
ACTOR, WHO = "import", orch_ident.FIRST                 # every old row is the first person's
KEEP = "import/"                                        # + the path: a `kv` document with what has no row; + one of the next four:
JOB_ACTIVE = "jobs.active"                              # {job: the word its meta had, None without one}: its runner was dead
MESSAGES_AT = "messages.at"                             # {path: [[message, its line]]}
RENAMED, STATES = "ids", "states"                       # `store_foreign`: {old id: new id}, {table: {id: the state it had}}
ENV, ENVS = "environment left out", ("env", "environ")
_ODD = re.compile(r"\\u0000|\\u[dD][89a-fA-F]")
_HEAD = re.compile(r"^(?=## )", re.M)


class Stop(store.StoreError):
    """The import cannot go on: nothing was changed. The text names files, folders and tables, never what is in them (`Bad`, `quietly`)."""


class Bad(ValueError):
    """A file that cannot be taken in: a text of ours, without a word of what is in the file."""


ODD_FORM = "not of the form ccbridge writes"


@contextlib.contextmanager
def quietly(table):
    """A row the server refuses stops the import with the table and the error's class: the server's own text may show a value."""
    try:
        yield
    except store.client().Error as e:
        if not e.pgcode or e.pgcode[:2] in ("08", "40", "53", "55", "57", "58"):       # the server's trouble, not the row's
            raise
        raise Stop(f"nothing was imported: the store refused a row of {table} ({type(e).__name__}, {e.pgcode})") from None


def number(v):
    """`v` for a column of whole numbers."""
    if v is not None and (type(v) is not int or not -2 ** 31 < v < 2 ** 31):
        raise Bad(ODD_FORM)
    return v


def when(v):
    """A stored time (seconds, or ISO with or without a zone) as a moment; None when it is none."""
    try:
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return datetime.datetime.fromtimestamp(v, datetime.timezone.utc)
        if not isinstance(v, str) or not v[:4].isdigit():
            return None
        v = re.sub(r"([+-]\d\d)(\d\d)$", r"\1:\2", v.strip().replace("Z", "+00:00"))
        v = re.sub(r"\.(\d+)", lambda m: "." + (m[1] + "000000")[:6], v)
        at = datetime.datetime.fromisoformat(v)
        return at if at.tzinfo else at.astimezone()     # without a zone: this machine's time
    except (ValueError, OverflowError, OSError):
        return None


def _no(_text):
    raise Bad("a number jsonb cannot hold")


def _float(text):
    v = float(text)
    return v if math.isfinite(v) else _no(text)


def _odd(v):
    if isinstance(v, str):
        if "\0" in v:
            raise Bad("a NUL character")
        v.encode("utf-8")                               # a half surrogate raises a ValueError
    elif isinstance(v, dict):
        for k, x in v.items():
            _odd(k), _odd(x)
    elif isinstance(v, list):
        for x in v:
            _odd(x)


def parse(text):
    """The JSON of `text`; ValueError when it is none, or `jsonb` cannot hold it."""
    doc = json.loads(text, parse_constant=_no, parse_float=_float)
    if _ODD.search(text):
        _odd(doc)
    return doc


def why(e):
    """What is wrong, without a word of the content."""
    return (f"no JSON (line {e.lineno})" if isinstance(e, json.JSONDecodeError) else "a half character (surrogate)" if isinstance(e, UnicodeEncodeError)
            else "not UTF-8" if isinstance(e, UnicodeDecodeError) else "nested too deep" if isinstance(e, RecursionError) else str(e) if isinstance(e, Bad) else ODD_FORM)


def lines(text):
    """[(number, line without its end)] of a JSONL file, without empty ones."""
    return [(i, ln) for i, ln in enumerate(text.split("\n"), 1) if ln.strip()]


def split_book(text):
    """A book's entries: each begins with a line `## `; together they are the text again."""
    return [p for p in _HEAD.split(text) if p]


class Repos:
    """The list of repositories, whole before anything names one."""

    def __init__(self, rows, own_logs=(), here=None):
        self.here = here                                # what the rows call the machine they are of; None: this one
        self.rows, self.had, self.own_logs, self._ids = rows, bool(rows), set(own_logs), {}

    def table(self):
        return repoid_rows.Table(self.rows, self.here)

    def of(self, path):
        """The id of the repository in the folder `path`; a folder nobody has listed gets its row."""
        if not isinstance(path, str) or not path:
            return None
        if path not in self._ids:
            self._ids[path] = self._find(repoaddr.top(path))
        return self._ids[path]

    def _find(self, real):
        own = repoid_rows.path_hash(real)
        rid = self.table().row_of(real)
        if rid is None and self.had and own not in self.own_logs:
            rid = self.table().find(real)[0]            # what `repoid.key` says with this list
        rid = rid or own
        if rid not in self.rows:
            self.rows[rid] = dict(repoid_rows.new_row(real, self.here), **{"import": True})
            repoid_rows.name_in(self.rows, rid, self.here)
        return rid

    def pane(self, path):
        """`repoid.pane_id` on this list."""
        rid, real = self.of(path), os.path.realpath(path)
        mine = self.table().clones(self.rows[rid]) if rid else []
        return hashlib.sha256(f"{real}\0clone".encode("utf-8", "surrogateescape")).hexdigest()[:12] if real in mine[1:] else rid


class Load:
    def __init__(self, source, files, read, known=(), foreign=None):
        """`files` {path: `store_files.File`} of those whose fate is a table; `read(path)` -> bytes; `known`: folders the home knows besides;
        `foreign`: the word for another machine whose records these are (`store_foreign`)."""
        from . import store_load_more as more
        self.source, self.files, self.read, self.foreign = source, files, read, foreign
        self.pre = KEEP + f"{source}/" * bool(foreign)
        self.rows, self.n, self.allowed, self.bad = {t: [] for t in TABLES}, dict.fromkeys(files, 0), {}, []
        self.progress, self.active, self.messages, self.lines_of, self.private = {}, {}, [], {}, {}    # private: {document: what only a 0600 file may have}
        by = {}
        for p in sorted(files):
            by.setdefault(files[p].kind, []).append(p)
        self.by = by
        self.repos = Repos({}, (p.split("/")[1] for k in ("log", "log_repo") for p in by.get(k, ())), foreign)
        self._each("repos", repos)
        for p in known:
            self.repos.of(p)
        self._each("log_repo", log_repo)
        self._each("task", task)
        self.tasks = {r["id"]: r for r in self.rows["tasks"]}
        _links(self)
        for kind, fn in (("review_need", review_need), ("text", text), ("book", book), ("decisions", decisions), ("job", job)):
            self._each(kind, fn)
        self.jobs = {r["id"]: r for r in self.rows["jobs"]}
        for kind, fn in (("result", result), ("stop", stop), ("child", child)):
            self._each(kind, fn)
        for kind, fn in more.LOADERS:
            self._each(kind, more.kept if foreign and kind in more.LIVE else fn)
        if self.bad:
            raise Stop("nothing was imported, these files cannot be taken in as they are: " + "; ".join(self.bad[:20]) +
                       (f"; and {len(self.bad) - 20} more" if len(self.bad) > 20 else ""))
        _finish(self)

    def _each(self, kind, fn):
        for p in self.by.get(kind, ()):
            try:
                self.n[p] = fn(self, p) or 0
            except (ValueError, RecursionError) as e:
                self.bad.append(f"{p}: {why(e)}")
            except (KeyError, TypeError, AttributeError, IndexError):
                self.bad.append(f"{p}: {ODD_FORM}")

    # what a loader asks and does
    def text(self, p):
        t = self.read(p).decode("utf-8")
        if "\0" in t:
            raise Bad("a NUL character")
        return t

    def json(self, p, form=dict):
        d = parse(self.text(p))
        if form and not isinstance(d, form):
            raise Bad(ODD_FORM)
        return d

    def at(self, p):
        """When the file was last written."""
        return when(self.files[p].mtime)

    def ref(self, p, n):
        return f"import:{self.source}:{p}:{n}"

    def add(self, table, **row):
        self.rows[table].append(row)
        return 1

    def allow(self, what, n=1):
        if n:
            self.allowed[what] = self.allowed.get(what, 0) + n

    def no_env(self, d):
        """A process's environment is never kept: it may hold a key."""
        for k in ENVS:
            if k in d:
                del d[k]
                self.allow(ENV)

    def note(self, p, n, body, owner=None, book="unreadable", at=None):
        return self.add("notes", owner=owner or p, book=book, at=at, actor=ACTOR, body=body, ref=self.ref(p, n))

    def body(self, owner, name, body, at, locked=False):
        return self.add("texts", owner=owner, name=name, rev=1, body=body, sha256=hashlib.sha256(body.encode("utf-8")).hexdigest(), locked=locked,
                        actor=ACTOR, at=at)

    def kv(self, key, doc, at):
        return self.add("kv", key=key, doc=doc, updated=at)

    def keep(self, p, doc):
        if doc is None:
            raise Bad("there is nothing in it")
        return self.kv(self.pre + p, doc, self.at(p))

    def cursor(self, reader, doc, at, tx=None, last=None):
        return self.add("cursors", reader=reader, last_tx=tx, last_id=last, doc=doc, at=at)

    def event(self, ref, kind, role, text, at, actor=ACTOR, **more):
        row = dict.fromkeys(("to_role", "repo", "plan_id", "task_id", "req_id", "reply_to", "closed_at", "closed_by"))
        row.update(kind=kind, from_role=role, actor=actor, trust="ccbridge", level="info", text=text, ref=ref, at=at, person=WHO)
        return self.add("events", **dict(row, **more))

    def about(self, tid):
        """The columns that name a task or plan."""
        t = self.tasks.get(tid) if isinstance(tid, str) else None
        return {} if t is None else {"task_id": tid, "plan_id": tid if t["kind"] == "plan" else t["plan_id"]}


# --- repositories ------------------------------------------------------------------------------------------------------
def repos(l, p):
    rows = l.json(p)["repos"]
    if not repoid_rows.well_formed(rows):
        raise Bad("not a list of repositories")
    if l.foreign:
        l.keep(p, l.json(p))
    l.repos.rows.update(repoid_rows.own(rows, l.foreign))
    l.repos.had = bool(rows)
    return len(rows)


def log_repo(l, p):
    """`logs/<key>/repo.json`: goes into the row of its key (`doc.log`)."""
    doc, key = l.json(p), p.split("/")[1]
    if l.foreign:
        l.keep(p, doc)
    real = doc.get("repo") if isinstance(doc.get("repo"), str) else None
    if key not in l.repos.rows:
        there = real and l.repos.table().row_of(os.path.realpath(real))
        l.repos.rows[key] = dict({"clones": [], "gone": True} if there or not real else repoid_rows.new_row(os.path.realpath(real), l.repos.here), **{"import": True})
        if not there and real:
            repoid_rows.name_in(l.repos.rows, key, l.repos.here)
    l.repos.rows[key]["log"] = doc
    return 1


def _finish(l):
    here = l.repos.here or repoid_rows.machine()
    for key, r in l.repos.rows.items():
        first = next(iter(r.get("clones") or ()), {}).get("path")
        l.add("repos", key=key, path=first or key, name=(r.get("names") or {}).get(here) or (first and os.path.basename(first)) or first or key, doc=r)
    began, table, ids = {}, l.repos.table(), {}
    for j in l.rows["jobs"]:
        d = j["doc"]
        if j["cwd"] and not d.get("task") and "repo_id" not in d:       # as `store_jobstart.create` writes it; only a repository that has its row
            if j["cwd"] not in ids:
                ids[j["cwd"]] = table.find_in(j["cwd"])
            if ids[j["cwd"]] in l.repos.rows:
                j["doc"] = dict(d, repo_id=ids[j["cwd"]])
        if j["task_id"] and j["claimed"]:
            began[j["task_id"]] = min(j["claimed"], began.get(j["task_id"]) or j["claimed"])
    for t in l.rows["tasks"]:
        t["started"] = began.get(t["id"]) or (t["created"] if t["doc"].get("jobs") else None)
    if l.active:
        l.kv(l.pre + JOB_ACTIVE, l.active, when(0))


# --- tasks and plans ---------------------------------------------------------------------------------------------------
def task(l, p):
    d, tid = l.json(p), p.split("/")[1]
    c, at = store_tasks._cols(d), l.at(p)
    if store_tasks.NEED in d:
        raise Bad(f"it has a key {store_tasks.NEED} of its own")
    changed = when(d.get("updated")) or at
    c["owner"] = role_of(c["owner"])
    return l.add("tasks", **dict(c, id=tid, repo=l.repos.of(d.get("repo")), created=when(names_store.created_of(tid, d)) or at, updated=changed, started=None,
                                 ended=(when(d.get("finished")) or changed) if c["state"] in store_tasks.FINAL else None, doc=d))


def role_of(name):
    """An old name of a role as it is called now."""
    return "eureka" if name == "research" else name


def _links(l):
    """A plan or a reviewed task that is not there: the column stays empty, `doc` has the id."""
    for t in l.rows["tasks"]:
        for k in ("plan_id", "review_of"):
            if t[k] not in l.tasks:
                t[k] = None


def review_need(l, p):
    t = l.tasks.get(p.split("/")[1])
    if t is None:
        return l.keep(p, l.json(p))
    t["doc"] = dict(t["doc"], **{store_tasks.NEED: l.json(p)})
    return 1


def text(l, p):
    """spec.md, checklist.md; a goal's or REQ's texts by their file's name, locked when nobody may write the file."""
    top, _, rest = p.partition("/")
    if top == "eureka":
        _kind, owner, name = rest.split("/", 2)
        return l.body(owner, name, l.text(p), l.at(p), locked=not l.files[p].mode & 0o222)
    owner, name = rest.split("/")
    return l.body(owner, store_tasks.TEXTS[name], l.text(p), l.at(p))


def book(l, p):
    _t, tid, name = p.split("/")
    parts = split_book(l.text(p))
    for i, part in enumerate(parts, 1):
        head = re.match(r"## (\S+)", part)
        l.note(p, i, part, tid, store_tasks.BOOKS[name], (head and when(head[1])) or (l.at(p) if i == len(parts) else None))
    return len(parts)


def decisions(l, p):
    d, tid = l.json(p), p.split("/")[1]
    if tid not in l.tasks:
        return l.keep(p, d)
    if set(d) - {"v", "steps"} or d.get("v", 1) != 1:
        raise Bad(ODD_FORM)
    for step, e in d["steps"].items():
        l.add("decisions", task_id=tid, step=step, kind=e["kind"], req_id=e.get("req"), reason=e.get("reason"), actor=ACTOR,
              at=when(e.get("at")) or l.at(p), doc=e)
    return len(d["steps"])


# --- jobs --------------------------------------------------------------------------------------------------------------
def _names(holds):
    """`wants` of a job that is over: the names it was given. It holds nothing, so no row of `holds` or `resources` comes of them, and no amount."""
    return sorted({h for h in holds if isinstance(h, str)}) if isinstance(holds, list) else []


def job(l, p):
    from . import jobs, store_jobs
    d, jid, at = l.json(p), p.split("/")[1], l.at(p)
    own = [k for k in store_jobs.HIDDEN if k != "repo_id"]      # that one `store export` writes: a folder that is gone does not say it again
    if set(d) & set(own):
        raise Bad(f"it has a key {' or '.join(own)}")
    if not isinstance(d.get("repo_id", ""), str):
        raise Bad(ODD_FORM)
    l.no_env(d)
    state = d.pop("status", None)
    if state in jobs.ACTIVE or not isinstance(state, str):      # nothing runs (`store_quiet`): its runner died
        l.active[jid], state = state, "lost"
    began = when(d.get("started_ts")) or when(d.get("started"))
    tid = d.get("task") if isinstance(d.get("task"), str) and d["task"] in l.tasks else None
    return l.add("jobs", id=jid, task_id=tid, kind=d["kind"] if isinstance(d.get("kind"), str) else "unknown", state=state, wants=_names(d.get("holds")),
                 host=d["host"] if isinstance(d.get("host"), str) and d["host"] else store.host(), cwd=store_jobs._cwd(d),
                 created=when(d.get("created_ts")) or when(d.get("created")) or began or at, claimed=began, doc=d, result=None,
                 ended=when(d.get("ended_ts")) or when(d.get("ended")) or at)


def result(l, p):
    j = l.jobs.get(p.split("/")[1])
    if j is None:
        return l.keep(p, l.json(p, None))
    j["result"] = l.json(p)
    return 1


def stop(l, p):
    j, t = l.jobs.get(p.split("/")[1]), l.text(p).strip()
    if j is None:
        return l.keep(p, t)
    j["doc"] = dict(j["doc"], stop_requested=t)
    return 1


def child(l, p):
    j, t = l.jobs.get(p.split("/")[1]), l.text(p).strip()
    if j is None or not re.fullmatch(r"[0-9]{1,9}", t):
        return l.keep(p, t)
    j["doc"] = dict(j["doc"], child_pid=int(t))
    return 1


def day(at):
    return time.strftime("%Y-%m-%d", time.localtime(at.timestamp()))
