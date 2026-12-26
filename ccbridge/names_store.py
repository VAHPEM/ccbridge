# -*- coding: utf-8 -*-
"""The short-name store (`names.py` reads it): `~/.ccbridge/names.json`, written only here, under `names.lock`
(innermost: taken after a dossier's flock is released, never with another lock held inside it), atomically
(`jobs.write_json`). Display only: dossiers, folders, branches and history keep their ids.

    {"v": 1, "items": {<dossier id>: ITEM}}
    plan   {"kind": "plan", "path": REPO, "created": TS, "title": T, "n": 3}                      -> P3
    task   {"kind": "task", "path": REPO, "created": TS, "title": T, "nums": [NUM, ...]}       -> the last NUM
           NUM {"plan": <plan id>, "n": 2} (P3.T2) | {"req": "REQ-38", "n": 1} | {"p0": 1, "n": 12} (P0.T12);
           earlier NUMs (a task linked to another plan later) keep resolving
    review {"kind": "review", "path": REPO, "created": TS, "of": <impl id>, "r": 1}             -> <impl>.R1

REPO is the repo root path at numbering time; its identity is that path now, through `termalias` (rename aliases),
so a renamed repo keeps its numbers and two repos with one folder name never share them. Numbers are never reused:
an entry is never removed, the next number is the highest one ever given in its counter + 1 (plans per repo, tasks
per plan / REQ / repo for no-plan tasks, reviews per implementation task). Config `store` "on": the items are rows of the
table `names` (`store_names`), behind the same functions. Standard library only."""
import os
import re
import time

from . import config, jobs, repoid, repoid_now, termalias, watch_round

ID_TS = re.compile(r"^t(\d\d)(\d\d)-(\d\d)(\d\d)(\d\d)")
FINAL = ("done", "abandoned")
_roots = {}


def path():
    return config.home() / "names.json"


def lock_path():
    return config.home() / "names.lock"


def _store():
    """The module `store_names` with the store on, else None."""
    from . import tasks
    if not tasks.on():
        return None
    from . import store_names
    return store_names


def read():
    if _store():
        return _store().read()
    doc = jobs.read_json(path(), None)
    if not isinstance(doc, dict) or not isinstance(doc.get("items"), dict):
        return {"v": 1, "items": {}}
    return doc


def unread():
    """`read` gave no items: is names.json there but not an index without items (garbled, closed, or written since)? Store on: it raises."""
    if _store() or stamp() is None:
        return False
    doc = jobs.read_json(path(), None)
    return not isinstance(doc, dict) or doc.get("items") != {}


def reader():
    """For whom `read` leaves out private repositories, when a request says it (`webpeople.viewing`); None: this process's person, or files."""
    return _store().reader() if _store() else None


def stamp():
    """Changes whenever `read` may give something else."""
    if _store():
        return _store().stamp()
    try:
        st = os.stat(path())
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size, st.st_ino


def repo_root(p):
    """The repo a path belongs to: the nearest folder holding `.git`; a linked worktree's `.git` file names its main
    repo (`<main>/.git/worktrees/<x>`). No `.git` above: the path itself. Cached per path (stats only)."""
    if not p:
        return ""
    p = os.path.normpath(str(p))
    if p in _roots:
        return _roots[p]
    out, d = p, p
    while True:
        g = os.path.join(d, ".git")
        if os.path.isdir(g):
            out = d
            break
        if os.path.isfile(g):
            out = d
            try:
                with open(g, encoding="utf-8") as fh:
                    line = fh.read(4096).strip()
                gd = line[len("gitdir:"):].strip() if line.startswith("gitdir:") else ""
                if "/.git/worktrees/" in gd:
                    out = gd.split("/.git/worktrees/")[0]
            except OSError:
                pass
            break
        up = os.path.dirname(d)
        if up == d:
            break
        d = up
    _roots[p] = out
    return out


class Repos:
    """Repo names after rename aliases, `termalias.renames()` read once per instance."""

    def __init__(self):
        try:
            self.rows = repoid_now.merged(termalias.renames())
        except Exception:  # noqa: BLE001 - a broken rename record: names as recorded
            self.rows = []
        self.memo, self.real = {}, {}

    def key(self, p, created=None):
        """A repo's identity: the root path now (after renames) of its first clone. Counters and refs are kept per key, so two repos
        whose folders share a name never share numbers; the name is display only."""
        if not p:
            return ""
        k = (p, created)
        if k not in self.memo:
            try:
                cur = termalias.current(p, created, self.rows) if self.rows else p
            except Exception:  # noqa: BLE001
                cur = p
            cur = cur or p
            if cur not in self.real:
                try:
                    self.real[cur] = true_case(os.path.realpath(cur))  # /var vs /private/var, Work vs work: one key
                except (OSError, ValueError):
                    self.real[cur] = os.path.normpath(cur)
            self.memo[k] = repoid.main(self.real[cur])      # all clones of a repository count as its first one
        return self.memo[k]

    def name(self, p, created=None):
        return repoid.name(self.key(p, created)) if p else ""


def _getpath(p):
    """The path as the file system spells it (macOS F_GETPATH), else None."""
    import fcntl
    try:
        fd = os.open(p, os.O_RDONLY)
    except OSError:
        return None
    try:
        out = fcntl.fcntl(fd, getattr(fcntl, "F_GETPATH", 50), b"\0" * 1024)
        return os.fsdecode(out.split(b"\0", 1)[0]) or None
    except (OSError, ValueError):
        return None
    finally:
        os.close(fd)


def true_case(p):
    """`p` in the case stored on disk (case-insensitive APFS: /x/work/foo -> /x/Work/Foo): the longest existing
    prefix is canonicalised, a missing tail kept as given."""
    head, tail = p, []
    while head and head != os.path.dirname(head):
        got = _getpath(head)
        if got and os.path.normcase(got).lower() == os.path.normcase(head).lower():
            return os.path.join(got, *reversed(tail)) if tail else got
        head, base = os.path.dirname(head), os.path.basename(head)
        tail.append(base)
    return p


def created_of(tid, d):
    """Creation time: task.json `created_ts`, else its `created`, else the id's timestamp (this year)."""
    ts = d.get("created_ts")
    if isinstance(ts, (int, float)) and not isinstance(ts, bool):
        return float(ts)
    c = d.get("created")
    if isinstance(c, str):
        try:
            return time.mktime(time.strptime(c[:19], "%Y-%m-%dT%H:%M:%S"))
        except ValueError:
            pass
    m = ID_TS.match(tid or "")
    if m:
        try:
            return time.mktime(time.strptime(time.strftime("%Y") + "".join(m.groups()), "%Y%m%d%H%M%S"))
        except ValueError:
            pass
    return 0.0


def want_of(d):
    """The counter a dossier joins at creation: ("plan",) / ("review", impl) / ("req", R) / ("tp", plan) / ("p0",)."""
    if d.get("mode") == "plan":
        return ("plan",)
    if d.get("review_of"):
        return ("review", d["review_of"])
    if d.get("req"):
        return ("req", d["req"])
    if d.get("plan"):
        return ("tp", d["plan"])
    return ("p0",)


def _num_key(num):
    if "plan" in num:
        return ("tp", num["plan"])
    if "req" in num:
        return ("req", num["req"])
    return ("p0",)


class Alloc:
    """Next numbers over a store document, kept up to date as items are assigned (one pass, no rescans)."""

    def __init__(self, doc, repos=None):
        self.doc, self.items = doc, doc["items"]
        self.repos = repos or Repos()
        self.top = {}
        for tid, e in self.items.items():
            self._count(tid, e)

    def _repo(self, e):
        return self.repos.key(e.get("path"), e.get("created"))

    def _count(self, tid, e):
        k = e.get("kind")
        if k == "plan":
            self._bump(("plan", self._repo(e)), e.get("n"))
        elif k == "review":
            self._bump(("review", e.get("of")), e.get("r"))
        elif k == "task":
            for num in e.get("nums") or []:
                key = _num_key(num)
                self._bump(key + ((self._repo(e),) if key == ("p0",) else ()), num.get("n"))

    def _bump(self, key, n):
        if isinstance(n, int):
            self.top[key] = max(self.top.get(key, 0), n)

    def _next(self, key):
        self.top[key] = self.top.get(key, 0) + 1
        return self.top[key]

    def assign(self, tid, d, want=None):
        """Number dossier `tid` (task.json data `d`) in `want` (default `want_of(d)`). -> True when it changed."""
        want = want or want_of(d)
        e = self.items.get(tid)
        base = {"path": repo_root(d.get("repo") or d.get("workdir") or ""), "created": created_of(tid, d)}
        if want[0] == "plan":
            if e:
                return False
            e = dict(base, kind="plan", title=d.get("title") or "")
            e["n"] = self._next(("plan", self._repo(e)))
        elif want[0] == "review":
            if e:
                return False
            e = dict(base, kind="review", of=want[1])
            e["r"] = self._next(("review", want[1]))
        else:
            e = dict(e) if e else dict(base, kind="task", title=d.get("title") or "", nums=[])
            if e.get("kind") != "task":
                return False
            nums = list(e.get("nums") or [])
            key = want if want[0] != "p0" else ("p0",)
            if nums and _num_key(nums[-1]) == key:
                return False
            old = [x for x in nums if _num_key(x) == key]
            if old:                     # back in a plan it was numbered in before: its number there again
                nums = [x for x in nums if x is not old[-1]] + [old[-1]]
            else:
                ck = key + ((self._repo(e),) if key == ("p0",) else ())
                field = {"tp": "plan", "req": "req", "p0": "p0"}[key[0]]
                nums.append({field: want[1] if len(want) > 1 else 1, "n": self._next(ck)})
            e["nums"] = nums
        self.items[tid] = e
        return True


def allocate(t, want=None):
    """Number dossier `t` (a `tasks.Task`) under the store's lock: plan new, task new (also review new, `--req`),
    plan link (`want=("tp", plan id)`). Never raises: a failure leaves it unnumbered (backfill numbers it). -> bool."""
    try:
        d = t.data
        if _store():
            return bool(_store().assign([(t.id, d, want)], Alloc, Repos()))
        config.home().mkdir(parents=True, exist_ok=True, mode=0o700)
        with jobs.locked(lock_path()):
            doc = read()
            if Alloc(doc).assign(t.id, d, want):
                jobs.write_json(path(), doc)
                return True
    except Exception:  # noqa: BLE001 - the dossier exists; a missing number only shows its full id
        return False
    return False


def retitle(tid, title):
    """`ccbridge rename`: the stored display title of a numbered item (the caller wrote task.json). -> bool."""
    if _store():
        return _store().retitle(tid, title)
    config.home().mkdir(parents=True, exist_ok=True, mode=0o700)
    with jobs.locked(lock_path()):
        doc = read()
        e = doc["items"].get(tid)
        if not e or e.get("kind") == "review" or e.get("title") == title:
            return False
        doc["items"][tid] = dict(e, title=title)
        jobs.write_json(path(), doc)
    return True


def backfill(dry_run=False):
    """Number every dossier not numbered yet, oldest first (`created_of`, then the id), after the existing numbers.
    Deterministic and idempotent; touches only the store (dry run: nothing). -> (newly numbered ids, kept count)."""
    root = config.tasks_dir()
    dossiers = []
    if _store():
        from . import tasks
        with watch_round.one():         # all documents in one answer
            dossiers = [(created_of(t.id, d), t.id, d) for t in tasks.all_tasks() for d in [t.data]]
    elif root.is_dir():
        for e in os.scandir(root):
            d = jobs.read_json(os.path.join(e.path, "task.json"), None) if e.is_dir() else None
            if isinstance(d, dict):
                dossiers.append((created_of(e.name, d), e.name, d))
    dossiers.sort(key=lambda x: (x[0], x[1]))

    def run(doc):
        a = Alloc(doc)
        new = [tid for _ts, tid, d in dossiers if tid not in doc["items"] and a.assign(tid, d)]
        return new, len(dossiers) - len(new)
    if dry_run:
        return run(read())
    if _store():
        have = read()["items"]
        todo = [(tid, d, None) for _ts, tid, d in dossiers if tid not in have]
        new = _store().assign(todo, Alloc, Repos()) if todo else []
        return new, len(dossiers) - len(new)
    config.home().mkdir(parents=True, exist_ok=True, mode=0o700)
    with jobs.locked(lock_path()):
        doc = read()
        new, kept = run(doc)
        if new:
            jobs.write_json(path(), doc)
    return new, kept
