# -*- coding: utf-8 -*-
"""What a task changed, for the Plans page (`webplans.Facts.task`): its commit, else its worktree against the commit it left
its base branch at. `git diff` / `ls-files` only: no lock, no hook, no external diff, never a write.
Standard library only."""
import os
import re
import subprocess
import threading
import time

from . import harness

FILES_MAX = 400
NEW_FILE_MAX = 1024 * 1024        # bytes: a larger new file is listed without a line count
GIT_TIMEOUT, CHANGES_FOR, KEEP = 10, 5.0, 256
LATER, FRESH, OLD = 0.1, 1.5, 3.0  # s, `soon`: git begins so long after the click, whose answer is out by then (Python stands still while a process starts); a list older than FRESH is made again behind it, none older than OLD is given
_lock = threading.Lock()
_diffs = {}                       # (task, its commit) -> (when git was asked, the answer)
_asked = set()                    # the same keys: git is under way for them, or about to be
_few = threading.BoundedSemaphore(4)


def _s(v):
    return v if isinstance(v, str) else ""


def _git(cwd, *args):
    """git's output (bytes), None when it fails: no lock taken, no hook, no external diff."""
    try:
        p = subprocess.run(["git", "-c", "core.fsmonitor=false", "-c", "core.quotepath=false", *args], cwd=cwd, stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=GIT_TIMEOUT, check=False,
                           env=dict(os.environ, GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0"))
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return p.stdout if p.returncode == 0 else None


def _numstat(raw):
    out = []
    for part in (raw or b"").split(b"\0"):
        bits = part.decode("utf-8", "replace").split("\t", 2)
        if len(bits) == 3:
            out.append({"path": bits[2], "add": int(bits[0]) if bits[0].isdigit() else None,
                        "del": int(bits[1]) if bits[1].isdigit() else None, "new": False})
    return out


def _untracked(wd):
    out = []
    for name in (_git(wd, "ls-files", "-z", "--others", "--exclude-standard") or b"").split(b"\0"):
        path = name.decode("utf-8", "replace")
        if not path or harness.left_out(path) or len(out) >= FILES_MAX:
            continue
        n = None
        try:
            full = os.path.join(wd, path)
            if os.path.isfile(full) and not os.path.islink(full) and os.path.getsize(full) <= NEW_FILE_MAX:
                with open(full, "rb") as fh:
                    data = fh.read(NEW_FILE_MAX)
                n = None if b"\0" in data else len(data.splitlines())
        except OSError:
            pass
        out.append({"path": path, "add": n, "del": 0 if n is not None else None, "new": True})
    return out


def _own_rules(wd, base, row):
    """CLAUDE.md of a wired worktree without beacon's own block: None when that block is its only change."""
    try:
        with open(os.path.join(wd, row["path"]), "rb") as fh:
            now = fh.read(NEW_FILE_MAX)
    except OSError:
        return row
    rest, found = harness.BLOCK.subn(b"", now)
    if not found:
        return row
    if harness._same(rest, _git(wd, "show", f"{base}:{row['path']}") or b""):
        return None
    return dict(row, add=max(0, (row["add"] or 0) - (len(now.splitlines()) - len(rest.splitlines()))))


def _hold(key, at, out):
    with _lock:
        _diffs.pop(key, None)
        _diffs[key] = (at, out)
        while len(_diffs) > KEEP:
            _diffs.pop(next(iter(_diffs)))


def _without(d):
    """The answer for a task about which there is nothing to ask git, else None."""
    commit, base = _s(d.get("commit")), _s(d.get("base_commit"))
    if not all(re.fullmatch(r"[0-9a-f]{7,64}|", c) for c in (commit, base)):
        return {"note": "no usable commit id recorded"}
    if commit:
        return None
    if not d.get("worktree") or not base:
        return {"note": "it works in the checkout itself: its changes are not told apart from others" if not d.get("merged") else "no commit"}
    if not os.path.isdir(_s(d.get("workdir"))):
        return {"note": "nothing was committed" if d.get("status") in ("done", "abandoned") else "its worktree is gone"}
    return None


def since(pending):
    """What git said after an answer of `soon` that was `pending`, however long ago, else that answer: for a page kept while the store is away.
    Never a list from before that answer: `soon` let go of it."""
    with _lock:
        hit = _diffs.get((pending.get("task"), pending.get("commit") or ""))
    return hit[1] if hit else pending


def soon(tid, d):
    """`changes` for a click, which waits for no slow git: what is kept, else `pending` (the page asks again) while git goes on behind it."""
    commit, t, plain = _s(d.get("commit")), time.monotonic(), _without(d)
    if plain is not None:
        return plain
    key = tid, commit

    def have(most):
        hit = _diffs.get(key)
        return hit[1] if hit and (commit and "note" not in hit[1] or t - hit[0] <= most) else None
    got = have(FRESH)
    if got is not None:
        return got
    with _lock:
        mine = key not in _asked
        _asked.add(key)

    def ask():
        try:
            time.sleep(LATER)
            with _few:
                at, out = time.monotonic(), changes(tid, d, 0.0)
                _hold(key, max(at, time.monotonic() - FRESH), out)     # a git slower than OLD: its answer is still given once, else nobody ever sees it
        finally:
            with _lock:
                _asked.discard(key)
    if mine:
        try:
            threading.Thread(target=ask, name="board-git", daemon=True).start()
        except RuntimeError:                                  # no thread to be had
            ask()
    with _lock:
        got = have(OLD)
        if got is None:
            _diffs.pop(key, None)                             # too old for this answer, so for `since` too
    return got if got is not None else {"pending": True, "task": tid, "commit": commit or None, "branch": _s(d.get("branch")), "base": _s(d.get("base_branch"))}


def changes(tid, d, most=CHANGES_FOR):
    """What a task changed: its commit, else its worktree against the commit it left its base branch at. An uncommitted answer is kept `most` s."""
    commit, repo, wd, base = _s(d.get("commit")), _s(d.get("repo")), _s(d.get("workdir")), _s(d.get("base_commit"))
    plain = _without(d)
    if plain is not None:
        return plain
    key, t = (tid, commit), time.monotonic()
    hit = _diffs.get(key)
    if hit and "note" not in hit[1] and (commit or t - hit[0] < most):
        return hit[1]
    out = {"commit": commit or None, "branch": _s(d.get("branch")), "base": _s(d.get("base_branch"))}
    if commit:
        raw = _git(repo, "diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--numstat", "-z", commit + "^", commit)
        if raw is None:
            return {"note": "the commit is not in this repository any more"}
        files = _numstat(raw)
    else:
        main = out["base"]
        fork = _git(wd, "merge-base", "HEAD", "refs/heads/" + main) if main else None
        base = fork.decode().strip() if fork else base
        raw = _git(wd, "diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--numstat", "-z", base, "--")
        if raw is None:
            return {"note": "git could not compare its worktree"}
        files = [f for f in _numstat(raw) if not harness.left_out(f["path"])]
        files = [f for f in (_own_rules(wd, base, f) if f["path"] == harness.RULES_FILE else f for f in files) if f] + _untracked(wd)
        files.sort(key=lambda f: f["path"])
    out.update(add=sum(f["add"] or 0 for f in files), files=files[:FILES_MAX], count=len(files))
    out["del"] = sum(f["del"] or 0 for f in files)
    _hold(key, t, out)
    return out
