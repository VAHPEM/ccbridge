# -*- coding: utf-8 -*-
"""THE name of an Eureka pane (Ve, 11 Dec 2026: "các eureka chưa được đặt tên"), the one function every view calls
(Terminal pane API, Eureka tab, log, Stop all / Restart all):

Order: working, asleep, finished. The REQ's plan (`req_plan`, else its goal) stands in front of it and replaces the
owner part (Ve, 17 Dec 2026: "P1: REQ..."):
- working a REQ (state working / input_required, awake): "Eureka P21: REQ-<n>: <title>";
- none in hand, but one sleeps (`eureka_sleep.asleep`): "Eureka P21: REQ-<n>: <title> (asleep)"
  (`req_live`: no suffix while its worker task or `req bg` run is running or queued: it is at work);
- none of those, but one woke (time or event) and still waits for its pane: named like a working one;
- none of those, but it finished one (a REQ it took that reached a final state): "Eureka P18: ✓ REQ-<n>: <title>",
  the last one, kept until it takes a new REQ;
- a REQ with neither plan nor goal: "Eureka <owner> · REQ-<n>: <title>" (also "· ✓ ..", "(asleep)");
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

from . import config, eureka_sleep, names, repoid, repoid_now, req_live, req_plan, tasks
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
    """Every readable REQ doc; a file is opened (store on: a document is sent) only when new or changed since the last call."""
    if tasks.on():
        from . import eureka_store
        return eureka_store.all_reqs()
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
    """A predicate on a REQ: of the same repository when `repo` is a path, else of one with that name."""
    if os.sep in str(repo):
        real = repoid.main(repo)
        return lambda r: repoid_now.of(r) == real

    def match(r):
        now = repoid_now.of(r)
        return bool(now) and repo in (repoid.name(now), os.path.basename(now), os.path.basename(os.path.realpath(r["repo"])))
    return match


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
    work, _sleeping, _woken, done = reqs_state(repo, owner, reqs)
    return work, done


def reqs_state(repo, owner, reqs=None):
    """(working, asleep, woken, last finished) REQs of that Eureka, each a doc or None; asleep: the oldest that sleeps;
    woken: the oldest that woke (by time or event) and still waits for its pane."""
    same = _repo_match(repo)
    mine = [r for r in (all_reqs() if reqs is None else reqs)
            if (r.get("owner") or None) == owner and same(r)]
    order = lambda r: (r.get("created_ts") if isinstance(r.get("created_ts"), (int, float)) else 0, _num(r))  # noqa: E731
    work = sorted((r for r in mine if r.get("state") in WORKING and not eureka_sleep.waits(r)), key=order)
    sleeping = sorted((r for r in mine if r.get("state") in WORKING and eureka_sleep.asleep(r)), key=order)
    woken = sorted((r for r in mine if r.get("state") in WORKING and eureka_sleep.waits(r)
                    and not eureka_sleep.asleep(r)), key=order)
    done = [r for r in mine if r.get("state") in FINAL and _taken(r)]
    return ((work[0] if work else None), (sleeping[0] if sleeping else None), (woken[0] if woken else None),
            (max(done, key=lambda r: (_ended(r), _num(r))) if done else None))


# --- the name ---------------------------------------------------------------------------------------------------
def repo_name(repo):
    s = str(repo or "")
    if os.sep not in s:
        return s
    real = os.path.realpath(s)
    return os.path.basename(real) or real


def owner_part(repo, owner, me=None):
    """"P17" / "P3 + P4" / "pane 1" (a pane owner), the chat's name (an app), the repo's name (shared).
    Two Eureka panes of one repo never share it: a slot of another repo's pane keeps that repo ("a · pane 1", like
    `names.owner_label`), an app chat named like the repo gets " (app)" (else equal to the shared one's)."""
    here = repo_name(repo)
    if owner is None:
        return here
    from . import orch_ident
    if orch_ident.is_app(owner):
        app = orch_ident.bare(owner)[4:]
        return orch_ident.shown(owner, app + " (app)" if app == here else app, me)
    try:
        plans = names.open_plans(owner)
    except Exception:  # noqa: BLE001 - a broken store: the slot, never a failed view
        plans = []
    if plans:
        return " + ".join(plans)
    orepo, _, n = orch_ident.bare(owner).rpartition("/p")
    return orch_ident.shown(owner, f"pane {n}" if orepo == here else f"{orepo} · pane {n}", me)


def name(repo, owner=None, reqs=None, found=None, plans=None, me=None):
    """THE Eureka pane name (module doc). `repo`: its path (or folder name); `owner`: None (shared), `<repo>/p<N>`,
    `app:<name>`; `reqs`: `all_reqs()` when the caller already has it; `found`: the answer's `req_live.scan` (None: scanned here); `plans`: a `req_plan.Plans` of the view; `me`: whom it is shown to."""
    head = "Eureka " + owner_part(repo, owner, me)
    try:
        work, sleeping, woken, done = reqs_state(repo, owner, reqs)
        plans = plans or req_plan.Plans(reqs)
        for r, mark, tail in ((work, "", ""), (sleeping, "", " (asleep)"), (woken, "", ""), (done, "✓ ", "")):
            if r is not None:
                if tail:
                    f = req_live.scan([r]) if found is None else found
                if tail and req_live.mark(r, f) != "asleep":
                    tail = ""                      # its worker runs (or is queued): at work, not asleep
                lab = plans.label(r, mark)
                return ("Eureka " + lab if plans.name(r) else head + SEP + lab) + tail
    except Exception:  # noqa: BLE001 - a broken REQ: the owner alone
        pass
    return head


def pane_name(repo, pid, reqs=None, me=None):
    """The name of Eureka pane `pid` (7 or `e:<owner>`) of `repo`; None for any other pane id."""
    from . import eureka_ids
    try:
        owner = eureka_ids.owner_of_pid(pid)
    except ValueError:
        return None
    return name(repo, owner, reqs, me=me)


def identity_name(identity, me=None):
    """The name of an Eureka orchestrator identity `<repo>/eureka` (the shared Eureka), else None."""
    from . import orch_ident
    ident = orch_ident.bare(identity)
    if not ident.endswith("/eureka") or len(ident) <= 7:
        return None
    return orch_ident.shown(identity, name(ident[:-7], None, me=me), me)
