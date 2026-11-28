# -*- coding: utf-8 -*-
"""Terminal tab repos (Contract C): `create` a placeholder repo `new-repository[-N]`, list the registered ones
(`extra_repos`), `rename` one once Ve and the orchestrator have agreed on the product.

Registry: `~/.ccbridge/term/repos.json` (`{"repos": [{"name", "path"}]}`, 0600, written atomically) under the flock
`repos.lock` next to it; `create` and `rename` hold that flock, so two calls never pick the same folder.

`rename` checks everything first (kebab-case name, destination free, a registered / known repo, no open ccbridge
task, no live job, no other git worktree), then stops the repo's panes (`termsess.stop`, every key form the pane
manager may use: sha256(real path)[:12] or the real path), moves the folder and migrates what is keyed by its path or
name: the registry, `sessions.json` (`termlaunch.session_for`: one conversation id per real path + pane), the pane
directories, Claude Code's conversation folder (`<config dir>/projects/<path, non-alphanumerics as '-'>`), the
per-repo override / notes / reports. Each step has an undo; a failing step undoes the ones before it. Called from a
Terminal pane (`CCBRIDGE_TERM_PANE` set, or the working directory inside the repo) the stop + move + migrate run in
a detached helper after the calling command has returned (stopping the panes kills the caller's own tree). Every
outcome is logged to `~/.ccbridge/term/rename.log`. Errors are `ValueError`. Standard library only."""
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

from . import config

BASE = "new-repository"
NAME_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
NAME_MAX = 64
AUTHOR_NAME, AUTHOR_EMAIL = "Ve (VAHPEM)", "ve0912084386@gmail.com"
PANE_VAR = "CCBRIDGE_TERM_PANE"           # = termlaunch.PANE_VAR (set in every pane)
HELPER_WAIT = 30.0                        # seconds the helper waits for the calling command to end
HELPER_GRACE = 2.0                        # then this long, so the caller's pane can show the command's output
PANES = range(4)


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


def _read_registry():
    try:
        with open(registry_path(), encoding="utf-8") as f:
            doc = json.load(f)
    except (OSError, ValueError):
        return []
    rows = doc.get("repos") if isinstance(doc, dict) else None
    return [r for r in rows or [] if isinstance(r, dict) and isinstance(r.get("path"), str)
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


def extra_repos():
    """Registered repos whose folder still exists: [{"name", "path"}]."""
    return [{"name": r["name"], "path": r["path"]} for r in _read_registry() if os.path.isdir(r["path"])]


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
            rows = [r for r in _read_registry() if os.path.realpath(r["path"]) != path]
            _write_registry(rows + [{"name": name, "path": path}])
        except BaseException:
            shutil.rmtree(path, ignore_errors=True)        # only the folder this call made
            raise
    return {"name": name, "path": path}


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


def known(real):
    """A registered repo, a ccbridge task's repo, or one with an orchestrator pane conversation."""
    paths = [r["path"] for r in _read_registry()] + _task_repos() + [k.rsplit("#", 1)[0] for k in _sessions()]
    return any(isinstance(p, str) and p and os.path.realpath(p) == real for p in paths)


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
    p = os.path.realpath(p) if p else ""
    return bool(p) and (p == root or p.startswith(root.rstrip(os.sep) + os.sep))


def _refusal(real, new_name):
    """The reason `rename` refuses, or None."""
    if not os.path.isdir(real):
        return f"not a directory: {real}"
    if not known(real):
        return f"not a registered or known repo: {real}"
    if _inside(str(config.repo_root()), real) or real == os.path.realpath(os.path.expanduser("~")):
        return f"{real} holds ccbridge's own code or is the home folder"
    dest = os.path.join(os.path.dirname(real), new_name)
    if os.path.basename(real) == new_name:
        return f"the repo is already named {new_name!r}"
    if os.path.lexists(dest):
        return f"destination exists: {dest}"
    from . import jobs, tasks
    open_t = [t for t in tasks.all_tasks() if t.status() not in tasks.FINAL
              and (_inside(t.data.get("repo"), real) or _inside(t.data.get("workdir"), real))]
    if open_t:
        return f"open ccbridge task(s) use it: {', '.join(t.id for t in open_t)} (finish or abandon them first)"
    live = [j for j in jobs.active_jobs() if _inside(j.meta.get("cwd"), real) or _inside(j.meta.get("repo"), real)]
    if live:
        return f"live job(s) use it: {', '.join(j.id for j in live)}"
    if os.path.exists(os.path.join(real, ".git")):
        wts = [ln for ln in _git(real, "worktree", "list", "--porcelain").splitlines() if ln.startswith("worktree ")]
        if len(wts) > 1:
            return (f"it has {len(wts) - 1} other git worktree(s) a move would break: remove them "
                    "(or `git worktree prune`) first")
    return None


# --- rename: migration --------------------------------------------------------------------------
def pane_keys(real):
    """Every key the pane manager may use for a repo: sha256(real path)[:12] (webterm) and the real path."""
    return [hashlib.sha256(real.encode("utf-8", "surrogateescape")).hexdigest()[:12], real]


def pane_dir_path(key, pane):
    """= termsess.pane_dir's path, without creating it (tests/test_termrepos.py checks they agree)."""
    return term_dir() / hashlib.sha256(f"{key}\0{int(pane)}".encode()).hexdigest()[:16]


def claude_projects():
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")) / "projects"


def project_slug(path):
    """Claude Code's folder name for a working directory: every non-alphanumeric character becomes '-'."""
    return re.sub(r"[^a-zA-Z0-9]", "-", path)


def _stop_panes(real):
    from . import termsess
    for key in pane_keys(real):
        for pane in PANES:
            if pane_dir_path(key, pane).is_dir():
                termsess.stop(key, pane)


def _move_tree(src, dst):
    """Move `src` to `dst`; when `dst` exists merge the files into it (never overwriting one). -> undo."""
    src, dst = Path(src), Path(dst)
    if not dst.exists():
        os.rename(src, dst)
        return lambda: os.rename(dst, src)
    moved = []
    for item in sorted(src.iterdir()):
        target = dst / item.name
        if not target.exists():
            os.rename(item, target)
            moved.append((item, target))

    def undo():
        for a, b in reversed(moved):
            os.rename(b, a)
    return undo


def _set_sessions(old, new):
    from . import termlaunch
    d = term_dir()
    with open(d / "sessions.lock", "a") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        data = _sessions()
        before = dict(data)
        for k in list(data):
            path, sep, pane = k.rpartition("#")
            if sep and path == old:
                data[f"{new}#{pane}"] = data.pop(k)
        if data != before:
            termlaunch._write_json(d / "sessions.json", data)
    return before != data


def _migrate_pane_dirs(old, new):
    undos = []
    for ok, nk in zip(pane_keys(old), pane_keys(new)):
        for pane in PANES:
            src, dst = pane_dir_path(ok, pane), pane_dir_path(nk, pane)
            if not src.is_dir() or dst.exists():
                continue
            try:
                os.unlink(src / "s")                       # a stopped host's stale socket
            except OSError:
                pass
            os.rename(src, dst)
            undos.append(lambda s=src, d=dst: os.rename(d, s))
            for fname in ("state.json", "spec.json"):
                p = dst / fname
                try:
                    doc = json.loads(p.read_text())
                    if isinstance(doc, dict) and doc.get("repo") == old:
                        from . import ptyhost
                        ptyhost.write_json(str(p), dict(doc, repo=new))
                except (OSError, ValueError):
                    pass
    return undos


def _do_rename(real, new_name, log=None):
    """Stop the panes, move, migrate (all or nothing). Holds the registry flock. -> result dict."""
    with _locked():
        why = _refusal(real, new_name)
        if why:
            raise ValueError(f"rename refused: {why}")
        old_name, dest = os.path.basename(real), os.path.join(os.path.dirname(real), new_name)
        _stop_panes(real)
        undo = []
        try:
            os.rename(real, dest)
            undo.append(lambda: os.rename(dest, real))
            rows = _read_registry()
            aliases = {real} | {os.path.abspath(r["path"]) for r in rows if os.path.realpath(r["path"]) == real}
            _write_registry([r for r in rows if os.path.realpath(r["path"]) not in (real, dest)]
                            + [{"name": new_name, "path": dest}])
            undo.append(lambda: _write_registry(rows))
            if _set_sessions(real, dest):
                undo.append(lambda: _set_sessions(dest, real))
            undo.extend(_migrate_pane_dirs(real, dest))
            proj = claude_projects()
            for src_path in sorted(aliases):            # the path the panes ran in, as given and real
                src = proj / project_slug(src_path)
                if src.is_dir():
                    undo.append(_move_tree(src, proj / project_slug(dest)))
            home = config.home()
            pairs = [(home / "term" / "overrides" / f"{old_name}.md", home / "term" / "overrides" / f"{new_name}.md"),
                     (home / "reports" / old_name, home / "reports" / new_name)]
            pairs += [(home / "scratch" / "orchestrator" / f"{old_name}-pane{p}.md",
                       home / "scratch" / "orchestrator" / f"{new_name}-pane{p}.md") for p in range(1, 4)]
            for a, b in pairs:
                if a.exists() and not b.exists():
                    os.rename(a, b)
                    undo.append(lambda a=a, b=b: os.rename(b, a))
        except BaseException as e:
            for u in reversed(undo):
                try:
                    u()
                except Exception as ue:  # noqa: BLE001 - keep undoing; the log names what stayed
                    _log(f"undo failed after rename {real} -> {dest}: {type(ue).__name__}: {ue}")
            raise ValueError(f"rename failed, rolled back: {type(e).__name__}: {e}") from e
    return {"name": new_name, "path": dest, "old_path": real}


def _log(line):
    try:
        with open(term_dir() / "rename.log", "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {line}\n")
        os.chmod(term_dir() / "rename.log", 0o600)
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
    from . import proctree, ptyhost, termlaunch
    env = dict(os.environ)
    for var in (proctree.TAG_VAR, ptyhost.HOST_TAG_VAR, termlaunch.TOKEN_VAR, PANE_VAR):
        env.pop(var, None)                 # the pane's kill tag would kill the helper with the pane
    root = str(Path(__file__).resolve().parent.parent)
    env["PYTHONPATH"] = root + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    return env


def rename(path, new_name, *, detach=None):
    """Rename a registered / known repo to `new_name` (same parent). -> {"name", "path", "old_path"} (+ "detached":
    True when a helper does the work after this command has returned; its outcome goes to rename.log)."""
    check_name(new_name)
    real = resolve(path)
    with _locked():
        why = _refusal(real, new_name)
    if why:
        raise ValueError(f"rename refused: {why}")
    dest = os.path.join(os.path.dirname(real), new_name)
    if detach is None:
        detach = from_pane(real)
    if not detach:
        try:
            out = _do_rename(real, new_name)
        except ValueError as e:
            _log(f"FAILED {real} -> {dest}: {e}")
            raise
        _log(f"ok {real} -> {dest}")
        return out
    root = str(Path(__file__).resolve().parent.parent)
    os.makedirs(os.path.dirname(registry_path()), exist_ok=True)
    with open(term_dir() / "rename.log", "ab") as log:
        subprocess.Popen([sys.executable, "-m", "ccbridge.termrepos", "--helper", str(os.getpid()), real, new_name],
                         cwd=root, env=helper_env(), stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                         start_new_session=True, close_fds=True)
    _log(f"scheduled {real} -> {dest} (detached helper; panes stop and restart in the new path)")
    return {"name": new_name, "path": dest, "old_path": real, "detached": True}


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def helper_main(caller, real, new_name, wait=HELPER_WAIT, grace=HELPER_GRACE):
    deadline = time.time() + wait
    while caller > 1 and time.time() < deadline and _alive(caller):
        time.sleep(0.05)
    time.sleep(grace)
    dest = os.path.join(os.path.dirname(real), new_name)
    try:
        _do_rename(real, new_name)
    except Exception as e:  # noqa: BLE001 - the log is the only reader
        _log(f"FAILED {real} -> {dest}: {e}")
        return 1
    _log(f"ok {real} -> {dest}")
    return 0


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[1] == "--helper":
        sys.exit(helper_main(int(sys.argv[2]), sys.argv[3], sys.argv[4],
                             wait=float(os.environ.get("CCBRIDGE_RENAME_WAIT", HELPER_WAIT)),
                             grace=float(os.environ.get("CCBRIDGE_RENAME_GRACE", HELPER_GRACE))))
    sys.exit("usage: python -m ccbridge.termrepos --helper CALLER_PID PATH NEW_NAME")
