# -*- coding: utf-8 -*-
"""Terminal tab repos (Contract C): `create` a placeholder repo `new-repository[-N]`, list the registered ones
(`extra_repos`), `rename` one once Ve and the orchestrator have agreed on the product.

Registry: `~/.ccbridge/term/repos.json` (`{"repos": [{"name", "path"}]}`, 0600, written atomically) under the flock
`repos.lock` next to it; `create` and `rename` hold that flock, so two calls never pick the same folder.

Rows carry `created_ts` (the Terminal tab lists them first, newest first) and, after a rename, `rename` (its
status, `rename_status`). `rename` itself lives in `termrename` (checks here: `_refusal`); its states go to
`term/rename_status.json` (renaming | renamed | failed | partial + reason) and every outcome to
`~/.ccbridge/term/rename.log`. Errors are `ValueError`. Standard library only."""
import fcntl
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

from . import config, proctree, repoid, repoid_now

BASE = "new-repository"
NAME_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
NAME_MAX = 64
AUTHOR_NAME, AUTHOR_EMAIL = "Ve (VAHPEM)", "ve0912084386@gmail.com"
PANE_VAR = "CCBRIDGE_TERM_PANE"           # = termlaunch.PANE_VAR (set in every pane)
HELPER_WAIT = 30.0                        # seconds the helper waits for the calling command to end
HELPER_GRACE = 2.0                        # then this long, so the caller's pane can show the command's output
STATUS_KEEP = 86400                       # a "renamed" record lasts this long (`repo list`; the tab follows renamed_from)
from .termsess import PANES  # noqa: E402,F401 - one pane range for every module (review R2 B01)


# --- registry -----------------------------------------------------------------------------------
def term_dir():
    from . import termsess                # its guard: never the real home in tests
    return termsess.term_dir()


def registry_path():
    return term_dir() / "repos.json"


@contextmanager
def _locked():
    fd = os.open(term_dir() / "repos.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


_docs = {}                                # path -> ((mtime_ns, size, inode), parsed): the two files below


def _load(path):
    """The parsed JSON of a registry file, read again only when it changed (the page's repo list and every Terminal
    request read both files, the status once per repo). Not to be changed by the caller. Raises OSError, ValueError."""
    st = os.stat(path)
    hit = _docs.get(str(path))
    if hit is None or hit[0] != (st.st_mtime_ns, st.st_size, st.st_ino):
        with open(path, encoding="utf-8") as f:
            st = os.fstat(f.fileno())                   # of the bytes read: the file may have been replaced since
            hit = ((st.st_mtime_ns, st.st_size, st.st_ino), json.load(f))
        _docs[str(path)] = hit
    return hit[1]


def _read_registry():
    try:
        doc = _load(registry_path())
    except (OSError, ValueError):
        return []
    rows = doc.get("repos") if isinstance(doc, dict) else None
    return [dict(r) for r in rows or [] if isinstance(r, dict) and isinstance(r.get("path"), str)
            and isinstance(r.get("name"), str)]


def _write_registry(rows):
    path = registry_path()
    tmp = f"{path}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"repos": rows}, f, indent=1)
        f.write("\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def registered():
    """The registry's rows as they are ([{"name", "path", "created_ts"?, ...}], folders not checked): the board's runs
    build reads it on every poll (`webruns.registry`), so no delete recovery, no rename status, no stat but the file's."""
    return _read_registry()


def extra_repos():
    """Registered repos whose folder still exists, newest created first: [{"name", "path", "created_ts"?,
    "rename"?}] (`rename`: the repo's rename status, see `rename_status`)."""
    _finish_stale()
    out = []
    for i, r in enumerate(_read_registry()):
        if not os.path.isdir(r["path"]):
            continue
        row = {"name": r["name"], "path": r["path"], "_i": i}
        if isinstance(r.get("created_ts"), (int, float)) and not isinstance(r.get("created_ts"), bool):
            row["created_ts"] = int(r["created_ts"])
        st = rename_status(r["path"])
        if st:
            row["rename"] = st
        out.append(row)
    out.sort(key=lambda x: (-x.get("created_ts", 0), -x["_i"]))       # newest first; later rows are newer
    return [{k: v for k, v in x.items() if k != "_i"} for x in out]


def _finish_stale():
    """Finish (or roll back) a delete whose process died (`termdelete.finish_stale`, review R3 F5); never raises.
    The caller holds no lock."""
    try:
        from . import termdelete
        termdelete.finish_stale()
    except Exception as e:  # noqa: BLE001 - a listing / create is never lost to it
        _log_to("delete.log", f"finish_stale failed: {type(e).__name__}: {e}")


def page_fields(path, rows):
    """What `GET /api/term/repos` adds to the entry of `path` (`rows`: its `extra_repos` rows, none for a repo outside
    the registry), each only when present: `created_ts` from the registry; for any repo, a running / failed rename as
    `rename` cut to the keys web/term.js reads (state, reason, ts); a successful one is no note (its details are in
    rename.log), only `renamed_from` (the old path: the tab follows an open repo to its new entry). A broken status
    record adds neither."""
    out = {"created_ts": r["created_ts"] for r in rows if "created_ts" in r}
    try:
        rn = rename_status(path)
    except Exception:  # noqa: BLE001 - the listing is never lost to one bad record
        rn = None
    if isinstance(rn, dict) and rn.get("state") == "renamed":
        if isinstance(rn.get("old_path"), str) and rn["old_path"]:
            out["renamed_from"] = rn["old_path"][:1000]
    elif isinstance(rn, dict) and rn.get("state") in ("renaming", "failed", "partial"):
        ts = rn.get("ts")
        out["rename"] = dict({k: str(rn.get(k) or "")[:1000] for k in ("state", "reason")},
                             ts=int(ts) if isinstance(ts, (int, float)) and math.isfinite(ts) else 0)
    return out


# --- create -------------------------------------------------------------------------------------
def _git(cwd, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME=AUTHOR_NAME, GIT_AUTHOR_EMAIL=AUTHOR_EMAIL,
               GIT_COMMITTER_NAME=AUTHOR_NAME, GIT_COMMITTER_EMAIL=AUTHOR_EMAIL, GIT_TERMINAL_PROMPT="0")
    for var in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        env.pop(var, None)
    p = subprocess.run(["git", "-c", "init.defaultBranch=main", "-c", "commit.gpgsign=false",
                        "-c", "core.hooksPath=/dev/null", *args], cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                       capture_output=True, text=True, timeout=60)
    if p.returncode:
        raise ValueError(f"git {args[0]} failed in {cwd}: {(p.stderr or p.stdout).strip()[-300:]}")
    return p.stdout


def create(parent="~"):
    """Create the first free `<parent>/new-repository[-N]`, git init it with one empty commit authored as Ve,
    register it. -> {"name", "path"}."""
    base = os.path.realpath(os.path.expanduser(parent or "~"))
    if not os.path.isdir(base):
        raise ValueError(f"parent is not a directory: {parent!r}")
    _finish_stale()
    with _locked():
        n, path = 1, None
        while path is None:
            name = BASE if n == 1 else f"{BASE}-{n}"
            try:
                os.mkdir(os.path.join(base, name), 0o755)   # atomic: the first free name is ours
                path = os.path.join(base, name)
            except FileExistsError:
                n += 1
                if n > 10000:
                    raise ValueError(f"no free {BASE}-N name in {base}")
        try:
            _git(path, "init", "-q")
            _git(path, "commit", "-q", "--allow-empty", "-m", "Initial commit")
            repoid.meet(path)
            rows = [r for r in _read_registry() if os.path.realpath(r["path"]) != path]
            _write_registry(rows + [{"name": name, "path": path, "created_ts": int(time.time())}])
        except BaseException:
            shutil.rmtree(path, ignore_errors=True)        # only the folder this call made
            raise
    return {"name": name, "path": path}


def register(real):
    """Add the repo at real path `real` to the registry (the row `create` writes) unless a row names it already
    (`eureka_pane.ensure_open`: the Eureka pane's repo must be a Terminal repo). -> True when a row was added."""
    real = os.path.realpath(real)
    if not os.path.isdir(real):
        raise ValueError(f"not a directory: {real}")
    with _locked():
        rows = _read_registry()
        if any(os.path.realpath(r["path"]) == real for r in rows):
            return False
        repoid.meet(real)
        _write_registry(rows + [{"name": os.path.basename(real) or real, "path": real,
                                 "created_ts": int(time.time())}])
    return True


# --- rename: checks -----------------------------------------------------------------------------
def check_name(new_name):
    if not isinstance(new_name, str) or len(new_name) > NAME_MAX or not NAME_RE.fullmatch(new_name):
        raise ValueError(f"invalid repo name {new_name!r}: kebab-case (a-z, 0-9, single '-' between words), "
                         f"at most {NAME_MAX} characters")
    return new_name


def _sessions():
    try:
        with open(term_dir() / "sessions.json", encoding="utf-8") as f:
            doc = json.load(f)
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def _task_repos():
    from . import tasks
    try:
        return [t.data.get("repo") for t in tasks.all_tasks()]
    except Exception:  # noqa: BLE001 - an unreadable task dir never makes a repo "known"
        return []


def known_paths():
    """Real paths of every registered repo, ccbridge task repo and orchestrator pane conversation's repo."""
    paths = [r["path"] for r in _read_registry()] + _task_repos() + [k.rsplit("#", 1)[0] for k in _sessions()]
    return {os.path.realpath(p) for p in paths if isinstance(p, str) and p}


def known(real):
    """A registered repo, a ccbridge task's repo, or one with an orchestrator pane conversation."""
    return real in known_paths()


def resolve(ref):
    """A path, or the name of a registered repo -> its real path."""
    if not isinstance(ref, str) or not ref.strip():
        raise ValueError("no repo given")
    if os.sep not in ref and not ref.startswith(("~", ".")):
        hits = [r["path"] for r in extra_repos() if r["name"] == ref]
        if len(hits) > 1:
            raise ValueError(f"{len(hits)} registered repos are named {ref!r}: give the path")
        if hits:
            return os.path.realpath(hits[0])
    return os.path.realpath(os.path.expanduser(ref))


def _inside(p, root):
    """`p` is `root` or lies inside it, by identity too (APFS ignores case: review R3 F2)."""
    from . import termguard
    return termguard.inside(p, root)


def _refusal(real, new_name):
    """The reason `rename` refuses, or None."""
    if not os.path.isdir(real):
        return f"not a directory: {real}"
    dest = os.path.join(os.path.dirname(real), new_name)
    if os.path.basename(real) == new_name:
        return f"the repo is already named {new_name!r}"
    if os.path.lexists(dest):
        return f"destination exists: {dest}"
    from . import store_people, termguard
    st = _read_status().get(real) or {}
    if st.get("state") == "deleting" and st.get("hides") and not termguard.owner_alive(st):   # the only place that knows them
        return "a delete of it failed and its tasks are still hidden: try again when the store answers"
    return in_use(real) or worktree_refusal(real, "a move") or store_people.rename_refusal(real, dest)


def worktree_refusal(real, what):
    """Rename and delete (review R3 F4): other git worktrees of the repo at `real` -> the reason; else None."""
    if os.path.exists(os.path.join(real, ".git")):
        wts = [ln for ln in _git(real, "worktree", "list", "--porcelain").splitlines() if ln.startswith("worktree ")]
        if len(wts) > 1:
            return (f"it has {len(wts) - 1} other git worktree(s) {what} would break: remove them "
                    "(or `git worktree prune`) first")
    return None


def in_use(real):
    """Shared by rename and delete (`termdelete`): not known, ccbridge's own code / the home folder, an open task or
    a live job using it, inside it or around it (review R3 F3) -> the reason; else None."""
    if not known(real):
        return f"not a registered or known repo: {real}"
    from . import termguard
    from .ext import plugin_dirs
    own = [str(config.repo_root())] + [d for _, d in plugin_dirs()]      # the plugins the bridge loads too
    if any(_inside(p, real) for p in own) or termguard.same(real, os.path.expanduser("~")):
        return f"{real} holds ccbridge's own code or is the home folder"
    from . import jobs, tasks
    def near(p):                                            # inside the repo, or the repo inside it
        return isinstance(p, str) and bool(p) and (_inside(p, real) or _inside(real, p))
    open_t = [t for t in tasks.all_tasks() if t.status() not in tasks.FINAL
              and (near(t.data.get("repo")) or near(t.data.get("workdir")))]
    if open_t:
        return f"open ccbridge task(s) use it: {', '.join(t.id for t in open_t)} (finish or abandon them first)"
    live = [j for j in jobs.active_jobs() if near(j.meta.get("cwd")) or near(j.meta.get("repo"))]
    if live:
        return f"live job(s) use it: {', '.join(j.id for j in live)}"
    from . import eureka_pane
    reqs = [r["id"] for r in eureka_pane.open_reqs() if near(repoid_now.of(r))]
    if reqs:
        return f"open Eureka REQ(s) use it: {', '.join(reqs)} (wait for them to end or cancel them first)"
    return None


# --- rename: migration --------------------------------------------------------------------------
def pane_keys(real):
    """Every key the pane manager may use for a folder: its repo's id (webterm; `repoid.pane_id`) and the real path."""
    return [repoid.pane_id(real), real]


def pane_dir_path(key, pane):
    """= termsess.pane_dir's path, without creating it (tests/test_termrepos.py checks they agree)."""
    return term_dir() / hashlib.sha256(f"{key}\0{int(pane)}".encode("utf-8", "surrogateescape")).hexdigest()[:16]


def claude_projects():
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")) / "projects"


def _log(line):
    _log_to("rename.log", line)


def _log_to(fname, line):
    try:
        with open(term_dir() / fname, "a", encoding="utf-8", errors="backslashreplace") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {line}\n")
        os.chmod(term_dir() / fname, 0o600)
    except OSError:
        pass


def from_pane(real, environ=None, cwd=None):
    """True when the caller runs in a Terminal pane (its tree dies when the repo's panes stop)."""
    env = os.environ if environ is None else environ
    try:
        here = os.getcwd() if cwd is None else cwd
    except OSError:
        here = ""
    return bool(env.get(PANE_VAR)) or _inside(here, real)


def helper_env():
    from . import ptyhost, termlaunch
    env = dict(os.environ)
    for var in (proctree.TAG_VAR, ptyhost.HOST_TAG_VAR, termlaunch.TOKEN_VAR, PANE_VAR):
        env.pop(var, None)                 # the pane's kill tag would kill the helper with the pane
    root = str(Path(__file__).resolve().parent.parent)
    env["PYTHONPATH"] = root + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    return env




# --- rename status (N2): what the Terminal tab and `repo list` show on a repo --------------------
def status_path():
    return term_dir() / "rename_status.json"


def _read_status():
    try:
        doc = _load(status_path())
    except (OSError, ValueError):
        return {}
    return {k: dict(v) for k, v in doc.items() if isinstance(v, dict)} if isinstance(doc, dict) else {}


def put_status(where, **rec):
    """Record a rename's state on the repo at `path` (the old path while renaming / after a failure, the new path
    once renamed): renaming | renamed | failed | partial, with a reason. Drops the old path's record on success.
    The caller holds `_locked()` (`set_status` takes it)."""
    doc = _read_status()
    if rec.get("state") == "renamed" and rec.get("old_path"):
        doc.pop(rec["old_path"], None)
    doc[where] = dict(rec, ts=int(time.time()))
    tmp = f"{status_path()}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=1)
    os.replace(tmp, status_path())


def set_status(where, **rec):
    with _locked():
        put_status(where, **rec)


def _alive(pid):
    try:
        proctree.probe(pid)
    except ProcessLookupError:
        return False
    except (PermissionError, OverflowError, TypeError):
        return isinstance(pid, int)
    return True


def rename_status(path):
    """The rename record of the repo at `path`, or None. A "renaming" whose process died (SIGKILL mid-rename) reads
    as "failed": nothing restored it, so the reason says to check both paths."""
    from .termguard import owner_alive                      # pid + start time (review R3 F5)
    rec = _read_status().get(os.path.realpath(path)) if isinstance(path, str) else None
    if rec and rec.get("state") == "deleting" and not owner_alive(rec):
        rec = None                                          # a delete that died: nothing to show, panes startable
    if rec and rec.get("state") == "renaming" and not owner_alive(rec):
        rec = dict(rec, state="failed", reason=f"the rename process (pid {rec.get('pid')}) died mid-rename: "
                   f"check {rec.get('old_path')} and {rec.get('path')} and the rename log")
    if rec and rec.get("state") == "renamed":
        try:
            ts = rec.get("ts", 0)
            expired = not math.isfinite(ts) or time.time() - ts > STATUS_KEEP
        except (TypeError, OverflowError):                  # a hand-edited / corrupted ts reads like a missing one
            expired = True
        if expired:
            return None
    return rec


def renaming(path):
    """True while a live rename or delete (`termdelete`) owns the repo at `path` (termsess.start refuses its panes)."""
    rec = rename_status(path)
    return bool(rec) and rec.get("state") in ("renaming", "deleting")


def rename(path, new_name, *, detach=None):
    from . import termrename
    return termrename.rename(path, new_name, detach=detach)


def helper_main(caller, real, new_name, wait=HELPER_WAIT, grace=HELPER_GRACE):
    from . import termrename
    return termrename.helper_main(caller, real, new_name, wait=wait, grace=grace)
