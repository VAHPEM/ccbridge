# -*- coding: utf-8 -*-
"""Eureka's single documents (docs/design/STORE.md 5, step 7b second half): why who waits, closes, waiting panes, a pane's billing.
Config `store` off: the files below `<home>/eureka/` and `<home>/eureka_billing.json`, as ever. On: rows of `kv`.

| file | row | an entry |
|---|---|---|
| `eureka/sched.json` | `eureka.sched` | `<round's person>/<repo>#<owner>`: the kind of its wait |
| `eureka/sched_ended.json` | `eureka.sched_ended` | `<round's person>/<repo>#<pane id>`: the task whose wiring it waited for |
| `eureka/sched_closed.json` | `eureka.sched_closed` | `<pane's person>/<repo>#<owner>`: when its pane was closed |
| `eureka/pane_wait/<key>.json` | `eureka.pane_wait.<key>` | a row each: {"repo" (path), "id" (`<repo>`), "task", "since", "person", "pid"} |
| `eureka_billing.json` | `billing.eureka` | `<pane's person>/<repo>|<pane id>`: `api` or `subscription` |

- `<repo>` is `repoid.pane_id`: a renamed repository keeps what it has. A pane is the person's in its owner's name, the shared one the
  person's whose process this is: two people with a pane 7 of one repository never read or drop each other's.
- **Nothing is written when nothing changed**: a look first, then `store_kv.change`, which looks again under the row's lock.
- **The store away**: nothing raises here but `set_billing`. What is only a note is not saved (a log line may come twice, "(task x
  ended)" once more or never); a close counts as just made, so no alarm is guessed; a pane's billing is the subscription, never the
  API unasked; `waiting(strict=True)` raises, for `pane_listed`, whose safe side is "listed".
- Lock order: `sched.lock`, `eureka_guard.lock`, the pane's, then the rows; no process is started under a row's lock."""
import hashlib
import json
import os
import time

from . import config, eureka_ids, jobs, orch_ident, repoid, store, tasks

SCHED, ENDED, CLOSED, WAIT, BILLING = "eureka.sched", "eureka.sched_ended", "eureka.sched_closed", "eureka.pane_wait.", "billing.eureka"


def _kv():
    from . import store_kv
    return store_kv


def _file(name):
    return config.home() / "eureka" / name


def _dict(d):
    return d if isinstance(d, dict) else {}


def _repo(rp):
    return repoid.pane_id(rp)


def _whose(owner):
    return orch_ident.person_of(owner) if owner else orch_ident.person()


def _mine():
    return orch_ident.person() + "/"


def _change(key, fn):
    """`fn(doc)` changes the document in place; without a change nothing is written, not even a lock taken."""
    old = _dict(_kv().read(key))
    new = json.loads(json.dumps(old))
    fn(new)
    if new != old:
        def again(d):
            d = _dict(d)
            fn(d)
            return d
        _kv().change(key, again)


def _put(gone, now):
    """For `_change`: the entries that begin with `gone` are `now`."""
    def fn(d):
        for k in [k for k in d if k.startswith(gone) and k not in now]:
            del d[k]
        d.update(now)
    return fn


# --- why who waits (`eureka_sched._note_waits`) -----------------------------------------------------------------------------
def note_waits(waits, scope, log):
    """`waits` {(rp, owner): (reason, kind)}: `log(rp, owner, reason)` for each whose kind is new; forget those of `scope` (a
    repository or None = all) that wait no longer. A round knows only its own person's entries."""
    if not tasks.on():
        p = _file("sched.json")
        old = _dict(jobs.read_json(p, {}))
        new = {k: v for k, v in old.items() if scope is not None and not k.startswith(scope + "#")}
        new.update(_waits(waits, old, lambda rp: rp, log))
        if new != old:
            jobs.write_json(p, new)
        return
    try:
        old, own = _dict(_kv().read(SCHED)), _mine()
        gone = own if scope is None else f"{own}{_repo(scope)}#"
        now = _waits(waits, old, lambda rp: own + _repo(rp), log)
        _change(SCHED, _put(gone, now))
    except store.StoreError:
        pass


def _waits(waits, old, name, log):
    new = {}
    for (rp, o), (reason, kind) in waits.items():
        k = f"{name(rp)}#{o or ''}"
        new[k] = kind
        if old.get(k) != kind:
            log(rp, o, reason)
    return new


# --- the tasks whose wiring is over (`eureka_sched._markers`) ---------------------------------------------------------------
def ended(repos):
    """-> {(repo, pid): task id}. Store on: of the round's `repos` alone; the others stay in the row (`save_ended`)."""
    if tasks.on():
        try:
            d, own = _dict(_kv().read(ENDED)), _mine()
            paths = {own + _repo(rp): rp for rp in repos} if d else {}
        except store.StoreError:
            return {}
        out = {}
        for k, tid in d.items():
            name, _, pid = k.partition("#")
            if name in paths:
                out[(paths[name], int(pid) if pid.isdigit() else pid)] = tid
        return out
    old = jobs.read_json(_file("sched_ended.json"), [])
    return {(x[0], x[1]): x[2] for x in (old if isinstance(old, list) else []) if isinstance(x, list) and len(x) == 3 and isinstance(x[0], str)}


def save_ended(ended, scope):
    """`ended` is what is left; `scope`: the one repository of this round, None = all."""
    if tasks.on():
        try:
            own = _mine()
            gone = own if scope is None else f"{own}{_repo(scope)}#"
            now = {f"{own}{_repo(rp)}#{pid}": tid for (rp, pid), tid in ended.items()}
            _change(ENDED, _put(gone, now))
        except store.StoreError:
            pass
        return
    p = _file("sched_ended.json")
    new = [[rp, pid, tid] for (rp, pid), tid in sorted(ended.items(), key=str)]
    if new != (jobs.read_json(p, []) or []):
        jobs.write_json(p, new)


# --- closes (`eureka_release`) ----------------------------------------------------------------------------------------------
def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def closes():
    """The document of closes, what is no time left out; None: the store does not answer."""
    try:
        doc = _kv().read(CLOSED) if tasks.on() else jobs.read_json(_file("sched_closed.json"), {})
    except store.StoreError:
        return None
    return {k: v for k, v in _dict(doc).items() if _num(v)}


def close_key(rp, owner):
    if tasks.on():
        return f"{_whose(owner)}/{_repo(rp)}#{owner or ''}"
    return f"{os.path.realpath(rp)}#{owner or ''}"


def note_close(rp, owner, now, keep, stands):
    """`stands(when or None)`: the note there is still good, asked once and outside the lock. Notes older than `keep` s go."""
    try:
        doc, key = closes(), close_key(rp, owner)
        if doc is None or stands(doc.get(key)):
            return

        def fn(d):
            for k in [k for k, v in d.items() if not _num(v) or now - v >= keep]:
                del d[k]
            d[key] = now
        if tasks.on():
            _change(CLOSED, fn)
        else:
            fn(doc)
            jobs.write_json(_file("sched_closed.json"), doc)
    except store.StoreError:
        pass


def closed_at(rp, owner, doc=None):
    try:
        doc = closes() if doc is None else doc
        return time.time() if doc is None else doc.get(close_key(rp, owner))
    except store.StoreError:
        return time.time()


# --- panes that wait for wiring (`eureka_guard`, under its lock; store on only) ---------------------------------------------
def _wait_key(rp, pid):
    who = _whose(eureka_ids.owner_of_pid(pid))
    seed = f"{who}/{_repo(rp)}#{eureka_ids.norm(pid)}"
    return WAIT + hashlib.sha256(seed.encode("utf-8", "surrogateescape")).hexdigest()[:16], who


def _rows():
    """[(row, document)], well-formed ones."""
    return [(k, d) for k, d in sorted(_kv().under(WAIT).items()) if isinstance(d, dict) and isinstance(d.get("repo"), str)
            and isinstance(d.get("task"), str) and isinstance(d.get("person"), str)]


def _path(d):
    """The folder now of the repository of a marker: the one it was made with, after a rename the new one."""
    t = repoid.table()
    clones = t.clones(t.rows[d["id"]]) if d.get("id") in t.rows else []
    return clones[0] if clones and d["repo"] not in clones else d["repo"]


def mark(rp, tid, pid):
    """-> "" or why it is not written down."""
    try:
        key, who = _wait_key(rp, pid)
        new = {"repo": rp, "id": _repo(rp), "task": tid or "", "since": time.time(), "person": who, **({"pid": pid} if pid != eureka_ids.SHARED else {})}
        _kv().change(key, lambda d: d if isinstance(d, dict) and {**d, "since": 0} == {**new, "since": 0} else new)
        return ""
    except store.StoreError as e:
        return f" (not noted: {e})"


def clear(rp, pid):
    try:
        key, who = _wait_key(rp, pid)
        rows = {k: d for k, d in _rows() if k == key or (_path(d), d.get("pid", eureka_ids.SHARED), d["person"]) == (rp, pid, who)}
        for k in rows:                          # one made before the folder left the repository has another key
            _kv().delete(k)
    except store.StoreError:
        pass


def waiting(strict=False):
    """[(real repo, task id or "", pid)], not another person's shared pane. A renamed repository is found by its id."""
    out = []
    try:
        for _key, d in _rows():
            pid = d.get("pid", eureka_ids.SHARED)
            if pid == eureka_ids.SHARED and d["person"] != orch_ident.person() or pid != eureka_ids.SHARED and not eureka_ids.is_owned(pid):
                continue
            out.append((_path(d), d["task"], pid))
    except store.StoreError:
        if strict:
            raise
    return out


# --- a pane's own billing (`billing`; store on only) ------------------------------------------------------------------------
def _pane(repo, pane):
    pid = eureka_ids.norm(pane)
    return f"{_whose(eureka_ids.owner_of_pid(pid))}/{_repo(os.path.realpath(str(repo)))}|{pid}"


def billing(repo, pane, unknown):
    """The pane's own choice or None; `unknown` when the store does not answer."""
    try:
        return _dict(_kv().read(BILLING)).get(_pane(repo, pane))
    except store.StoreError:
        return unknown


def set_billing(repo, pane, choice):
    """`choice` None: forget it. -> the one before. Needs the server."""
    k, was = _pane(repo, pane), []

    def fn(d):
        was.append(d.get(k))
        if choice is None:
            d.pop(k, None)
        else:
            d[k] = choice
    _change(BILLING, fn)
    return was[-1]
