# -*- coding: utf-8 -*-
"""Path and owner guards of the Terminal repos' delete / rename (review R3 F1, F2, F5, F6, F9).

APFS is case- and normalisation-insensitive while `os.path.realpath` keeps a path as typed, so "is", "lies inside"
and "contains" compare identities ((st_dev, st_ino) of the path and of each ancestor), with the string compare of the
real paths as the fast path (`inside`). `protected()`: what a delete must neither be, contain, nor lie inside
(ccbridge's own checkout / state, its frozen source, beacon_home, `~/.claude`); `system_folders()`: what it must
neither be nor contain (the standard macOS user folders, `/Applications`, `/System`, `/Library`, `/Users`,
`/Volumes`; on Linux its own: `LINUX_FOLDERS`); `path_refusal(real)`: those, plus `/`, `$HOME` and its ancestors and any volume root.

`owner_alive(rec)`: the process of a "renaming" / "deleting" record still runs: same pid and, when recorded, the same
start time (`jobs.proc_start`), so a reused pid never keeps a dead owner's mark alive. `owner_fields()`: what a new
record stores (pid, pstart, a per-call token). Standard library only."""
import hashlib
import os
import stat
import time
import uuid

from . import config, proctree, siblings

USER_FOLDERS = ("Library", "Documents", "Desktop", "Downloads", "Movies", "Music", "Pictures", "Public",
                "Applications")
SYSTEM_FOLDERS = ("/Applications", "/System", "/Library", "/Users", "/Volumes")
LINUX_USER_FOLDERS = ("Desktop", "Documents", "Downloads", "Music", "Pictures", "Public", "Templates", "Videos",
                      ".config", ".local")
LINUX_FOLDERS = ("/boot", "/dev", "/etc", "/home", "/media", "/mnt", "/opt", "/proc", "/root", "/run", "/srv", "/sys",
                 "/tmp", "/usr", "/var")
_OWN_START = {}
HOME_LABEL = "ccbridge's home"
SCRATCH_OWN = ("orchestrator", "eureka")  # ccbridge's own notes in scratch: never a deletable repo


# --- identity -----------------------------------------------------------------------------------
def ident(p, follow=True):
    """(st_dev, st_ino) of `p`, or None when it cannot be stat'ed."""
    try:
        st = os.stat(p) if follow else os.lstat(p)
    except (OSError, ValueError, TypeError):
        return None
    return (st.st_dev, st.st_ino)


def chain(p):
    """Identities of real path `p` and of every ancestor up to `/` (missing components skipped)."""
    p, out = os.path.realpath(p), []
    while True:
        i = ident(p)
        if i:
            out.append(i)
        parent = os.path.dirname(p)
        if parent == p:
            return out
        p = parent


def inside(p, root):
    """`p` is `root` or lies inside it: by real-path string, else by identity (another case, another normalisation)."""
    if not isinstance(p, str) or not p or not isinstance(root, str) or not root:
        return False
    rp, rr = os.path.realpath(p), os.path.realpath(root)
    if rp == rr or rp.startswith(rr.rstrip(os.sep) + os.sep):
        return True
    rid = ident(rr)
    return rid is not None and rid in chain(rp)


def same(a, b):
    ia = ident(a)
    return ia is not None and ia == ident(b)


def related(real, other):
    """`real` is `other`, contains it or lies inside it."""
    return inside(other, real) or inside(real, other)


# --- protected paths ----------------------------------------------------------------------------
def _real(p):
    return os.path.realpath(os.path.expanduser(str(p)))


def protected():
    """[(real path, label)] a delete must neither be, contain, nor lie inside."""
    from . import termrepos as tr
    try:
        cfg = config.load()
    except (SystemExit, Exception):  # noqa: BLE001 - a broken config.json never weakens the checks
        cfg = siblings.apply(dict(config.DEFAULTS), config.DEFAULTS)
    home = config.home()
    out = [(config.repo_root(), "ccbridge's own checkout"), (siblings.main_checkout(), "ccbridge's main checkout"),
           (cfg.get("frozen_source") or "~/labhand", "ccbridge's frozen source"), ("~/labhand", "the frozen source"),
           (siblings.locate("~/labhand"), "the frozen source"),
           (cfg.get("beacon_home") or "~/beacon-frozen", "beacon_home"), ("~/beacon-frozen", "beacon_home"),
           (home, HOME_LABEL), ("~/.ccbridge", HOME_LABEL), (config.tasks_dir(), "ccbridge's tasks"),
           (config.jobs_dir(), "ccbridge's jobs"),
           (cfg.get("worktrees_dir") or home / "worktrees", "ccbridge's worktrees"),
           ("~/.claude", "~/.claude"), (tr.claude_projects().parent, "Claude Code's config")]
    from . import ext
    out += [(d, f"ccbridge's {n} plugin") for n, d in ext.plugin_dirs(cfg)]
    return [(_real(p), label) for p, label in out if p]


def system_folders():
    """[(real path, label)] a delete must neither be nor contain (inside them is fine: ~/Documents/proj)."""
    home = _real("~")
    what, users, tops = (("Linux", LINUX_USER_FOLDERS, LINUX_FOLDERS) if proctree._linux() else
                         ("macOS", USER_FOLDERS, SYSTEM_FOLDERS))
    out = [(os.path.join(home, n), f"the {what} folder ~/{n}") for n in users]
    return out + [(_real(p), f"the {what} folder {p}") for p in tops]


def linux_trash_dir():
    """The freedesktop.org home Trash."""
    base = os.environ.get("XDG_DATA_HOME") or ""
    return os.path.join(base if os.path.isabs(base) else os.path.expanduser("~/.local/share"), "Trash")


def _linux_refusal(real):
    """What only Linux refuses: another user's home (root may move it), a folder that holds the Trash it would go to."""
    if same(os.path.dirname(real), "/home"):
        return f"{real} is a user's home folder"
    trash = linux_trash_dir()
    if any(inside(p, real) for p in (trash, os.path.join(trash, "files"), os.path.join(trash, "info"))):
        return f"{real} holds the Trash it would be moved to ({trash})"
    return None


def path_refusal(real, lies=None):
    """Why the folder at real path `real` may never be deleted, or None (no known-repo / task / job checks here).
    ccbridge's home is refused whole except a git repo strictly inside its own `scratch/`, not in `scratch/orchestrator`
    or `scratch/eureka` (`scratch_repo`). `lies`: where the folder is now, when `real` is the place it is to go back to
    (`termback`): only its `.git` is looked for there."""
    home = _real("~")
    if same(real, os.sep) or inside(home, real):
        return f"{real} is / or the home folder or one of its parents"
    if os.path.ismount(real) or same(os.path.dirname(real), "/Volumes"):
        return f"{real} is a volume root"
    for p, label in system_folders():
        if inside(p, real):
            return f"{real} is or contains {label} ({p})"
    why = _linux_refusal(real) if proctree._linux() else None
    if why:
        return why
    for p, label in protected():  # a home entry lets go only of a repo inside ITS OWN scratch (review F1)
        if related(real, p) and not (label == HOME_LABEL and not inside(p, real) and scratch_repo(real, p, lies)):
            return f"{real} is, contains or lies inside {label} ({p})"
    return None


def scratch_repo(real, home, lies=None):
    """`real` lies strictly inside `<home>/scratch` (`home`: one "ccbridge's home" entry of `protected()`), is not,
    holds and lies in none of `SCRATCH_OWN` (`scratch/orchestrator` pane notes, `scratch/eureka` Eureka notes), and
    has its own `.git` (dir or file) at its top (looked for in `lies`, when that is given): then only that home entry lets it go; every other check applies."""
    real = _real(real)
    try:
        st = os.lstat(os.path.join(lies or real, ".git"))
    except OSError:
        return False
    if not (stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode)):
        return False
    root = os.path.join(_real(home), "scratch")
    return inside(real, root) and real != root and not same(real, root) \
        and not any(related(real, os.path.join(root, n)) for n in SCRATCH_OWN)


def never_listed(path):
    """The Terminal tab never lists `/`, the home folder or a parent of it (identity, like `path_refusal`)."""
    return isinstance(path, str) and bool(path) and (same(path, os.sep) or inside(_real("~"), path))


_HOME = {}      # {"key": expanded home, "at": monotonic time, "ids": set of (dev, ino) of home and its ancestors}
_SEEN = {}      # path -> (identity of its folder, "ok" | "home") from the last `listable`; path -> key in `_KEYS`
_KEYS = {}


def _home_ids():
    """Identities of the real home folder and of every ancestor (one `lstat` each, cached ~10 s per build)."""
    key = os.path.expanduser("~")
    now = time.monotonic()
    if _HOME.get("key") != key or now - _HOME.get("at", -99) > 10:
        p, ids = os.path.realpath(key), set()
        while True:
            i = ident(p, follow=False)
            if i:
                ids.add(i)
            parent = os.path.dirname(p)
            if parent == p:
                break
            p = parent
        _HOME.update(key=key, at=now, ids=ids)
    return _HOME["ids"]


def listable(path):
    """The Terminal tab lists a repo path: an existing directory that `never_listed` does not exclude.
    One `os.stat` of the path (its identity against home's cached ancestor identities: `/`, home, its parents)."""
    if not isinstance(path, str) or not path or "\0" in path:
        return False
    try:
        st = os.stat(path)
    except (OSError, ValueError):
        _SEEN.pop(path, None)
        return False
    if not stat.S_ISDIR(st.st_mode):
        _SEEN.pop(path, None)
        return False
    i = (st.st_dev, st.st_ino)
    ok = i not in _home_ids()
    if len(_SEEN) > 4096:
        _SEEN.clear()
        _KEYS.clear()
    _SEEN[path] = (i, "ok" if ok else "home")
    return ok


def unlisted_why(path, ok):
    """None when `ok` (= listable(path)); else "home" (`/`, the home folder or a parent of it) or "missing"."""
    if ok:
        return None
    seen = _SEEN.get(path)
    if seen is not None:
        return "home" if seen[1] == "home" else "missing"
    return "missing"


def repo_key(path):
    """The Terminal tab's repo key: sha256 of the real path, first 12 hex. After `listable(path)` the real path is
    only recomputed when the folder's identity changed (or after ~10 s: a moved parent)."""
    seen = _SEEN.get(path)
    hit = _KEYS.get(path)
    if seen is not None and hit is not None and hit[0] == seen[0] and time.monotonic() - hit[2] < 10:
        return hit[1]
    k = hashlib.sha256(os.path.realpath(path).encode("utf-8", "surrogateescape")).hexdigest()[:12]
    if seen is not None:
        _KEYS[path] = (seen[0], k, time.monotonic())
    return k


def same_folder(real, want):
    """None when the folder at `real` is still the one checked (`want` = its (dev, ino)): no symlink, no swapped
    component (realpath unchanged), same identity; else the reason (review R3 F1)."""
    if os.path.islink(real) or os.path.realpath(real) != real:
        return f"{real} changed into a symlink (or a parent did) since it was checked"
    if want is None or ident(real, follow=False) != tuple(want):
        return f"{real} is no longer the folder that was checked"
    return None


def folder_ident(real):
    """(dev, ino) of the directory `real` itself, opened without following a final symlink; None when it is not one."""
    try:
        fd = os.open(real, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        return (st.st_dev, st.st_ino)
    finally:
        os.close(fd)


# --- the owner of a renaming / deleting record --------------------------------------------------
def pstart(pid):
    from . import jobs
    if pid == os.getpid():
        if pid not in _OWN_START:
            _OWN_START[pid] = jobs.proc_start(pid)
        return _OWN_START[pid]
    return jobs.proc_start(pid)


def owner_fields():
    """pid, process start time and a per-call token for a new "renaming" / "deleting" record."""
    return {"pid": os.getpid(), "pstart": pstart(os.getpid()), "token": uuid.uuid4().hex}


def owner_alive(rec):
    """The record's process still runs (same pid; same start time when one was recorded and ps can tell)."""
    from . import termrepos as tr
    pid = rec.get("pid") if isinstance(rec, dict) else None
    if not isinstance(pid, int) or isinstance(pid, bool) or not tr._alive(pid):
        return False
    want = rec.get("pstart")
    if not want:
        return True
    got = pstart(pid)
    return not got or got == want
