# -*- coding: utf-8 -*-
"""Which panes of a repo are there, and closing one (`termsess.listed` / `termsess.forget`).

A Claude pane (1-6) exists while its dir has a state.json or a started.json (started once, not forgotten): running,
stopped, mid start, or its last start failed. The rule: any of them, pane 1 included, can be closed while ANOTHER one
of the repo exists; the last Claude pane cannot (`LastPane`, nothing changed). So pane 1 is listed only while it exists,
or when no Claude pane does (a repo just opened: the page starts it). The shell (0), Eureka (7, `e:<owner>`) and
Overview panes neither count nor are held back.

At most `LIMIT` Claude panes per repo, numbered 1..LIMIT (`full`, asked by `termsess.start`: every caller): a pane that
exists may always start again, so one over the limit (from the time when there were six) stays until it is closed.

Locks: the check and the removal of a Claude pane, and every start of one (whether it exists is known only once no close
runs), hold the repo's close lock (<home>/term/close-<key hash>.lock, a flock: two threads or two processes), so these
run one after another in a repo. It is taken BEFORE any pane lock (`termsess._lock`, then the pane dir's flock). Nothing
that holds a pane lock closes a Claude pane, so the order never turns round. Standard library only."""
import contextlib
import fcntl
import hashlib
import os
import shutil

from . import eureka_ids, termrecord, watch_round

CLAUDE = range(1, 7)               # the numbers a Claude pane may have on disk (6: only from before the limit was 5)
LIMIT = 5                          # Claude panes a repo may have; plus one terminal (pane 0)
FIRST = 1                          # listed (and started by the page) when the repo has no Claude pane


class LastPane(ValueError):
    """The repo's last Claude pane is not closed."""


def closed(d):
    """A pane dir without state.json and started.json: closed (or never started). A start removes state.json until the
    new host writes its own; started.json stays all that time, and when the start fails: neither is a Close."""
    return not any((d / n).exists() for n in ("state.json", "started.json"))


def exists(key, pane):
    """The Claude pane was started and not closed. No lock: a read of the list never waits for a slow start."""
    from . import termsess
    return not closed(termsess.pane_path(key, pane))


def listed(key):
    """The Claude panes that exist (pane 1 when none does), the others with a state.json; the page shows pane 0 only
    running."""
    from . import termsess
    there = [p for p in CLAUDE if exists(key, p)] or [FIRST]
    return [p for p in termsess.PANES
            if (p in there if p in CLAUDE else (termsess.pane_path(key, p) / "state.json").exists())]


def full(key, pane):
    """Why the Claude pane `pane`, which does not exist yet, cannot be added to the repo, or ""."""
    if pane > LIMIT:
        return f"pane {pane}: a repository has at most {LIMIT} Claude Code panes (1..{LIMIT}) and 1 terminal"
    n = sum(exists(key, p) for p in CLAUDE if p != pane)
    return f"this repository has {n} Claude Code panes (at most {LIMIT}): close one first" if n >= LIMIT else ""


@contextlib.contextmanager
def _close_lock(key):
    from . import termsess
    digest = hashlib.sha256(str(key).encode("utf-8", "surrogateescape")).hexdigest()[:16]
    p = termsess.term_dir() / f"close-{digest}.lock"
    fd = os.open(str(p), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def forget(key, pane, keep=None):
    """Close a pane: stop its whole tree, then remove its directory (state, replay, prefs; its conversation id in
    sessions.json stays, so "+" resumes it). -> "forgotten". `LastPane` for the repo's last Claude pane.
    `keep()` (optional) is asked under the pane's lock right before the stop: true -> nothing changes, "kept"."""
    if not eureka_ids.closable(pane):
        raise ValueError(f"only panes 0..{eureka_ids.SHARED}, e:<owner> and ov can be closed, got {pane!r}")
    if eureka_ids.kind(pane) != "claude":
        return _forget(key, pane, keep)
    with _close_lock(key):
        if not any(exists(key, p) for p in CLAUDE if p != pane):
            raise LastPane(f"pane {pane} cannot be closed: it is the last Claude pane of this repository "
                           "(add another one with + first)")
        return _forget(key, pane, keep)


def _forget(key, pane, keep):
    from . import termsess
    with termsess._lock(key, pane):
        if keep is not None and keep():
            return "kept"
        termsess.stop(key, pane)
        d = termsess.pane_path(key, pane)
        if d.is_dir():
            with termsess._Flock(d), watch_round.fresh():
                s = termsess.connect(d)
                if s is not None:                     # started again meanwhile (another client): keep it
                    s.close()
                    raise termsess.TermError("the pane was started again; close it again")
                for name in os.listdir(d):
                    if name != "lock":
                        _remove(d / name)
            _remove(d)
    return termrecord.note("drop", key, None, pane, "forgotten")     # closed on purpose: not restored


def _remove(p):
    try:
        if os.path.isdir(p) and not os.path.islink(p):
            shutil.rmtree(p)
        else:
            os.unlink(p)
    except FileNotFoundError:
        pass
