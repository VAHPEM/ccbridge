# -*- coding: utf-8 -*-
"""Pane ids of the Terminal tab (G-13 design "Sessions"): an int 0-7 as before (0 the shell, 1-6 Claude Code, 7 the
repo's shared Eureka, `SHARED`) or the string `e:<owner>`, the Eureka of one owner: `<repo-name>/p<1-6>` (a pane
orchestrator) or `app:<name>` (an app-chat orchestrator). Several Eurekas may run per repo, one per owner.

A pid string reaches file paths (the pane dir is a hash of (repo key, pid), the notes file is named by the owner):
`norm` validates it before any path use and raises ValueError otherwise. Int ids hash exactly as before, so every
existing pane dir keeps its name. `of_owner(owner)` (None = shared -> 7) and `owner_of_pid` are inverses.
`live(key, rp)` / `open_pids()` / `pids_of(key)` read the pane dirs' role.json ({"role": "eureka", "repo", "owner"},
written by `termsess.start`) and trust one only when its dir name is the hash of (its repo's key, of_owner(owner)):
any process of a pane can write its own dir's files, the name it cannot choose. Standard library only."""
import hashlib
import json
import os
import re

from . import watch_round

OVERVIEW = "ov"                    # the one Overview pane of this machine (`overview_ids`): kind "overview"
SHARED = 7                         # the shared Eureka (REQs without an owner): pane 7, its dir name unchanged
PANES = range(8)                   # = termsess.PANES: the int panes
# a pane orchestrator `<repo-name>/p<N>` (no control character, no "/", no "#": the sessions.json key separator, in
# the name) or an app chat `app:<name>`
OWNER_RE = re.compile(r"[^\s/#\x00-\x1f\x7f][^/#\x00-\x1f\x7f]{0,199}/p[1-6]|app:[a-z0-9][a-z0-9-]{0,39}")


def valid_owner(owner):
    from . import orch_ident            # another person's has `<person>:` in front
    return isinstance(owner, str) and orch_ident.canon(owner) == owner and OWNER_RE.fullmatch(orch_ident.bare(owner)) is not None


def is_owned(pid):
    """`pid` is a valid `e:<owner>` string."""
    return isinstance(pid, str) and pid.startswith("e:") and valid_owner(pid[2:])


def valid(pid):
    """Any pane id: an int 0-7 (not a bool), a valid `e:<owner>` string or the Overview pane's `"ov"`."""
    return is_owned(pid) or pid == OVERVIEW or (isinstance(pid, int) and not isinstance(pid, bool) and pid in PANES)


def norm(pid):
    """What a pane dir's name is hashed from: a non-negative int as is (also an ASCII-digit string: `int()` did that
    before), a valid `e:<owner>` string and `"ov"` as is; ValueError for anything else (before any path use)."""
    if isinstance(pid, int) and not isinstance(pid, bool) and pid >= 0:
        return pid
    if isinstance(pid, str) and pid.isascii() and pid.isdigit() and len(pid) < 4:
        return int(pid)
    if is_owned(pid) or pid == OVERVIEW:
        return pid
    raise ValueError(f"not a pane id: {pid!r}")


def kind(pid):
    """"shell" (0), "eureka" (7 and every `e:` id), "overview" ("ov"), else "claude"."""
    return "shell" if pid == 0 else "overview" if pid == OVERVIEW else "eureka" if pid == SHARED or is_owned(pid) else "claude"


def of_owner(owner):
    """An owner value (None = shared) -> its Eureka's pane id: 7, else "e:<owner>". ValueError on a bad owner."""
    if owner is None:
        return SHARED
    if not valid_owner(owner):
        raise ValueError(f"not an owner: {owner!r}")
    return "e:" + owner


def owner_of_pid(pid):
    """A Eureka pane id -> its owner (None for the shared pane 7); ValueError for any other id."""
    if type(pid) is int and pid == SHARED:
        return None
    if is_owned(pid):
        return pid[2:]
    raise ValueError(f"not a Eureka pane id: {pid!r}")


def owner_field(pid):
    """role.json's owner part: {"owner": owner} of an `e:` pid; none for pane 7 (its record as before: absent = shared)."""
    return {"owner": pid[2:]} if is_owned(pid) else {}


def gate_ready():
    """An owner's Eureka may start: the role gate knows `e:` dirs (G-13 wave 2 sets `eureka_role.KNOWS_OWNERS = True`).
    Until then a process under an `e:` host would count as Factory (`eureka_role._pane_role` knows only pane 7's dir)."""
    from . import eureka_role
    return getattr(eureka_role, "KNOWS_OWNERS", False) is True


def closable(pid):
    """A pane id `termsess.forget` takes: any valid one (a repo's last Claude pane is refused there: `termclose`)."""
    return valid(pid)


def slug(owner):
    """The owner as a file name (notes file), injective: its readable part ("/" ":" and the like -> "-") plus 12 hex
    of its sha256, so `app:x-p1` and `app-x/p1` never share a file (the owner is validated: no ".." or NUL)."""
    o = of_owner(owner)[2:]
    digest = hashlib.sha256(o.encode("utf-8", "surrogateescape")).hexdigest()
    return re.sub(r"[^A-Za-z0-9._-]", "-", o)[:60] + "-" + digest[:12]


def session_split(k):
    """A sessions.json key `<real path>#<pid>` -> (path, pane id as written: "3" or "e:<owner>"), or (None, None).
    No pid holds "#" (an owner may not), so the last "#" splits it, as every reader of the file does."""
    path, sep, pane = k.rpartition("#") if isinstance(k, str) else ("", "", "")
    return (path, pane) if sep else (None, None)


def label(name, pid):
    """`CCBRIDGE_TERM_PANE` of a Eureka pane: `<name>:eureka` (shared) or `<name>:eureka:<owner>`; a label only."""
    owner = owner_of_pid(pid)
    return f"{name}:eureka" + (f":{owner}" if owner else "")


# --- the pane dirs' role records --------------------------------------------------------------------------------
def _roles():
    """[(dir, role.json doc, its mtime)] of every pane dir with a readable Eureka role.json; creates nothing."""
    from . import config
    base, out = config.home() / "term", []
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return out
    for name in names:
        p = base / name / "role.json"
        try:
            doc, mtime = watch_round.load(p), os.stat(p).st_mtime
        except (OSError, ValueError, UnicodeDecodeError):
            continue
        if isinstance(doc, dict) and doc.get("role") == "eureka":
            out.append((base / name, doc, mtime))
    return out


def _pid_of(doc):
    """role.json's pane id (owner absent / null = shared), or None when its owner is malformed."""
    try:
        return of_owner(doc.get("owner"))
    except ValueError:
        return None


def _name(key, pid):
    from . import termsess
    return termsess.pane_path(key, pid).name


def open_pids():
    """[(real repo path, pid, launch time)] of every listed Eureka pane (any repo, any owner): a dir whose role.json
    names a repo and owner whose recomputed `pane_path(key of the repo, of_owner(owner))` is that dir, with a
    state.json (started, not forgotten); launch time = role.json's mtime."""
    from . import webterm
    out = []
    for d, doc, mtime in _roles():
        rp, pid = doc.get("repo"), _pid_of(doc)
        if not isinstance(rp, str) or not rp or pid is None or not (d / "state.json").exists():
            continue
        try:
            if _name(webterm.repo_key(rp), pid) == d.name:
                out.append((rp, pid, mtime))
        except (ValueError, OSError):
            continue
    return out


def _keys(repo):
    """The pane keys of the repo path `repo` (`termrepos.pane_keys`: its webterm key and its real path)."""
    from . import webterm
    real = os.path.realpath(repo)
    return (webterm.repo_key(real), real)


def live(key, rp=None):
    """The listed Eureka pane ids (7 and `e:`) under the repo key `key`: role.json's repo has that key (and is `rp`
    when given, by real path), its dir is named by (key, owner) and holds a state.json."""
    real = os.path.realpath(rp) if rp else None
    out = []
    for d, doc, _ in _roles():
        pid, repo = _pid_of(doc), doc.get("repo")
        if pid is None or not isinstance(repo, str) or not repo or not (d / "state.json").exists():
            continue
        if _name(key, pid) == d.name and key in _keys(repo) and real in (None, os.path.realpath(repo)):
            out.append(pid)
    return out


def _candidates():
    """Every `e:` pid ccbridge recorded anywhere: role.json owners, started.json `pane`s (both written by
    `termsess.start`) and the pids of sessions.json keys (`termlaunch.session_for`, outside any pane dir)."""
    from . import config
    base, out = config.home() / "term", {pid for _, doc, _ in _roles() for pid in [_pid_of(doc)] if is_owned(pid)}
    try:
        names = os.listdir(base)
    except OSError:
        names = []
    for name in names:
        try:
            out.add((watch_round.load(base / name / "started.json") or {}).get("pane"))
        except (OSError, ValueError, UnicodeDecodeError, AttributeError, TypeError):   # a list "pane": unhashable
            continue
    try:
        with open(base / "sessions.json", encoding="utf-8") as f:
            data = json.load(f)
        out.update(session_split(k)[1] for k in (data if isinstance(data, dict) else {}))
    except (OSError, ValueError, UnicodeDecodeError):
        pass
    return {pid for pid in out if is_owned(pid)}


def pids_of(key):
    """Every pane id that may have a dir under the repo key `key`: the ints 0-7, then each `e:` pid ccbridge recorded
    (`_candidates`) whose dir, named by (key, pid), exists, running or stopped (repo rename / delete / forget). The
    dir name is the proof, a record only says which pid to hash: a pane that deletes or rewrites its own role.json
    still moves with its repo, while a record naming another dir adds nothing."""
    from . import termsess
    return list(PANES) + sorted(p for p in _candidates() if termsess.pane_path(key, p).is_dir())
