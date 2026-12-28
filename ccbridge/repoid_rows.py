# -*- coding: utf-8 -*-
"""The rules of `repoid` on its rows {id: {"clones": [{"machine", "path"}], "was", "origin", "queue", "second",
"left", "names", "handed", "gone"}}: which repository a path is of, and what meeting, joining, moving and deleting a clone changes. They read the
folders and write nothing: `repoid` keeps the rows in a file, `store_repos` in the table `repos`; each calls these under its own lock.
`names`: {machine: what it is called there after its first clone there left}. `second`: the machines where another repository had its name
first. `left`: [{"machine", "path"}] of the clones that were deleted, for `repo restore`; `was` is where the repository lay before.
Settings, notes and pages lie in one home, so one machine never changes what another one calls it. `handed`: when the log went on under another clone's path (`_hand`), by machine too."""
import hashlib
import os
import re
import shlex
import time

from . import config, repoaddr
from .repoaddr import origin, top

FRESH = 5.0                    # seconds an answer about a folder without a row is kept
WAS_MAX = 20                   # old paths, and changes of the first clone, kept per repository
MACHINE = "machine-id"         # in the home, once the store has rows of it


def path_hash(path):
    """sha256 of the real path, first 12 hex: the id of a repository that is met there first."""
    return hashlib.sha256(os.path.realpath(path).encode("utf-8", "surrogateescape")).hexdigest()[:12]


def machine():
    """What the rows call this machine: an id that stays when its name changes. The one kept in the home (`keep_machine`), so a home that is
    restored on another computer keeps its rows; else made from the system's own id; else, until it is kept, the host name."""
    try:
        kept = (config.home() / MACHINE).read_text(encoding="ascii").strip()
        if re.fullmatch(r"[0-9a-f]{12}", kept):
            return kept
    except (OSError, ValueError):
        pass
    try:
        with open("/etc/machine-id", encoding="ascii") as f:
            own = f.read(100).strip()
        if re.fullmatch(r"[0-9a-f]{32}", own):              # not shown as it is: machine-id(5)
            return hashlib.sha256(f"ccbridge\0{own}".encode()).hexdigest()[:12]
    except (OSError, ValueError):
        pass
    import socket
    return socket.gethostname()


def keep_machine():
    """Before the first row with a machine in it is saved in the store."""
    p = config.home() / MACHINE
    if p.exists():
        return
    import uuid
    mine, tmp = machine(), p.with_name(f"{MACHINE}.{uuid.uuid4().hex}")
    try:
        tmp.write_text((mine if re.fullmatch(r"[0-9a-f]{12}", mine) else uuid.uuid4().hex[:12]) + "\n", encoding="ascii")
        try:
            os.link(tmp, p)                                 # whoever is first; never written over
        except FileExistsError:
            pass
    finally:
        tmp.unlink(missing_ok=True)


def well_formed(rows):
    """Are these the rows of a repos.json? AttributeError, KeyError or TypeError also say no."""
    return all(isinstance(r, dict) and all(isinstance(c["path"], str) for c in [*(r.get("clones") or ()), *(r.get("left") or ())]) for r in rows.values())


def own(rows, here=None):
    """The rows of a repos.json as the machine `here`'s (None: this one): the file lies in one home, whatever its machine was called when it was written."""
    here = here or machine()
    for r in rows.values():
        for c in [*(r.get("clones") or ()), *(r.get("left") or ()), *(r.get("handed") or ())]:
            c["machine"] = here
        if r.get("names"):
            r["names"] = {here: list(r["names"].values())[-1]}
        if r.get("second"):
            r["second"] = [here]
    return rows


class Table:
    """The rows as one reader sees them, with the paths of this machine."""

    def __init__(self, rows, here=None):
        self.rows, self.here, self.paths, self.asked = rows, here or machine(), {}, {}
        for gone in (False, True):                          # a repository that was deleted does not hide the one there now
            for rid, r in rows.items():
                if bool(r.get("gone")) == gone:
                    for p in self.clones(r):
                        self.paths.setdefault(p, rid)
        self.left = {c["path"]: rid for rid, r in rows.items() if not r.get("gone") and self.clones(r)
                     for c in r.get("left") or () if c.get("machine") in (None, self.here)}
        self.old = {p: rid for rid, r in rows.items() for p in r.get("was") or ()}

    def clones(self, r):
        return [c["path"] for c in r.get("clones") or () if c.get("machine") in (None, self.here)]

    def only_here(self, r):
        """No clone on another machine: a path in the row that does not say whose it is, is one of this machine."""
        return all(c.get("machine") in (None, self.here) for c in r.get("clones") or ())

    def called(self, r):
        """What the settings call it: the folder's name of its first clone; the name stays when that one leaves (`_hand`)."""
        return self.kept(r) or os.path.basename((self.clones(r) or [""])[0])

    def kept(self, r):
        return (r.get("names") or {}).get(self.here)

    def second(self, r):
        return self.here in (r.get("second") or ())

    def row_of(self, real):
        """The id of the row that has the path, or None. A path it had before a rename: while no other folder lies there."""
        rid = self.paths.get(real)
        if rid is None and real in self.old:
            was, r = self.old[real], self.rows[self.old[real]]
            if not os.path.isdir(real) or (self.only_here(r) and not (r.get("gone") or any(os.path.isdir(p) for p in self.clones(r)))):
                # moved; or not moved yet
                rid = was
        return rid

    def inside(self, path):
        """The top folder of the repository `path` lies in: the nearest one up with a `.git`, or a known one that was deleted; without any,
        `path`."""
        at = real = os.path.realpath(path)
        while not os.path.exists(os.path.join(at, ".git")):
            if self.row_of(at) is not None and (at == real or not os.path.isdir(at)):
                return at
            if os.path.dirname(at) == at:
                return path
            at = os.path.dirname(at)
        return at

    def find_in(self, path):
        """The id of the repository `path` lies in."""
        return self.find(self.inside(path))[0]

    def same_origin(self, real):
        """The ids of the repositories with this folder's `origin`."""
        mine = origin(real)
        return [rid for rid, r in self.rows.items() if not r.get("gone") and mine in self.origins(r)] if mine else []

    def origins(self, r):
        live = {origin(p) for p in self.clones(r) if os.path.isdir(os.path.join(p, ".git"))}
        kept = r.get("origin")
        if kept and kept.startswith("file:") and not self.only_here(r):          # that folder may be another machine's
            kept = None
        return (live or {kept}) - {None}

    def put_back(self, real):
        """The id of the folder `real` that a restore brings back: the row it was deleted from last (`drop_in`), else as ever."""
        return next((rid for rid, r in self.rows.items() if _in_left(r, real, self.here)), None) or self.find(real)[0]

    def find(self, path):
        """-> (id, whether a row has the path)."""
        real = os.path.realpath(path)
        rid = self.row_of(real)
        if rid is not None:
            return rid, True
        if not self.rows:
            return path_hash(real), False
        hit = self.asked.get(real)
        if hit and time.monotonic() - hit[1] < FRESH:
            return hit[0], False
        rid = self._new(real)
        self.asked[real] = (rid, time.monotonic())
        return rid, False

    def _new(self, real):
        up = top(real)
        if up != real:
            return self.find(up)[0]
        same = self.same_origin(real)
        if len(same) == 1:
            return same[0]
        rid = path_hash(real)
        if rid not in self.rows or not os.path.isdir(real):
            return rid
        n = 2                                               # it belongs to a repository that lies elsewhere now
        while (rid := hashlib.sha256(f"{real}\0{n}".encode("utf-8", "surrogateescape")).hexdigest()[:12]) in self.rows:
            n += 1
        return rid


def _in_left(r, path, here):
    return any(c["path"] == path and c.get("machine") in (None, here) for c in r.get("left") or ())


def _left(r, path, here, add):
    """`path` is (`add`) or is no longer a deleted clone of the repository `r`."""
    left = [c for c in r.get("left") or () if not (c["path"] == path and c.get("machine") in (None, here))]
    left = (left + [{"machine": here, "path": path}] * add)[-WAS_MAX:]
    if left:
        r["left"] = left
    else:
        r.pop("left", None)


def new_row(real, here=None):
    o = origin(real)
    return dict({"clones": [{"machine": here or machine(), "path": real}]}, **({"origin": o} if o else {}))


def name_in(rows, rid, here=None, back=False):
    """Mark a repository whose name another one has already: `second` stays while both keep their names, so a page's address does too.
    `back`: it was away and has the name and the mark it had, unless another one took the name without a mark meanwhile."""
    t = Table(rows, here)
    r, mine = rows[rid], t.called(rows[rid])
    if back and t.second(r):
        return
    marked = [m for m in r.pop("second", None) or () if m != t.here]
    if mine and any(k != rid and not x.get("gone") and t.called(x) == mine and not (back and t.second(x)) and
                    any(repoaddr.there(p) for p in t.clones(x)) for k, x in rows.items()):
        marked.append(t.here)
    if marked:
        r["second"] = marked


def _call(r, here, name=None):
    """What it is called on the machine `here`; None: after its first clone there."""
    names = {m: n for m, n in (r.pop("names", None) or {}).items() if m != here}
    if name:
        names[here] = name
    if names:
        r["names"] = names


def _hand(r, was, now, here, name=None):
    """The first clone here was `was` and is `now`: from this moment the log is written there (`repoid.handed`). `name`: what the
    repository was called and still is."""
    if was and now and was != now:
        r["handed"] = (list(r.get("handed") or ()) + [{"machine": here, "old": was, "new": now, "at": time.time()}])[-WAS_MAX:]
        if name and name != os.path.basename(now):
            _call(r, here, name)


def fixed(r, clone, here, join=False):
    """Why `clone` cannot be taken out of its repository `r` (`leave_in`, `join_in`), or None. Once `handed` has a note of this machine, what
    was made in one clone counts for another, and nothing tells whose a goal, a task or a log line would be after a parting. `join`: to another
    repository, which the first clone cannot while others are on the list: they would be handed its work (`repo leave` never takes it)."""
    if any(h.get("machine") in (None, here) for h in r.get("handed") or ()):
        return (f"{clone} cannot be taken out of its repository: the first clone of it was once deleted or moved by hand, so what was made in one clone "
                f"counts for another now. Nothing was changed. What works: `git clone --origin source {shlex.quote(clone)} <new folder>` makes a repository of its own, "
                "which can be joined to another one")
    mine = Table({}, here).clones(r)
    if join and len(mine) > 1 and mine[0] == clone:
        return (f"{clone} is the first clone of its repository, and others are on its list: {', '.join(mine[1:])}. Nothing was changed. What works: "
                "take those out first, with `ccbridge repo leave <clone>`, or with `ccbridge repo forget <clone>` when its folder is gone and it has "
                f"plans or tasks; or `git clone --origin source {shlex.quote(clone)} <new folder>` makes a repository of its own, which can be joined")
    return None


def _may_go(r, clone, here, join=False):
    why = fixed(r, clone, here, join)
    if why:
        raise ValueError(why)


def meet_in(rows, real, here=None, back=False):
    """`meet` on `rows` (the caller holds the lock, in the store the transaction's). `back`: a restore put this very folder back, so it is
    the repository it was, whatever its `origin` is now. -> (id, whether its row changed)."""
    t = Table(rows, here)
    rid = t.put_back(real) if back else t.find(real)[0]
    r = rows.get(rid)
    if r is None:
        rows[rid] = new_row(real, here)
        name_in(rows, rid, here)
        return rid, True
    mine = t.clones(r)
    if real in mine and not r.get("gone"):
        return rid, False
    if real not in mine:
        if not os.path.isdir(real):                         # a path it had before, or no folder at all
            return rid, False
        if back:                                            # what was met there meanwhile is gone
            for other in rows.values():
                if other is not r:
                    _without(other, real, t.here)
        # moved by hand: the folder that is gone leaves the list. A restore moves nothing: only a clone that was deleted as well leaves
        lost = [p for p in mine if not repoaddr.there(p) and (r.get("gone") or not back)]
        name = t.called(r) if back or len(lost) < len(mine) else None            # else it is called after the folder it has now
        r["clones"] = [c for c in r.get("clones") or () if c["path"] not in lost or c.get("machine") not in (None, t.here)] + \
                      [{"machine": t.here, "path": real}]
        if lost:
            r["was"] = ([p for p in r.get("was") or () if p not in lost] + lost)[-WAS_MAX:]
            _hand(r, mine[0], t.clones(r)[0], t.here, name)
        if t.kept(r) == os.path.basename(t.clones(r)[0]):
            _call(r, t.here)                                # its folder says it
    _left(r, real, t.here, add=False)
    o = origin(real)
    gone = r.pop("gone", None)
    another = gone and not back and o != r.get("origin")    # not the deleted one put back: a new one in its folder
    if another:
        r.pop("origin", None)
    if o:
        r["origin"] = o
    if another or not (mine or back or real in (r.get("was") or ())):            # its name here is new
        _call(r, t.here)
        name_in(rows, rid, here)
    elif gone or not mine:
        name_in(rows, rid, here, back=True)
    return rid, True


def join_in(rows, clone, rid, here=None):
    """`clone` belongs to the repository `rid` from now on."""
    t = Table(rows, here)
    was, had = t.find(clone)
    if was == rid and had:
        return False
    if had:
        _may_go(rows[was], clone, t.here, join=True)
    r = rows[rid]
    for other in rows.values():
        if other is not r:
            had = bool(other.get("clones"))
            _without(other, clone, t.here)
            if had and not other["clones"]:                   # all of it is `rid` now, as its tasks are: also what a restore brings back
                for c in other.pop("left", None) or ():
                    _left(r, c["path"], c.get("machine") or t.here, add=True)
                # notes of other machines only: with one of this machine `clone` had to stay
                more = [*(r.get("handed") or ()), *(other.pop("handed", None) or ())]
                if more:
                    r["handed"] = sorted(more, key=lambda h: h["at"])[-WAS_MAX:]
    r["clones"] = list(r.get("clones") or ()) + [{"machine": t.here, "path": clone}]
    r.pop("gone", None)
    return True


def leave_in(rows, clone, here=None):
    """`clone` is a repository of its own. -> its new id."""
    t = Table(rows, here)
    rid = t.paths.get(clone)
    if rid is None or len(rows[rid].get("clones") or ()) < 2:
        raise ValueError(f"{clone} is not one of several clones of a repository: nothing was changed")
    _may_go(rows[rid], clone, t.here)
    _without(rows[rid], clone, t.here)
    new, n = path_hash(clone), 2
    while new in rows and not (rows[new].get("gone") and not rows[new].get("clones") and not rows[new].get("left")):
        new, n = hashlib.sha256(f"{clone}\0{n}".encode("utf-8", "surrogateescape")).hexdigest()[:12], n + 1
    rows[new] = new_row(clone, t.here)
    name_in(rows, new, here)
    return new


def _without(r, path, here, deleted=False):
    """`deleted`: the folder may be put back (`repo restore`), so its path is noted, and the last one here leaves the name."""
    left = [c for c in r.get("clones") or () if not (c["path"] == path and c.get("machine") in (None, here))]
    if len(left) != len(r.get("clones") or ()):
        t = Table({}, here)
        was, name = t.clones(r)[0], t.called(r)
        r["clones"] = left
        now = next(iter(t.clones(r)), None)
        _hand(r, was, now, here, name)
        if deleted:
            _left(r, path, here, add=True)
        if not now and deleted:
            _call(r, here, name)
            r["was"] = ([p for p in r.get("was") or () if p != path] + [path])[-WAS_MAX:]
        elif not now:
            _call(r, here)                                  # no clone here any more: the next one gives its own name
        if not left:
            r["gone"] = True


def move_in(rows, old, new, here=None):
    """The folder `old` lies in `new` now. -> its id, which stays."""
    rid, _ = meet_in(rows, old, here)
    t, r = Table(rows, here), rows[rid]
    for other in rows.values():
        if other is not r:
            _without(other, new, t.here)                     # what lay there is gone
    if new not in t.clones(r):
        known = old in t.clones(r)
        if t.clones(r)[:1] in ([], [old]):
            _call(r, t.here)                                # called after its folder again
        r["clones"] = [dict(c, path=new) if c["path"] == old and c.get("machine") in (None, t.here) else c for c in r["clones"]] + \
                      ([] if known else [{"machine": t.here, "path": new}])
        r["was"] = ([p for p in r.get("was") or () if p not in (old, new)] + [old])[-WAS_MAX:]
        r.pop("gone", None)
        name_in(rows, rid, here)
    return rid


def drop_in(rows, path, here=None):
    """The folder is deleted or forgotten: one of several clones leaves the list, the last one keeps its id. A restore finds the row by `left`; the
    last deletion of a path counts."""
    t = Table(rows, here)
    rid = t.paths.get(path)
    if rid is None:
        return
    for r in rows.values():
        _left(r, path, t.here, add=False)
    if len(rows[rid].get("clones") or ()) > 1:
        _without(rows[rid], path, t.here, deleted=True)
    else:
        rows[rid]["gone"] = True
        _left(rows[rid], path, t.here, add=True)
