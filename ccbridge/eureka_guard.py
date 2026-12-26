# -*- coding: utf-8 -*-
"""Worker wiring never in the Eureka pane's checkout (re-exported by `eureka_pane`, whose docstring tells the design).

The pane's cwd is a checkout that a checkout-mode task wires (the `beacon` MCP server, a worker CLAUDE.md block, local
settings); the pane must never see that. Both orders hold ONE flock (`guard_lock()`, <home>/eureka_guard.lock):
`create_task` around `decide_worktree` + `tasks.new_task(worktree=...)`, `eureka_pane.ensure_open` around
`wait_reason` + the open. The pane and a task may name one checkout with different strings (a subdirectory given to
`req new`, an APFS case variant vs. git's toplevel): checkouts are compared by the identity ((st_dev, st_ino)) of
their git toplevel, as repo delete compares folders. The pane waits while an open checkout-mode task is on its
checkout, or while the checkout is wired with no such task (`orch_finish.is_wired`: a teardown that failed, a bare
`ccbridge beacon --cwd` job, a pre-wired checkout): marker <home>/eureka/pane_wait/<hash>.json {repo, task ("" =
leftover wiring), since}, the Factory's `req:wiring` items, and tick (`reap` -> `retry_waiting`) opens it once
neither holds. A marker whose repo has no open REQ any more is dropped. Wiring is never edited or removed here, no
Claude Code prompt is answered. Lock order: this lock, a task's own flock; never the start lock under it."""
import contextlib
import fcntl
import hashlib
import json
import os
import time

from . import config, eureka_docs, jobs, repoid_now, store_freeze, tasks


@contextlib.contextmanager
def guard_lock():
    p = config.home() / "eureka_guard.lock"
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(str(p), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)     # drops the flock on every path


# --- which checkout: identity of the git toplevel -------------------------------------------------------
def _ident(path):
    try:
        st = os.stat(path)
    except (OSError, TypeError, ValueError):
        return None
    return (st.st_dev, st.st_ino)


def checkout_of(path) -> str:
    """The real path of the git toplevel holding `path` (the path itself outside git or when git fails)."""
    real = os.path.realpath(os.path.expanduser(str(path or "")))
    try:
        from . import worktree
        top = worktree.toplevel(real) if os.path.isdir(real) else ""
    except Exception:  # noqa: BLE001 - not a repo / git missing: the folder itself names the checkout
        top = ""
    return os.path.realpath(top) if top else real


def checkout_id(path):
    """(st_dev, st_ino) of the checkout holding `path`, or None (gone)."""
    return _ident(checkout_of(path)) if isinstance(path, str) and path else None


def _on(cid, path) -> bool:
    return cid is not None and checkout_id(path) == cid


def pane_listed(top) -> bool:
    """An Eureka pane of the checkout at `top` is listed (running or exited, not forgotten), under whatever path it
    was opened with (its role.json repo, compared by checkout identity); creates nothing."""
    if not (config.home() / "term").is_dir():
        return False
    from . import eureka_pane
    try:
        if eureka_pane.is_open(os.path.realpath(top)):
            return True
        cid = checkout_id(top)
        if any(_on(cid, rp) for rp, _ in eureka_pane.open_panes()):
            return True
        # a pane without role.json (made before it existed): the paths ensure_open was given (registered repos,
        # open REQs, waiting markers) that name this checkout
        from . import termrepos
        names = [r.get("path") for r in termrepos._read_registry()] + [repoid_now.of(r) for r in eureka_pane.open_reqs()]
        names = {os.path.realpath(p) for p in names + [x[0] for x in waiting_pids(strict=True)] if isinstance(p, str) and p}
        return any(_on(cid, p) and eureka_pane.is_open(p) for p in names)
    except Exception:  # noqa: BLE001 - an unreadable pane state counts as listed: the safe side is a worktree
        return True


def decide_worktree(top, mode, can_wt, held=()) -> tuple:
    """`create_task`'s worktree decision -> (use_wt, why); OrchestratorError (nothing exists yet) when refused."""
    from .orch_base import OrchestratorError
    use_wt, why = False, ""
    if mode == "yes":
        if not can_wt:
            raise OrchestratorError("--worktree yes needs a git repository with at least one commit")
        use_wt, why = True, "asked for"
    elif mode == "auto" and can_wt:
        others = tasks.open_tasks_on(top)
        if others:
            use_wt, why = True, f"task {others[-1].id} is open on the same repo"
        elif jobs.active_job_in(top):
            use_wt, why = True, f"job {jobs.active_job_in(top).id} runs in the checkout"
        else:
            from . import worktree
            if worktree.checkout_status(top):
                use_wt, why = True, "the checkout has uncommitted or untracked changes"
    if held:        # pol-rev5 F1: sandboxed Bash may write its cwd, so never --mast in such a checkout
        if mode == "no" or not can_wt:
            raise OrchestratorError(f"--mast refused in the checkout {top}: it holds code that runs outside the "
                                    f"sandbox ({', '.join(held[:3])}); a worktree is needed (a git repo with a commit)")
        use_wt, why = True, f"--mast: the checkout holds code that runs outside the sandbox ({held[0]})"
    if not use_wt and pane_listed(top):
        name = os.path.basename(top) or top
        if mode == "no" or not can_wt:
            raise OrchestratorError(f"refused: the Eureka pane of {name} runs in the checkout {top}, which must never "
                                    "hold a worker's wiring; a worktree is needed (`--worktree auto|yes`, a git repo "
                                    "with a commit)")
        use_wt, why = True, f"Eureka pane of {name} runs: worktree"
    if not use_wt and jobs.active_job_in(top):
        raise OrchestratorError(f"job {jobs.active_job_in(top).id} already runs in {top}; use --worktree")
    return use_wt, why


def refuse_wiring(path) -> None:
    """A job without a worktree (bare `ccbridge beacon --cwd`) is about to wire `path`: OrchestratorError while the
    Eureka pane of its checkout is listed (`pane_listed`). The caller holds `guard_lock()` until the wiring is done."""
    from .orch_base import OrchestratorError
    top = checkout_of(path)
    if pane_listed(top):
        name = os.path.basename(top) or top
        raise OrchestratorError(f"refused: the Eureka pane of {name} runs in the checkout {top}, which must never "
                                "hold a worker's wiring; use a task (`ccbridge task new`, which takes a worktree) or "
                                f"close the Eureka pane (`ccbridge eureka close --repo {top}`)")


def wiring_blocker(real):
    """The newest open task that works (or will work) in the checkout holding `real`, or None. `create_task` writes
    `worktree` with the task itself (under `guard_lock()`); a task.json without it (none made since) is not counted."""
    cid = checkout_id(real)
    if cid is None:
        return None
    found = [t for t in tasks.all_tasks() if t.data.get("mode") != "plan" and t.status() not in tasks.FINAL
             and t.data.get("worktree") is False and _ident(t.data.get("repo")) == cid]
    return found[-1] if found else None


def leftover_wiring(real) -> list:
    """The checkout's (and `real`'s, when a subdirectory) beacon wiring files, when wired (`orch_finish.is_wired`)."""
    from .orch_finish import is_wired
    out = []
    for d in dict.fromkeys((checkout_of(real), os.path.realpath(real))):
        if is_wired(d):
            out += [p for p in (os.path.join(d, ".mcp.json"), os.path.join(d, ".claude", "beacon"))
                    if os.path.exists(p)] or [d]
    return out


def wait_reason(real):
    """Why the pane of `real` must not open now: a task id, "" (leftover wiring, no task), or None (it may open)."""
    t = wiring_blocker(real)
    if t is not None:
        return t.id
    return "" if leftover_wiring(real) else None


def has_open_req(real) -> bool:
    from . import eureka_pane
    cid = checkout_id(real)
    return any(_on(cid, repoid_now.of(r)) for r in eureka_pane.open_reqs())


# --- the waiting marker ---------------------------------------------------------------------------------
def _wait_dir():
    return config.home() / "eureka" / "pane_wait"


def _marker(real, pid=7):
    """The waiting marker of the Eureka `pid` of `real` (pane 7: the name it always had)."""
    from . import eureka_ids
    seed = os.path.realpath(real) + ("" if pid == eureka_ids.SHARED else "\0" + eureka_ids.norm(pid))
    return _wait_dir() / (hashlib.sha256(seed.encode("utf-8", "surrogateescape")).hexdigest()[:16] + ".json")


def wait_text(real, tid) -> str:
    name = os.path.basename(real) or real
    if not tid:
        files = ", ".join(leftover_wiring(real)) or checkout_of(real)
        return (f"the checkout {checkout_of(real)} holds beacon wiring no open task explains ({files}); the Eureka "
                f"pane of {name} starts once it is removed (a failed teardown, a bare beacon job or a pre-wired "
                "checkout: clean it up)")
    return (f"the checkout holds task {tid}'s wiring; the Eureka pane of {name} starts after {tid} ends or moves to "
            "a worktree")


def mark_waiting(real, tid, pid=7) -> str:
    """Record that the Eureka `pid` of `real` waits for task `tid` ("" = leftover wiring). -> "waiting: <why>"."""
    if tasks.on():
        return "waiting: " + wait_text(real, tid) + eureka_docs.mark(os.path.realpath(real), tid, pid)
    _wait_dir().mkdir(parents=True, exist_ok=True, mode=0o700)
    jobs.write_json(_marker(real, pid), {"repo": os.path.realpath(real), "task": tid or "", "since": time.time(),
                                         **({"pid": pid} if pid != 7 else {})})
    return "waiting: " + wait_text(real, tid)


def clear_waiting(real, pid=7) -> None:
    if tasks.on():
        return eureka_docs.clear(os.path.realpath(real), pid)
    try:
        with store_freeze.write(_marker(real, pid)):
            os.unlink(_marker(real, pid))
    except OSError:
        pass


def waiting_panes() -> list:
    """[(real repo, task id or "")] of every pane that waits (malformed markers skipped)."""
    return [(real, tid) for real, tid, _pid in waiting_pids()]


def waiting_pids(strict=False) -> list:
    """[(real repo, task id or "", pid)] of every Eureka that waits (malformed markers skipped). Config `store` on: the rows
    (`eureka_docs`); a store that is away: none, so none is opened (`strict`: raises)."""
    if tasks.on():
        return eureka_docs.waiting(strict)
    from . import eureka_ids
    out, base = [], _wait_dir()
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return out
    for name in names:
        if not name.endswith(".json"):
            continue
        try:
            with open(base / name, encoding="utf-8") as f:
                doc = json.load(f)
        except (OSError, ValueError, UnicodeDecodeError):
            continue
        if not (isinstance(doc, dict) and isinstance(doc.get("repo"), str) and isinstance(doc.get("task"), str)):
            continue
        pid = doc.get("pid", 7)          # an owner's marker counts only under its own name (no pid swapped in)
        if pid == 7 or (eureka_ids.is_owned(pid) and _marker(doc["repo"], pid).name == name):
            out.append((doc["repo"], doc["task"], pid))
    return out


def _stale(real) -> str:
    """Why the marker of `real` is dropped ("" = it still stands): the folder is gone, or no open REQ is left."""
    if not os.path.isdir(real):
        return f"{real} is gone"
    return "" if has_open_req(real) else "no open REQ"


def retry_waiting(cfg) -> list:
    """Open every waiting pane whose checkout neither holds an open checkout-mode task nor is wired (tick). -> lines."""
    from . import eureka_pane
    lines = []
    for real, tid, pid in waiting_pids():
        name = (os.path.basename(real) or real) + ("" if pid == 7 else f" ({pid})")
        gone = _stale(real)
        if gone:
            clear_waiting(real, pid)
            lines.append(f"Eureka pane of {name}: no longer waits ({gone})")
            continue
        if wait_reason(real) is not None:
            continue
        was = f"task {tid} ended or moved" if tid else "the leftover wiring is gone"
        try:
            lines.append(f"Eureka pane of {name}: {eureka_pane.ensure_open(cfg, real, pid)} ({was})")
        except eureka_pane.PaneError as e:
            lines.append(f"Eureka pane of {name}: not opened: {e}")
    return lines


def wiring_items() -> list:
    """The Factory's `req:wiring` items, one per waiting pane whose repo has an open REQ (the reason read fresh)."""
    out, seen = [], set()
    for real, tid, pid in waiting_pids():
        if _stale(real):
            clear_waiting(real, pid)
            continue
        if real in seen:                 # several Eurekas of one checkout wait for the same wiring: one item
            continue
        seen.add(real)
        now = wait_reason(real)
        tid = now if now is not None else tid
        line = f"{os.path.basename(real) or real}: req_wiring: {wait_text(real, tid)}"
        out.append({"id": f"pane:{real}", "status": "waiting", "attention": line,
                    "signals": ["req:wiring"], "waits_for_finish": False, "lines": {"req:wiring": line},
                    "kind": "req", "repo": real, "from_task": tid, "blocks": []})
    return out
