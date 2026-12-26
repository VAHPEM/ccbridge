# -*- coding: utf-8 -*-
"""Which repository a folder belongs to (docs/ARCHITECTURE.md "Repositories and their clones").

A repository has an id that never changes; its clones are a list of (machine, real path). The hash of a path (`path_hash`) is the id a
new repository gets, and after that only finds the row. The rows are in `<CCBRIDGE_HOME>/repos.json`, or with `store=on` in the table
`repos` (`store_repos`, same shape): {id: {"clones": [{"machine", "path"}], "was": [paths it had], "origin", "queue", "second",
"left": [deleted clones], "names", "handed", "gone"}}; in the file every row is of this home, whatever machine it names (a host name changes).

- `key(path)` only reads. A path of a row: its id. Else the one repository with the same `origin` (`repoaddr.address`); else the path's hash,
  or another id when a repository that moved away has that one.
- `meet(path)` writes down what `key` says, before the first thing is recorded about a folder. The first call of all puts every
  repository known today into the file, each with the key it has (`_seed`): two old folders with one `origin` stay two.
- `main(path)` is the repository's first clone here: what two paths are compared by, and what the repository is called after.
A linked worktree counts as its main checkout. No subprocess: `origin` is read from `.git/config`."""
import hashlib
import json
import os
import threading
import time

from . import config, watch_round
from .repoaddr import top
from .repoid_rows import Table, drop_in, fixed, join_in, leave_in, machine, meet_in, move_in, name_in, new_row, path_hash

FILE = "repos.json"
FRESH = 5.0                    # seconds the rows of the store are kept
_lock = threading.RLock()
_seen = {}                     # (file or store, home) -> (its stamp, the rows read last)


class Ambiguous(ValueError):
    """A name that several repositories have."""


class RepositoryListUnreadable(ValueError):
    """Without the list every id would be a guess. A page that fails shows this name."""


# --- the rows ---------------------------------------------------------------------------------------------------------
def _path():
    return config.home() / FILE


def _stored():
    """config `store` is "on", as `tasks.on` tells it: also with a config.json that cannot be loaded."""
    from . import tasks
    return tasks.on()


def _read():
    """The file's rows; {} without a file. RepositoryListUnreadable: it is broken (nobody writes over it)."""
    try:
        with open(_path(), encoding="utf-8") as f:
            doc = json.load(f)
        rows = doc["repos"]
        if all(isinstance(r, dict) and all(isinstance(c["path"], str) for c in [*(r.get("clones") or ()), *(r.get("left") or ())])
               for r in rows.values()):
            here = machine()
            for r in rows.values():
                for c in [*(r.get("clones") or ()), *(r.get("left") or ()), *(r.get("handed") or ())]:
                    c["machine"] = here
                if r.get("names"):
                    r["names"] = {here: list(r["names"].values())[-1]}
                if r.get("second"):
                    r["second"] = [here]
            return rows
    except FileNotFoundError:
        return {}
    except (OSError, KeyError, TypeError, AttributeError, ValueError):
        pass
    raise RepositoryListUnreadable(f"{_path()} is not readable as the list of repositories: repair it or take it back from a backup")


def table():
    """The rows now. Broken, or a store that is down: those this process read last; without any it raises, never an empty list. A page of the
    board asks the store by itself, once: it costs the same number of questions whatever the clock says."""
    stored = _stored()
    where = ("store" if stored else "file", str(config.home()))
    try:
        if stored:
            from . import store_repos
            stamp = (store_repos.changes(), watch_round.kept().setdefault("repoid", object()) if watch_round.paged() else int(time.monotonic() / FRESH))
        else:
            st = os.stat(_path())
            stamp = (st.st_mtime_ns, st.st_size, st.st_ino)
    except OSError:
        stamp = None                                        # no file
    with _lock:
        hit = _seen.get(where)
        if hit and hit[0] == stamp:
            return hit[1]
        try:
            rows = store_repos.rows() if stored else _read()
            t = hit[1] if hit and hit[1].rows == rows else Table(rows)       # the same object: nothing changed (`names.index`, `termguard`)
        except Exception:  # noqa: BLE001 - a page, a pane: they go on with what they know
            if hit:
                return hit[1]
            raise
        _seen[where] = (stamp, t)
        return t


def _change(fn):
    """`fn(rows)` on the file under its lock; its return value. The rows are written when they changed."""
    from . import jobs
    config.home().mkdir(parents=True, exist_ok=True, mode=0o700)
    seed = {} if _path().exists() else _seed()              # before the lock: it reads the tasks
    with jobs.locked(f"{_path()}.lock"):
        rows = _read()
        before = json.dumps(rows, sort_keys=True)
        if not _path().exists():
            rows.update(seed)
        out = fn(rows)
        if json.dumps(rows, sort_keys=True) != before:
            jobs.write_json(_path(), {"repos": rows})
    return out


def _seed():
    """Every repository known before there was this file, with the key it has."""
    from . import logs, termrepos
    paths = set(termrepos.known_paths()) if (config.home() / "term").is_dir() else \
        {os.path.realpath(p) for p in termrepos._task_repos() if isinstance(p, str) and p}       # asking makes no folder
    for d in logs.root().glob("*/repo.json"):
        from .webread import read_json
        doc = read_json(d)
        if isinstance(doc, dict) and isinstance(doc.get("repo"), str) and os.path.isdir(doc["repo"]):
            paths.add(os.path.realpath(doc["repo"]))
    rows = {}
    for p in sorted(paths):
        rows[path_hash(p)] = new_row(p)
        name_in(rows, path_hash(p))
    return rows


# --- what the rest of ccbridge asks -----------------------------------------------------------------------------------
def key(path):
    """The id of the repository in the folder `path`; nothing is written."""
    return table().find(path)[0]


def meet(path):
    """`key`, written down: called before the first thing is recorded about a folder."""
    real = top(path)
    t = table()
    rid, had = t.find(real)
    if had and real in t.clones(t.rows[rid]) and not t.rows[rid].get("gone"):
        return rid
    if _stored():
        from . import store_repos
        return store_repos.meet(real)
    return _change(lambda rows: meet_in(rows, real)[0])


def back(path):
    """`meet` for `repo restore`: the folder that was deleted lies in `path` again. -> the id it had."""
    if top(path) != os.path.realpath(path):                 # a linked worktree: its main checkout was not deleted
        return meet(path)
    return _by(lambda rows, real: meet_in(rows, real, back=True)[0], path)


def _row(t, real):
    """The id of the row the folder `real` is of now, or None. Not for a path the repository has left: whose the things recorded there are
    depends on their time (`termalias`)."""
    rid = t.paths.get(real)
    if rid is None and t.rows and os.path.isdir(real):
        rid = t.find(real)[0]
    return rid if rid in t.rows else None


def clones(path):
    """The folders of the repository on this machine that exist, its first one first; the real path alone when it has no row."""
    t, real = table(), os.path.realpath(path)
    rid = _row(t, real)
    mine = t.clones(t.rows[rid]) if rid else []
    if mine and top(real) == real and real not in mine:
        mine = mine + [real]                                 # not written down yet
    return [p for p in mine if os.path.isdir(p)] or ([real] if os.path.isdir(real) or not mine else mine[:1])


def main(path):
    """The repository's first clone here: one path for all its clones, to compare by and to call it after."""
    t, real = table(), os.path.realpath(path)
    if not t.rows or (t.paths.get(real) and t.clones(t.rows[t.paths[real]])[0] == real):
        return real
    rid = None if os.path.isdir(real) else t.left.get(real)  # a clone that was deleted: what was recorded there is the repository's
    return clones(t.clones(t.rows[rid])[0] if rid else real)[0]


def pane_id(path):
    """The key of the panes of a folder: the repository's id for its first clone, which the board shows; a further clone never takes over,
    renames or deletes the panes of the first."""
    t, real = table(), os.path.realpath(path)
    rid, had = t.find(real)
    if had and real in t.clones(t.rows[rid]) and clones(real)[0] != real:
        return hashlib.sha256(f"{real}\0clone".encode("utf-8", "surrogateescape")).hexdigest()[:12]
    return rid


def same(a, b):
    """Two folders of one repository."""
    return bool(a) and bool(b) and (os.path.realpath(a) == os.path.realpath(b) or key(a) == key(b) or main(a) == main(b))


def name(path):
    """What the settings and the merge queue call it: the folder's name of its first clone, also while that folder is missing, and after it
    has left the list; `repo rename` changes it."""
    path = os.path.normpath(str(path))
    if path == ".":
        return path
    t, real = table(), os.path.realpath(path)
    rid = _row(t, real)
    if rid and t.kept(t.rows[rid]):
        return t.kept(t.rows[rid])
    mine = t.clones(t.rows[rid]) if rid else []
    first = mine[0] if real in mine or len(mine) > 1 else main(path) if rid else real
    return os.path.basename(path if first == real else first) or "root"


def label(path):
    """Its name for a page or a folder that belongs to one repository alone: `<name>-<id>` for one that was met when the name was taken."""
    t = table()
    rid = _row(t, os.path.realpath(path))
    return name(path) + (f"-{rid}" if rid and t.second(t.rows[rid]) else "")


def folder_names(rid):
    """The names its folders on this machine have: the panes in them are called so (`orch_ident.pane_of_dir`)."""
    t = table()
    return {os.path.basename(p) or p for p in t.clones(t.rows.get(rid) or {})}


def labels_left(path):
    """The names the files of a deleted folder may have had, for its restore: with and without the id, for a restore that was killed may have
    changed the mark already."""
    t, real = table(), os.path.realpath(path)
    rid = t.put_back(real)
    r = t.rows.get(rid)
    n = r and t.called(r) or os.path.basename(real)
    return {n, f"{n}-{rid}", os.path.basename(real), label(real)}


def label_after(old, new):
    """The `label` of the folder `new`, for a rename from `old` under way: with the store its row changes last."""
    if not _stored():
        return label(new)
    rows = json.loads(json.dumps(table().rows))
    rid = move_in(rows, old, new)
    t = Table(rows)
    return t.called(rows[rid]) + (f"-{rid}" if t.second(rows[rid]) else "")


def log_home(path):
    """The path its log lines are written under (store off): the first clone on the list, also while that folder is missing."""
    t, real = table(), os.path.realpath(path)
    rid = _row(t, real)
    return next(iter(t.clones(t.rows[rid]) if rid else ()), real)


def log_folder(path):
    """The folder of its lines below `logs/`: by the path it has now, as `termalias` reads them after a rename."""
    return path_hash(log_home(path))


def handed():
    """As `termalias.renames`: when the first clone of a repository left the list, its log went on under the next one's path. On this machine:
    the same path is another folder elsewhere."""
    t = table()
    return [((h["old"],), h["new"], h["at"], 0.0) for r in t.rows.values() for h in r.get("handed") or () if h.get("machine") in (None, t.here)]


def log_ids():
    """{a folder below `logs/`: the id its page has} where they differ, for `logread`. The folder of a path that a repository left has
    a key of its own."""
    t, out = table(), {}
    for gone in (False, True):
        for rid, r in t.rows.items():
            here = t.clones(r)
            if bool(r.get("gone")) == gone and here and rid not in out.values():
                out.setdefault(path_hash(here[0]), rid)
    for rid in t.rows:
        if rid not in out:
            out[rid] = hashlib.sha256(f"{rid}\0left".encode()).hexdigest()[:12]
    return {f: k for f, k in out.items() if f != k}


def further(path):
    """A clone that is not the repository's first one here."""
    return bool(table().rows) and main(path) != os.path.realpath(path)


def named(text):
    """The first clones of the repositories that have this name and lie on this machine."""
    t = table()
    firsts = [next((p for p in t.clones(r) if os.path.isdir(p)), None) for r in t.rows.values() if not r.get("gone") and t.called(r) == text]
    return sorted(p for p in firsts if p)


def only(path):
    """Refuse a name that two repositories have, with both paths."""
    n = name(path)
    others = sorted({*named(n), main(path)})
    if len(others) > 1:
        raise Ambiguous(f"{len(others)} repositories are named {n!r}: {', '.join(others)}. Rename one (`ccbridge repo rename`), or give "
                        f"the setting under the repository's id: {', '.join(f'{key(p)} = {p}' for p in others)}")
    return n


def setting(values, path, default=None, strict=True):
    """What the dictionary `values` of the configuration says about a repository: under its id, else under its name. `strict`: a name that
    two repositories have is refused (`only`), once there is a value under it."""
    if not isinstance(values, dict) or not path:
        return default
    rid = key(str(path)) if values else None
    if rid in values:
        return values[rid]
    n = name(path)
    if n not in values:
        return default
    if strict:
        only(path)
    return values[n]


def listed(names, path):
    """`setting` for a list of names: whether the repository is on it."""
    return bool(setting(dict.fromkeys(names or (), True), path))


# --- by hand, rename, delete ------------------------------------------------------------------------------------------
def move(old, new, undos):
    """For `termrename`, before the folder is moved (a path it is to have counts once the folder is there); its undo goes to `undos`. With
    the store it is `store_people.renamed` that does it, in the rename's transaction. -> the id."""
    meet(old)
    _keep_queue(old)
    if _stored():
        return key(old)
    was = {}

    def fn(rows):
        before = json.loads(json.dumps(rows))
        rid = move_in(rows, old, new)
        was.update({k: r for k, r in before.items() if rows[k] != r})
        return rid
    rid = _change(fn)
    undos.append(lambda: _change(lambda rows: rows.update(was)))
    return rid


def drop(path):
    """For `repo delete` and `repo forget`, once the folder is gone. Never raises: the row stays then, as of a folder that is missing."""
    try:
        if key(path) in table().rows:
            _keep_queue(path)
            _by(lambda rows, real: drop_in(rows, real), path)
    except Exception as e:  # noqa: BLE001 - the store is away, the list cannot be written
        from . import termrepos
        termrepos._log_to("delete.log", f"{path} stays on the list of repositories: {type(e).__name__}: {e}")


def _by(fn, path, tasks_go=False):
    real = top(path)
    if _stored():
        from . import store_repos
        return store_repos.change(lambda rows: fn(rows, real), real if tasks_go else None)
    return _change(lambda rows: fn(rows, real))


def may_go(clone, join=False):
    """ValueError when `clone` cannot be taken out of its repository (`fixed`; `join`: to another one). Asked before `join` and
    `leave` write anything; what counts is the same question under the lock (`join_in`, `leave_in`)."""
    t, real = table(), top(clone)
    rid, had = t.find(real)
    why = had and fixed(t.rows[rid], real, t.here, join)
    if why:
        raise ValueError(why)


def join(clone, repo):
    """`ccbridge repo join`: -> whether something changed."""
    real = top(clone)
    if key(real) != key(repo):
        may_go(real, join=True)
    rid = meet(repo)
    if key(real) == rid and table().find(real)[1]:
        return False
    return _by(lambda rows, p: join_in(rows, p, rid), clone, tasks_go=True)


def leave(clone):
    """`ccbridge repo leave`: -> the new id."""
    may_go(clone)
    _keep_queue(clone)
    return _by(leave_in, clone, tasks_go=True)


def _state(folder):
    from . import jobs, mergeq
    st = mergeq.read(folder) if _stored() else jobs.read_json(config.home() / "mergeq" / folder / "state.json", None)
    return st if isinstance(st, dict) else {}


def _queue_of(folder):
    """The repository whose merge queue lies in `mergeq/<folder>`: the path in its state, None without a queue."""
    return _state(folder).get("repo") or None


def _left_queue(t, n, theirs, path):
    """The queue `n` of the folder `theirs` is this repository's: from before there was a list, and the folder was moved by hand since.
    Its tasks say so; when they do not, no other repository has the name."""
    if os.path.isdir(theirs) or t.row_of(os.path.realpath(theirs)) is not None:
        return False
    from . import mergeq, tasks
    st = _state(n)
    ids = [e.get("task") for e in [*(st.get("queue") or ()), *mergeq.in_batch(st)] if isinstance(e, dict)]
    repos = [tasks.Task(config.tasks_dir() / i).data.get("repo") for i in ids if isinstance(i, str) and i]
    known = {key(p) for p in repos if isinstance(p, str) and (os.path.isdir(p) or t.row_of(os.path.realpath(p)))}
    return key(path) in known if known else not set(named(n)) - {main(path)}


def queue_folder(path, record=False):
    """The folder of its merge queue below `mergeq/`: the one in its row; else its name, unless the queue there is another repository's:
    then `<name>-<id>`. `record`: written into the row, for a name that changes later."""
    rid, t = key(path), table()
    got = (t.rows.get(rid) or {}).get("queue")
    if got:
        return got
    n, theirs = name(path), None
    if not any(r.get("queue") == n for r in t.rows.values()):
        theirs = _queue_of(n)
        got = label(path) if theirs is None else n if key(theirs) == rid or _left_queue(t, n, theirs, path) else None
    got = got or f"{n}-{rid}"
    if not record or rid not in t.rows:
        return got

    def fn(rows, _real):
        r = rows[rid]
        if not r.get("queue"):
            r["queue"] = f"{n}-{rid}" if any(x.get("queue") == got for x in rows.values()) else got
        return r["queue"]
    return _by(fn, path)


def _keep_queue(path):
    """Before its name may change: the folder of the queue it has is written down."""
    folder = queue_folder(path)
    if _queue_of(folder):
        queue_folder(path, record=True)
