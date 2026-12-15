# -*- coding: utf-8 -*-
"""THE name of an Eureka pane (Ve, 11 Dec 2026: "các eureka chưa được đặt tên"), the one function every view calls
(Terminal pane API, Eureka tab, Log tab, Stop all / Restart all):

- working a REQ (state working / input_required): "Eureka <owner> · REQ-<n>: <title>";
- none in hand, but it finished one (a REQ it took that reached a final state): "Eureka <owner> · ✓ REQ-<n>: <title>",
  the last one, kept until it takes a new REQ;
- never had one: "Eureka <owner>".

`<owner>`: the owning pane's open plans as plan panes show them ("P17", "P3 + P4", `names.open_plans`), an owning pane
without one its slot ("pane 1"), an app chat its name ("ai-engineering"), the shared Eureka of a repo (owner None)
the repo's name. An Eureka serves the REQs of its owner and repo (`webterm_eurekas.rows`), so those decide.

Cost: the REQs come from `<home>/eureka/reqs/*/req.json`, each re-read only when its (mtime_ns, size, ino) changed: a
poll with nothing changed lists one directory and stats, opens no file; the plans via `names` (cached the same way).
Read-only: no directory created. Standard library only."""
import json
import os
import threading

from . import config, eureka_sleep, names
from .req_titles import req_label  # noqa: F401  (contract: "REQ-<n>: <short title>"; callers use eureka_names.req_label)

WORKING = ("working", "input_required")
FINAL = ("completed", "failed", "canceled", "rejected")       # = eureka_store.TERMINAL
SEP = " · "
_lock = threading.Lock()
_reqs = {}            # dir name -> ((st_mtime_ns, st_size, st_ino), req.json doc or None)

# --- the REQs, each read once per change ------------------------------------------------------------------------
def _sig(p):
    try:
        st = os.stat(p)
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size, st.st_ino)


def _read(p):
    try:
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    return d if isinstance(d, dict) and isinstance(d.get("id"), str) else None


def all_reqs():
    """Every readable REQ doc; a file is opened only when new or changed since the last call."""
    base = config.home() / "eureka" / "reqs"
    try:
        entries = os.listdir(base)
    except OSError:
        entries = []
    with _lock:
        for gone in set(_reqs) - set(entries):
            del _reqs[gone]
        out = []
        for name in entries:
            p = base / name / "req.json"
            sig = _sig(p)
            hit = _reqs.get(name)
            if hit is None or hit[0] != sig:
                hit = (sig, _read(p) if sig else None)
                _reqs[name] = hit
            if hit[1] is not None:
                out.append(hit[1])
        return out


def forget():
    """Drop the kept REQs (tests)."""
    with _lock:
        _reqs.clear()


def _num(r):
    tail = str(r.get("id") or "").rsplit("-", 1)[-1]
    return int(tail) if tail.isdigit() else 0


def _repo_match(repo):
    """A predicate on a REQ's `repo` path: same real path when `repo` is a path, else the same folder name."""
    if os.sep in str(repo):
        real = os.path.realpath(repo)
        return lambda p: isinstance(p, str) and bool(p) and os.path.realpath(p) == real
    return lambda p: isinstance(p, str) and bool(p) and os.path.basename(os.path.realpath(p)) == repo


def _taken(r):
    hist = r.get("history") if isinstance(r.get("history"), list) else []
    return any(isinstance(h, dict) and h.get("to") == "working" for h in hist)


def _ended(r):
    hist = r.get("history") if isinstance(r.get("history"), list) else []
    at = next((h.get("at") for h in reversed(hist) if isinstance(h, dict) and h.get("to") in FINAL), None)
    return str(at or r.get("updated") or "")


def reqs_of(repo, owner, reqs=None):
    """(the REQ it works, the last REQ it finished) of the Eureka of `owner` (None: shared) in `repo` (path or name);
    either None. Working: the oldest by creation (`webterm_eurekas` "current")."""
    same = _repo_match(repo)
    mine = [r for r in (all_reqs() if reqs is None else reqs)
            if (r.get("owner") or None) == owner and same(r.get("repo"))]
    work = sorted((r for r in mine if r.get("state") in WORKING and not eureka_sleep.waits(r)),
                  key=lambda r: (r.get("created_ts") if isinstance(r.get("created_ts"), (int, float)) else 0, _num(r)))
    done = [r for r in mine if r.get("state") in FINAL and _taken(r)]
    return (work[0] if work else None), (max(done, key=lambda r: (_ended(r), _num(r))) if done else None)


# --- the name ---------------------------------------------------------------------------------------------------
def repo_name(repo):
    s = str(repo or "")
    if os.sep not in s:
        return s
    real = os.path.realpath(s)
    return os.path.basename(real) or real


def owner_part(repo, owner):
    """"P17" / "P3 + P4" / "pane 1" (a pane owner), the chat's name (an app), the repo's name (shared).
    Two Eureka panes of one repo never share it: a slot of another repo's pane keeps that repo ("a · pane 1", like
    `names.owner_label`), an app chat named like the repo gets " (app)" (else equal to the shared one's)."""
    here = repo_name(repo)
    if owner is None:
        return here
    if owner.startswith("app:"):
        app = owner[4:]
        return app + " (app)" if app == here else app
    try:
        plans = names.open_plans(owner)
    except Exception:  # noqa: BLE001 - a broken store: the slot, never a failed view
        plans = []
    if plans:
        return " + ".join(plans)
    orepo, _, n = owner.rpartition("/p")
    return f"pane {n}" if orepo == here else f"{orepo} · pane {n}"


def name(repo, owner=None, reqs=None):
    """THE Eureka pane name (module doc). `repo`: its path (or folder name); `owner`: None (shared), `<repo>/p<N>`,
    `app:<name>`; `reqs`: `all_reqs()` when the caller already has it."""
    head = "Eureka " + owner_part(repo, owner)
    try:
        work, done = reqs_of(repo, owner, reqs)
    except Exception:  # noqa: BLE001 - a broken REQ: the owner alone
        return head
    if work is not None:
        return head + SEP + req_label(work)
    if done is not None:
        return head + SEP + "✓ " + req_label(done)
    return head


def pane_name(repo, pid, reqs=None):
    """The name of Eureka pane `pid` (7 or `e:<owner>`) of `repo`; None for any other pane id."""
    from . import eureka_ids
    try:
        owner = eureka_ids.owner_of_pid(pid)
    except ValueError:
        return None
    return name(repo, owner, reqs)


def identity_name(identity):
    """The name of an Eureka orchestrator identity `<repo>/eureka` (the shared Eureka), else None."""
    ident = identity if isinstance(identity, str) else ""
    if not ident.endswith("/eureka") or len(ident) <= 7:
        return None
    return name(ident[:-7], None)
