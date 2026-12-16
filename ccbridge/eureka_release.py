# -*- coding: utf-8 -*-
"""When a Eureka pane is done: one REQ, one conversation (docs/design/EUREKA.md "Pane plan").

`released(rp, pid)` says why a pane has no further work in its conversation, or None. It is derived, never stored: an
owner has one pane and works one REQ at a time (`eureka_role.turn`), so a REQ of this owner that ended AFTER the pane's
conversation opened is the one this pane worked, when it had been taken (its end did not come from `submitted`) or
Eureka ended it itself (`req reject`, or `req result` without a take). A REQ the Factory cancels untaken releases nothing.
While the owner has a REQ in `WORKED` its pane is never released, whatever else ended: it may reject a queued REQ
meanwhile, and a pane opened by an older ccbridge has worked REQ after REQ.

- `opened(d)`: when the conversation in pane dir `d` began: opened.json {"at", "req": the REQ it is for}, written only by
  `eureka_pane.server_open` right before a fresh start (`mark_open`), removed with the dir (`forget`). A restart that
  carries the work on (`--resume`, a handoff) leaves it alone, so it keeps its meaning; a fresh start replaces it. Without
  the file (a pane opened by an older ccbridge): role.json's mtime, the last start of the host. History times are whole
  seconds: an end in the very second of the opening does not count (the pane then closes by `IDLE_CLOSE` as before).
- `ready(d, rel, launched, now)`: the round may close it: nothing runs there (`termrestart.idle`: turn, subagents, typed
  or unsent input, background commands but its watch; "could not look" is busy), its host is gone, or `IDLE_CLOSE` has
  passed since the release (the later of it and the host's start).
- `refuse(...)`: a released pane starts no other REQ (`eureka_role._own_req`).
- `note_close` / `closed_at`: <home>/eureka/sched_closed.json {"<repo>#<owner>": when}, written by the scheduler's round
  (under its lock) right before it tries to close a released pane, and again once closed: `req:nopane` counts its
  5 minutes from there. Once the pane's host is gone, closes that keep failing do not renew it, so the alarm comes.
- `handing_over`: `req:untaken` is quiet, at most until `IDLE_CLOSE` + its grace after the release (the latest close).

A REQ put to sleep (`eureka_sleep`) after the conversation opened releases it too ("asleep"); one that another pane put to
sleep is not this pane's, nor is its end. A pane that works nothing while a woken REQ is next in line is released for that
REQ's fresh pane ("awake again"). Callers use only "req", "why" and "at".

`farewell()`: what `req result|fail|reject|sleep` tell the Eureka whose pane they just released: end your own background
commands, and which still run (`leftover`: the shells `termrestart._background` counts, without the caller's own).
Standard library only."""
import os
import re
import time

from . import config, eureka_ids, jobs, termsess

FILE = "opened.json"
KEEP = 86400.0                       # s a close stays in sched_closed.json
WORKED = ("working", "input_required")
CLOSING = "End your own background commands, then your turn: this pane closes, the next REQ gets a fresh Eureka."
_WRAP = re.compile(r" ?(?:\\?< /dev/null )?&& pwd -P >\| \S+\s*$")     # what Claude Code writes after the command


def _dir(rp, pid):
    from . import webterm
    return termsess.pane_path(webterm.repo_key(os.path.realpath(rp)), pid)


def _num(x):
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None


def mark_open(d, now=None, req=None):
    """A new conversation starts in pane dir `d`, for REQ `req` (caller: `eureka_pane.server_open`, under the pane's
    lock)."""
    jobs.write_json(d / FILE, dict({"at": time.time() if now is None else now}, **({"req": req} if req else {})))


def recorded_open(d):
    """opened.json's time, or None."""
    doc = jobs.read_json(d / FILE, {})
    return _num(doc.get("at")) if isinstance(doc, dict) else None


def opened(d):
    at = recorded_open(d)
    if at is not None:
        return at
    try:
        return os.stat(d / "role.json").st_mtime
    except OSError:
        return None


def _end(r):
    """(epoch seconds, worked?) of REQ `r`'s end, or None: not ended, or its history does not tell."""
    from . import eureka_pane, eureka_store
    hist = r.get("history")
    if r.get("state") not in eureka_store.TERMINAL or not isinstance(hist, list):
        return None
    last = next((h for h in reversed(hist) if isinstance(h, dict) and h.get("to") == r["state"]), None)
    if last is None:                                       # a background run's lines may follow the end
        return None
    at = eureka_pane._ts(last.get("at"))
    return None if at is None else (at, last.get("from") != "submitted" or last.get("actor") == "eureka")


def released(rp, pid, docs=None):
    """{"req", "why", "at"} of the newest REQ whose end or sleep released the Eureka `pid` of the repo at `rp`, else None
    (also while its owner has a REQ in `WORKED` that does not sleep)."""
    from . import eureka_pane, eureka_sleep
    try:
        since = opened(_dir(rp, pid))
    except (ValueError, OSError):
        return None
    if since is None:
        return None
    out, docs = None, eureka_pane.reqs() if docs is None else docs
    for r in docs:
        if not eureka_pane._same(r.get("repo"), rp) or not eureka_pane.mine(r, pid):
            continue
        slept = eureka_sleep.raw(r)
        if r.get("state") in WORKED and slept is None:
            return None
        if slept is not None and slept["ts"] <= since:     # another pane put it to sleep: not this one's work, nor its end
            continue
        end = (slept["ts"], True) if r.get("state") in WORKED else _end(r)
        if end and end[1] and end[0] > since and (out is None or end[0] > out["at"]):
            out = {"req": r["id"], "why": "asleep" if r["state"] in WORKED else r["state"], "at": end[0]}
    if out is None:                                        # it works nothing, and a woken REQ is next: a fresh pane's
        r = eureka_sleep.next_req(rp, pid, docs)
        if r and eureka_sleep.waits(r):
            out = {"req": r["id"], "why": "awake again", "at": eureka_sleep.woke(r)[0]}
    return out


def ready(rp, pid, rel, launched=None, now=None):
    """The released pane may be closed now (module doc)."""
    from . import eureka_pane, termrestart
    now = time.time() if now is None else now
    if now - max(rel["at"], launched or 0) >= eureka_pane.IDLE_CLOSE:
        return True
    d = _dir(rp, pid)
    return termsess.host_alive(termsess.read_state(d), d) is False or termrestart.idle(d, now)[0]


def keep(rp, pid, launched=None, now=None):
    """Asked right before a round's close, at last under the pane's lock: the pane still works, or may. A pane that is
    not released is kept while its owner has an open REQ that is not asleep."""
    from . import eureka_pane
    rel = released(rp, pid)
    return not ready(rp, pid, rel, launched, now) if rel else bool(eureka_pane.open_reqs(rp, pid, True))


def refuse(rid, rp, owner):
    """OrchestratorError when the Eureka of `owner` is released: `rid`, not started yet, is for a fresh one."""
    from .orch_base import OrchestratorError
    rel = released(rp, eureka_ids.of_owner(owner))
    if rel:
        raise OrchestratorError(f"refused: {rel['req']} is {rel['why']}, so this pane closes once you end your turn, and "
                                f"a fresh Eureka takes {rid}")


# --- the last words to the pane -----------------------------------------------------------------------------------
def _shown(command, n=120):
    """The command a Claude Code Bash shell (its `ps` line) runs, on one line, of `_safe` characters, shortened."""
    from . import eureka_sleep, termscan
    body = termscan._body(command)
    if body is None:                                       # not the usual wrapper: without what is known of it
        body = _WRAP.sub("", command.partition("&& eval ")[2] or command)
    body = re.sub(r"\\01[125]|\s", " ", body)              # macOS `ps` writes a newline as \012
    text = " ".join(eureka_sleep._safe(body, len(body)).split())
    return (text if len(text) <= n else text[:n - 3] + "...") or "(no readable command)"


def leftover(d):
    """[(pid, command)] of the background commands in pane dir `d` but its watch and the shells this process runs under;
    [] also when the process list could not be read, or does not show this process (its own shell is then unknown)."""
    from . import termrestart, termscan
    with termscan.one_table():                             # the scan and the lines below: one process list
        got, table = termrestart._scan(d), termscan._processes()
    if not got or not table:
        return []
    kids, cmd = table
    parent = {k: p for p, ks in kids.items() for k in ks}
    own, pid = set(), os.getpid()
    if pid not in parent:
        return []
    while pid is not None and pid not in own:
        own.add(pid)
        pid = parent.get(pid)
    return [(p, _shown(cmd.get(p, ""))) for p in sorted(set(got["shells"]) - set(got["watch"]) - own)]


def farewell(closing=CLOSING):
    """The lines for the Eureka whose pane is released now and runs this very command: `closing`, then one per
    `leftover`. [] for any other caller. Never raises: the REQ's change is written already."""
    from . import eureka_role
    try:
        role = eureka_role._role()
        if role[0] != "eureka":
            return []
        pid = eureka_ids.of_owner(eureka_role.owner_of_role(role))
        if released(role[1], pid) is None:
            return []
        d = _dir(role[1], pid)
    except Exception:  # noqa: BLE001 - cannot tell whose pane this is
        return []
    try:
        left = leftover(d)
    except Exception:  # noqa: BLE001 - could not look
        left = []
    return [closing] + [f"still running here: pid {p}: {c}" for p, c in left]


# --- the hand-over, for the watch items-------------------------------------------------------------------------
def _closed():
    doc = jobs.read_json(config.home() / "eureka" / "sched_closed.json", {})
    return {k: v for k, v in doc.items() if _num(v) is not None} if isinstance(doc, dict) else {}


def note_close(rp, owner, since=None, now=None):
    """The round closes a released pane of `owner` now. `since` (its release; before the attempt): with no live
    host a note made after it stands (an earlier attempt failed); a live host raises no `req:nopane`, so renewing hides
    nothing and covers the time until the board answers."""
    from . import orch_reqtasks
    now = time.time() if now is None else now
    doc, key = _closed(), f"{os.path.realpath(rp)}#{owner or ''}"
    if since is not None and doc.get(key, since - 1) >= since and not orch_reqtasks.pane_alive(rp, owner):
        return
    doc = {k: v for k, v in doc.items() if now - v < KEEP}
    doc[key] = now
    jobs.write_json(config.home() / "eureka" / "sched_closed.json", doc)


def closed_at(rp, owner):
    """When the round last closed (or tried to close) a released pane of `owner`, or None."""
    return _closed().get(f"{os.path.realpath(rp)}#{owner or ''}")


def handing_over(rp, owner, grace, now=None):
    """The owner's pane is released and should close (`ready`: by `IDLE_CLOSE` at the latest, `grace` s more), or its
    fresh one opened less than `grace` s ago: an untaken REQ is no alarm."""
    from . import eureka_pane
    now = time.time() if now is None else now
    try:
        pid = eureka_ids.of_owner(owner)
        d = _dir(rp, pid)
        at = recorded_open(d)
        if at is not None and now - at < grace:
            return True
        launched = os.stat(d / "role.json").st_mtime
    except (ValueError, OSError):
        return False
    rel = released(rp, pid)
    return rel is not None and now - max(rel["at"], launched) < eureka_pane.IDLE_CLOSE + grace
