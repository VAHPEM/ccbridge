# -*- coding: utf-8 -*-
"""Tasks and plans in the store (docs/design/STORE.md 1.1, 2; step 5a): what `tasks.Task` does when config `store` is "on". Only `tasks.py`
and the modules that kept a file of their own beside task.json call this; everybody else goes on using `Task.data`, `update`, `read`, `append`.

    with together(ts) as tx:      # one write transaction; every Task call inside, of any task, joins it: all of it or nothing
        t.update(...); t.append(...); store_plans.mark(p, ...)

- **Order of locks**: plans before tasks, each by id (`lock`). `together(ts)` takes them all at once; who locks later in it keeps that order.
  `FOR NO KEY UPDATE`: a new task may name a plan whose row is locked.
- **No subprocess in a transaction**: who acts is asked (`ps`) before it opens (`_writer`, `head`). **Every change writes its event** in it.
- **An answer lost while saving**: the server is asked whether it was saved (`Writer._saved`). No answer either: the merge runner asks on, others get `Down` with `unsure`.
- **A new task is a draft** in memory until `save`: a server that is down, or dies on the way, leaves no task.
- Reads: one connection, never in a transaction; a row's text is sent again only when its `version` changed. In a round of `board` / `tick` /
  `watch` the versions of all rows are asked together and hold for `LOOK` seconds or until this thread writes (`_seen`).

`store_plans.py`: decision markers, a review's findings, what waits for a person, a poll's stamps, hidden tasks. The lists here (`SHOWN`) skip a hidden row and another person's private repository, `Task.data` does not."""
import contextlib
import copy
import datetime
import hashlib
import json
import os
import threading
import time

from . import config, jobs, orch_base, orch_ident, store, store_people, watch_round
from .store_spool import clean

BOOKS = {"decisions.md": "decisions", "progress.md": "progress"}        # append only: table `notes`
TEXTS = {"spec.md": "spec", "checklist.md": "checklist"}                # a new revision per change: table `texts`
FINAL = ("done", "abandoned")
LEVELS = {"low": -1, "normal": 0, "high": 1}                            # a plan's `priority`
NEED = "review_need"                                                    # doc key of review_need's own record; never in `Task.data`
SAVED = "id, kind, title, state, repo, plan_id, review_of, person, started, ended, hidden_at, version, doc::text AS doc"
SHOWN = f"hidden_at IS NULL AND {store_people.sees_sql('tasks.repo')}"      # what is on the lists of %(person)s


class _Now(threading.local):
    tx, who, head, looks = None, None, None, 0          # looks: how many reading connections this thread has opened (`_look`)


_now = _Now()
_passed = {}                # this process was let through `refuse_inside_worker`: (pid, what that looks at in the environment)
LOOK = 0.25                 # seconds a round's look at the versions holds; what decides reads again under its lock
_docs = {}                  # (server, database, task id) -> (version, the document's text)


# --- transactions ------------------------------------------------------------------------------------------------------
def _writer():
    """The writer for this process; a worker is refused. The look at the processes (`ps`) is made once per process and environment."""
    me = (os.getpid(), *(os.environ.get(k) for k in (*orch_ident._WORKER_VARS, orch_base.REQBG_VAR)))
    if _passed.get("as") != me:
        orch_base.refuse_inside_worker()
        _passed["as"] = me
    return store.Writer("ccbridge")


@contextlib.contextmanager
def transaction(ts=()):
    """The transaction under way, or a new one (module docstring)."""
    if _now.tx is not None:
        lock(ts)
        yield _now.tx
        return
    w, name, sent = _writer(), orch_ident.identity(), []
    try:
        with w.transaction() as tx:
            who = store_people.me(tx)
            tx._actor = who if name == orch_ident.UNKNOWN else name
            _now.tx, _now.who = tx, who
            try:
                lock(ts)
                yield tx
            finally:
                _now.tx = _now.who = None
                (watch_round.kept() or {}).pop("tasks", None)
            sent.append(tx.one("SELECT pg_current_xact_id()::text AS x")["x"])
    except store.Down as e:
        if not sent:                    # it broke before COMMIT was sent: the server undoes all of it
            raise
        done = None
        while done is None:
            try:
                with w.transaction() as tx:
                    done = w._saved(tx, sent[0])
            except store.StoreError as why:
                if not (isinstance(why, (store.Down, store.Held)) and store._local.patience()):
                    e.unsure = True
                    raise e
        if not done:
            raise store.Down(f"{store.down_text(store.place(), 'the connection broke')} (nothing was changed)") from e


@contextlib.contextmanager
def together(ts=(), undo=None):
    """One write transaction for all Task calls inside; the rows of `ts` are locked first. `undo`: a list of functions that put files back
    by hand: emptied when the transaction was rolled back, there is nothing left to put back."""
    from .orch_trigger import attribution
    outer = _now.tx is not None
    head = _now.head if outer else attribution()
    try:
        with transaction(ts) as tx:
            _now.head = head
            yield tx
    except BaseException as e:
        if undo is not None and not outer and not getattr(e, "unsure", False):
            del undo[:]
        raise
    finally:
        if not outer:
            _now.head = None


def head():
    """The line that says who writes a decision, asked before the transaction under way began; None outside `together`."""
    return _now.head


def rows(sql, args=None):
    """Read: inside the transaction under way (its own changes are seen), else in none. A broken connection is opened again once."""
    if _now.tx is not None:
        return _now.tx.all(sql, args)
    pg, again = store.client(), True
    while True:
        c = None
        try:
            c = _look()
            with c.cursor() as k:
                k.execute(sql, args)
                names = [d[0] for d in k.description]
                return [dict(zip(names, r)) for r in k.fetchall()]
        except pg.Error as e:
            err = store._error(e, store.place())
            if not again or not isinstance(err, store.Down) or hasattr(e, "why"):        # why: `store_limit`, no answer in time
                raise watch_round.noted(err) from None
            again = store._local.patience()
            with contextlib.suppress(pg.Error):
                c and c.close()


def _look():
    """This thread's reading connection: read only, each statement by itself."""
    at, mine = store.place(), store._mine()
    key = (at["run"], at["db"], "look")
    c = mine.get(key)
    if c is None or c.closed:
        c = store.open_connection("factory_read")
        try:
            store.check_version(store.version_of(c))
            c.set_session(readonly=True, autocommit=True)
        except BaseException:
            c.close()
            raise
        mine[key], _now.looks = c, _now.looks + 1
        for k in [k for k in list(_docs) if k[:2] == key[:2]]:          # a server that came back may be a restored one
            _docs.pop(k, None)
    return c


def lock(ts):
    """Lock the rows of `ts` (tasks or ids) in the one order. -> {id: row}, `doc` parsed; an id without a row is left out. StoreError when
    one is in a private repository of somebody else."""
    ids_ = sorted({getattr(t, "id", t) for t in ts if t})
    if not ids_:
        return {}
    got = _now.tx.all(f"SELECT {SAVED} FROM tasks WHERE id = ANY(%(ids)s) ORDER BY kind <> 'plan', id FOR NO KEY UPDATE", {"ids": ids_})
    for r in got:
        if r["repo"] is not None and not store_people.sees(_now.tx, _now.who, r["repo"]):
            raise store.StoreError(f"{r['id']} is in a private repository of somebody else: nothing was changed")
        r["doc"] = json.loads(r["doc"])
    return {r["id"]: r for r in got}


def locked_row(t):
    row = lock([t]).get(t.id)
    if row is None:
        raise store.StoreError(f"no task or plan {t.id} in the store: nothing was changed")
    return row


# --- events ------------------------------------------------------------------------------------------------------------
def line(text, most=500):
    text = " ".join(clean(str(text)).split())
    return text if len(text) <= most else text[:most - 1] + "…"


def event(tx, row, kind, text, from_role=None, **more):
    """An event about the task or plan `row`. A plan's names it as plan and as task, so both ways to look find it."""
    more.setdefault("person", _now.who)
    role = from_role or ("ve" if tx._actor == _now.who else "orchestrator")
    tx.event(kind, role, line(text), task_id=row["id"], plan_id=row["id"] if row["kind"] == "plan" else row["plan_id"], repo=row["repo"], **more)


# --- the document ------------------------------------------------------------------------------------------------------
def _cols(d):
    """The columns that follow the document."""
    text = (lambda k: d[k] if isinstance(d.get(k), str) and d[k] else None)
    return {"kind": "plan" if d.get("mode") == "plan" else "review" if d.get("review_of") else "task", "title": text("title") or "",
            "state": text("status") or "new", "plan_id": text("plan"), "review_of": text("review_of"), "req_id": text("req"),
            "owner": text("owner"), "priority": LEVELS.get(text("priority")), "beacon_run": text("beacon_run")}


def _seen():
    """Of all rows, one look for a round (`watch_round`): the start of their keys in `_docs`, {id: (version, hidden)}. ((), None) outside a
    round and inside a transaction."""
    kept = watch_round.kept()
    if kept is None or _now.tx is not None:
        return (), None
    if "tasks" not in kept or not watch_round.holds(kept["tasks"][0], LOOK):
        kept.pop("tasks", None)
        if "me" not in kept:                    # a person's id does not change within a round
            kept["me"] = store_people.me(_Rows())
        at, now = store.place(), time.monotonic()
        got = rows(f"SELECT id, version, NOT ({SHOWN}) AS hidden FROM tasks ORDER BY id COLLATE \"C\"", {"person": kept["me"]})
        kept["tasks"] = (now, (at["run"], at["db"]), {r["id"]: (r["version"], r["hidden"]) for r in got})
    return kept["tasks"][1:]


def data(t):
    """`Task.data`: the document as it is now, an object of the caller's own; {} without a row."""
    if t.draft is not None:
        return copy.deepcopy(t.draft["doc"])
    base, seen = _seen()
    if seen and t.id in seen:                   # one made since that look: asked below
        have = _docs.get((*base, t.id))
        if have is not None and have[0] == seen[t.id][0]:
            return json.loads(have[1])
    elif seen is not None and watch_round.paged():      # a page's look holds until it is built: no question for each link to a task that is gone
        return {}
    at = store.place()
    key = (at["run"], at["db"], t.id)
    have = _docs.get(key) if _now.tx is None else None
    got = rows("SELECT version, CASE WHEN version = %(v)s THEN NULL ELSE (doc - 'review_need')::text END AS doc FROM tasks WHERE id = %(id)s",
               {"id": t.id, "v": have[0] if have else 0})
    if not got:
        return {}
    if got[0]["doc"] is None:
        # asked anew after a new connection on the way (`_look`): in a restored database the number may stand for another text
        return data(t) if _docs.get(key) is not have else json.loads(have[1])
    if _now.tx is None:                 # never from inside a transaction: rolled back, its version number is used again
        _docs[key] = (got[0]["version"], got[0]["doc"])
    return json.loads(got[0]["doc"])


def update(t, change=None, fields=None):
    """`Task.update`: read, change, write in one transaction. -> the document."""
    if t.draft is not None:
        d = t.draft["doc"]
        if change:
            change(d)
        d.update(fields or {}, updated=jobs.now_iso())
        return copy.deepcopy(d)
    from . import store_routes
    over = (fields or {}).get("status") in FINAL and store_routes.facts(t)
    with transaction() as tx:
        row = locked_row(t)
        d = {k: v for k, v in copy.deepcopy(row["doc"]).items() if k != NEED}
        if change:
            change(d)
        d.update(fields or {})
        if over is not False:
            store_routes.end(tx, t.id, fields["status"], over)
        return _put(tx, row, d)


def put(t, d):
    """The whole document anew, for a caller that read it in this transaction. -> it."""
    if t.draft is not None:
        t.draft["doc"] = dict(d, updated=jobs.now_iso())
        return d
    with transaction() as tx:
        return _put(tx, locked_row(t), d)


def _put(tx, row, d):
    old = row["doc"]
    d = clean(dict(d, updated=jobs.now_iso()))
    was, new = _cols(old), _cols(d)
    # only columns that change are named: a trigger fires on the name (`private_repo` on `ended`, `repo`)
    sets = {k: v for k, v in new.items() if v != was[k]}
    now = datetime.datetime.now(datetime.timezone.utc)
    if d.get("jobs") and row["started"] is None:
        sets["started"] = now
    if (new["state"] in FINAL) != (row["ended"] is not None):
        sets["ended"] = now if new["state"] in FINAL else None
    if d.get("repo") != old.get("repo"):
        sets["repo"] = _repo(tx, d.get("repo"))
    whole = dict(d, **({NEED: old[NEED]} if NEED in old else {}))
    named = "".join(f"{k} = " + (f"(SELECT id FROM tasks WHERE id = %({k})s)" if k in ("plan_id", "review_of") else f"%({k})s") + ", " for k in sets)
    tx.run(f"UPDATE tasks SET {named}doc = %(doc)s, version = version + 1, updated = now() WHERE id = %(id)s", dict(sets, doc=whole, id=row["id"]))
    row = dict(row, plan_id=new["plan_id"], repo=sets.get("repo", row["repo"]), kind=new["kind"])
    keys = sorted(k for k in {*d, *old} - {NEED, "updated"} if d.get(k) != old.get(k) or (k in d) != (k in old))
    if new["state"] != was["state"]:
        event(tx, row, "state", f"{new['title']}: {was['state']} -> {new['state']}")
    elif keys:
        event(tx, row, "system", f"{new['title']}: {', '.join(keys)} changed")
    return d


def _repo(tx, path):
    """The key of the repository in the folder `path`; its row is made when the store has not met it."""
    if not isinstance(path, str) or not path:
        return None
    from . import store_repos              # it reads through this module
    return store_repos.meet_in(tx, path)


# --- a new task --------------------------------------------------------------------------------------------------------
class _Rows:
    """`rows` in the shape `store_people` asks (a `Tx`)."""
    all = staticmethod(rows)


def new_task(make, title, base, exact, doc, heads):
    """The draft of a task or plan (`make`: `tasks.Task`); its folder claims the id, as with files. FileExistsError when `exact` is taken.
    The store is asked first: down, or this account nobody's in it, and there is not even a folder."""
    _writer()
    store_people.me(_Rows())
    root = config.tasks_dir()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    for i in range(1 if exact else 100):
        tid = base if i == 0 else f"{base}-{i}"
        try:
            if exists(tid):
                raise FileExistsError(f"task {tid} exists")
            (root / tid).mkdir(mode=0o700)
        except FileExistsError:
            if exact:
                raise
            continue
        t = make(root / tid)
        t.draft = {"doc": dict(doc, id=tid, title=title), "texts": {}, "marks": {}, "notes": [(n, f"{h} ({tid})\n") for n, h in heads]}
        return t
    raise RuntimeError("could not allocate a task directory")


def save(t, asked=""):
    """The draft becomes a task: its row, texts, notes and decision markers in one transaction. When that fails it stays a draft
    (`Task.drafting` cleans up); not when it is unknown whether it was saved."""
    d = t.draft
    if d is None:
        return
    from . import store_plans, store_routes
    try:
        with transaction() as tx:
            doc = clean(d["doc"])
            c = _cols(doc)
            up = tx.one("SELECT person FROM tasks WHERE id = %(id)s", {"id": c["review_of"] or c["plan_id"]}) or {}     # its plan's owner
            row = dict(c, id=t.id, repo=_repo(tx, doc.get("repo")), person=up.get("person") or _now.who, doc=doc,
                       ended=datetime.datetime.now(datetime.timezone.utc) if c["state"] in FINAL else None)
            tx.run("INSERT INTO tasks (id, kind, title, state, repo, plan_id, review_of, req_id, owner, priority, beacon_run, ended, person, doc, "
                   "created, updated) VALUES (%(id)s, %(kind)s, %(title)s, %(state)s, %(repo)s, (SELECT id FROM tasks WHERE id = %(plan_id)s), "
                   "(SELECT id FROM tasks WHERE id = %(review_of)s), %(req_id)s, %(owner)s, %(priority)s, %(beacon_run)s, %(ended)s, %(person)s, "
                   "%(doc)s, now(), now())", row)
            lock([t])                                                       # refused in another's private repository
            for name, body in d["texts"].items():
                _text(tx, t.id, TEXTS[name], 1, body)
            for name, body in d["notes"]:
                _note(tx, t.id, name, body)
            store_plans.put_marks(tx, t.id, d["marks"])
            event(tx, row, "created", f"{c['kind']} created: {c['title']}")
            store_routes.first(tx, row, doc, d["texts"].get("checklist.md", ""), asked)
    except BaseException as e:
        if getattr(e, "unsure", False):
            t.draft = None
        raise
    t.draft = None


# --- texts and books ---------------------------------------------------------------------------------------------------
def _text(tx, owner, name, rev, body):
    body = clean(body)
    tx.run("INSERT INTO texts (owner, name, rev, body, sha256, actor, at) VALUES (%(o)s, %(n)s, %(r)s, %(b)s, %(s)s, %(a)s, now())",
           {"o": owner, "n": name, "r": rev, "b": body, "s": hashlib.sha256(body.encode("utf-8")).hexdigest(), "a": tx._actor})


def _note(tx, owner, name, body):
    tx.run("INSERT INTO notes (owner, book, at, actor, body) VALUES (%(o)s, %(k)s, now(), %(a)s, %(b)s)",
           {"o": owner, "k": BOOKS[name], "a": tx._actor, "b": clean(body)})


def _last(tid, name):
    return next(iter(rows("SELECT rev, body FROM texts WHERE owner = %(o)s AND name = %(n)s ORDER BY rev DESC LIMIT 1", {"o": tid, "n": TEXTS[name]})), None)


def read(t, name, default=""):
    """A text's newest revision, or a whole book."""
    if t.draft is not None:
        got = [t.draft["texts"][name]] if name in t.draft["texts"] else [b for n, b in t.draft["notes"] if n == name]
    elif name in TEXTS:
        got = [last["body"] for last in [_last(t.id, name)] if last]
    elif name == "decisions.md" and watch_round.paged() and _now.tx is None:
        from . import store_board                           # one question for all books of a page
        got = [b[1] for b in [store_board.log(t.id)] if b]
    else:
        got = [r["body"] for r in rows("SELECT body FROM notes WHERE owner = %(o)s AND book = %(k)s ORDER BY id", {"o": t.id, "k": BOOKS[name]})]
    return "".join(got) if got else default


def append(t, name, text):
    """`Task.append`: a book gets a note, a text a new revision."""
    body = text.rstrip("\n") + "\n"
    if t.draft is not None:
        if name in TEXTS:
            t.draft["texts"][name] = t.draft["texts"].get(name, "") + body
        else:
            t.draft["notes"].append((name, body))
        return
    with transaction() as tx:
        row = locked_row(t)
        if name in TEXTS:
            last = _last(t.id, name) or {"rev": 0, "body": ""}
            _text(tx, t.id, TEXTS[name], last["rev"] + 1, last["body"] + body)
            event(tx, row, "system", f"{row['title']}: {TEXTS[name]} added to")
            return
        _note(tx, t.id, name, body)
        lines = [ln for ln in body.splitlines() if ln.strip()] or [""]
        if name == "decisions.md":              # `## <time> · <what> <of what>`: the act; its reasons are in the book
            event(tx, row, "decision", lines[0].partition(" · ")[2] or lines[0], trust="orchestrator")
        else:
            event(tx, row, "system", "note: " + (lines[1] if len(lines) > 1 and lines[0].startswith("## ") else lines[0]), trust="orchestrator")


def write(t, name, text):
    """A text's new content: a new revision, unless it is the same."""
    if t.draft is not None:
        t.draft["texts"][name] = text
        return
    with transaction() as tx:
        row, last = locked_row(t), _last(t.id, name)
        if last is None or last["body"] != clean(text):
            _text(tx, t.id, TEXTS[name], last["rev"] + 1 if last else 1, text)
            event(tx, row, "system", f"{row['title']}: {TEXTS[name]} written")


# --- the lists --------------------------------------------------------------------------------------------------------
def ids():
    """Every task, plan and review that is not hidden and not in a private repository of somebody else, by id. In a round the documents that changed come along, in one answer."""
    base, seen = _seen()
    if seen is not None:
        shown = [i for i, (_, hidden) in seen.items() if not hidden]
        old = [i for i in (seen if watch_round.paged() else shown) if _docs.get((*base, i), (None,))[0] != seen[i][0]]
        for r in rows("SELECT id, version, (doc - 'review_need')::text AS doc FROM tasks WHERE id = ANY(%(ids)s)", {"ids": old}) if old else ():
            _docs[(*base, r["id"])] = (r["version"], r["doc"])
        return shown
    return [r["id"] for r in rows(f"SELECT id FROM tasks WHERE {SHOWN} ORDER BY id COLLATE \"C\"", {"person": _now.who or store_people.me(_Rows())})]


def exists(tid):
    return bool(rows("SELECT 1 AS x FROM tasks WHERE id = %(id)s", {"id": tid}))
