# -*- coding: utf-8 -*-
"""A repo's Claude pane (1-6) whose last plan has ended goes on with the next one (README "A free pane takes the next plan").

- **`<pane dir>/next_plan.json`** {"ended": plan id, "sid": the conversation that ended it, "at", "told": [candidate ids]}: written by
  `task finish` / `task abandon` of a pane's plan (`note`), gone once the pane has a plan again (`forget`, `_look`). Every change is under
  the flock `next_plan.lock`. No file: the pane never ended a plan here, its turns cost one failed `open`.
- **The Stop hook** (`pushed`, called by `termhook`, which loads this file by its path: nothing of ccbridge is imported at the top): a
  Stop is refused with `REASON` when the pane owns no open plan or task and no question that waits (`askq.holds`), its last
  plan ended in this very conversation and there is a candidate (`orch_nextplan.first`). At most once per ended plan and candidate: `told` is written before the refusal, and without it there
  is none, so it can never loop. Hence it may also speak in a turn that a Stop hook keeps going (a plan often ends in one). A forked child
  looks, `LOOK_S` at most; every failure and doubt lets the turn end.
- **Whose conversation?** A /clear or Ve's new conversation has another session id: Ve's own, never pushed. One that ccbridge began itself with
  a hand-over (started.json `own_turn`, later than the plan's end) goes on for the old one, once per start.
- **The watch** (`event`): one line when a candidate is there for such a pane.
Config `pane_next_plan` false: neither. Standard library only; macOS untested."""
import contextlib
import fcntl
import json
import os
import re
import select
import signal
import sys
import time

FILE, LOCK = "next_plan.json", "next_plan.lock"
LOOK_S = 4.0                    # seconds the look may take in the hook: only a pane without a plan pays it
TOLD_MAX = 200
_ID = re.compile(r"[A-Za-z0-9][\w.-]{0,119}")
REASON = ("Your last plan (%s) has ended and there is more to do in this repository: %s. If Ve has not had the final report yet, give it now. Then "
          "run `ccbridge plan take` and go on with what it gives you, without asking Ve. If it only waits for Ve: `ccbridge plan refuse %s --why "
          "\"...\"`, then take again.")


def _json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


@contextlib.contextmanager
def _locked(d):
    fd = os.open(os.path.join(d, LOCK), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _write(d, doc):
    path = os.path.join(d, FILE)
    tmp = f"{path}.tmp{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(doc, fh)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _drop(d):
    with contextlib.suppress(FileNotFoundError):
        os.unlink(os.path.join(d, FILE))


def _sid(d):
    sid = _json(os.path.join(d, "activity.json")).get("sid")
    return sid if isinstance(sid, str) and sid else None


def _record(d):
    """next_plan.json of the pane in dir `d` when its last plan ended in the conversation it has now, else None. May write: the
    conversation that ccbridge began with a hand-over takes the old one's place."""
    rec, sid = _json(os.path.join(d, FILE)), _sid(d)
    if not isinstance(rec.get("ended"), str) or not _ID.fullmatch(rec["ended"]) or not sid:
        return None
    if rec.get("sid") == sid:
        return rec
    started = os.path.join(d, "started.json")
    try:
        began = os.stat(started).st_mtime
    except OSError:
        return None
    if _json(started).get("own_turn") is not True or began <= max(rec.get("at") or 0, rec.get("start") or 0):
        return None
    with _locked(d):
        now = _json(os.path.join(d, FILE))
        if now.get("ended") != rec["ended"] or now.get("sid") != rec.get("sid"):
            return None
        rec = dict(now, sid=sid, start=began)
        _write(d, rec)
    return rec


# --- in the Stop hook ---------------------------------------------------------------------------------------------------------
def pushed(d, payload):
    """The reason to refuse this Stop of the pane in dir `d` with (module docstring), else "". Never raises."""
    try:
        if payload.get("hook_event_name") != "Stop" or not os.path.exists(os.path.join(d, FILE)):
            return ""
        pane = _json(os.path.join(d, "started.json")).get("pane")
        rec = _record(d) if type(pane) is int and 1 <= pane <= 6 else None
        got = _asked(d) if rec else ""
        if not got:
            return ""
        with _locked(d):
            now = _json(os.path.join(d, FILE))
            told = [x for x in now.get("told") or () if isinstance(x, str)]
            if now.get("ended") != rec["ended"] or got in told:
                return ""
            _write(d, dict(now, told=(told + [got])[-TOLD_MAX:]))
        kind = "goal" if re.fullmatch(r"G-\d+", got) else "plan"
        return REASON % (rec["ended"], f"{kind} {got}", got)
    except Exception:  # noqa: BLE001 - in doubt the turn ends
        return ""


def _asked(d):
    """`_look(d)`, answered by a forked child within `LOOK_S`, else "": the child is killed then."""
    r, w = os.pipe()
    pid = os.fork()
    if not pid:
        try:
            os.close(r)
            null = os.open(os.devnull, os.O_RDWR)
            os.dup2(null, 1), os.dup2(null, 2)            # what a module prints is no answer of the hook
            os.write(w, _look(d).encode())
        except BaseException:  # noqa: BLE001 - in doubt no answer; nothing may print or return twice
            pass
        finally:
            os._exit(0)
    os.close(w)
    try:
        got = os.read(r, 200).decode() if select.select([r], [], [], LOOK_S)[0] else ""
        return got if _ID.fullmatch(got) else ""
    finally:
        os.close(r)
        os.kill(pid, signal.SIGKILL)               # not reaped yet: surely the child
        os.waitpid(pid, 0)


def _package():
    """The package `ccbridge` this file is in, importable also under `python3 -I` (no folder is put on `sys.path`)."""
    if "ccbridge" not in sys.modules:
        import importlib.util
        here = os.path.dirname(os.path.abspath(__file__))
        spec = importlib.util.spec_from_file_location("ccbridge", os.path.join(here, "__init__.py"), submodule_search_locations=[here])
        sys.modules["ccbridge"] = mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)


def _look(d):
    """The id of the first candidate for the pane in dir `d`, "" when it has open work (then its file goes) or there is none."""
    from pathlib import Path
    _package()
    from ccbridge import config, orch_ident
    cfg = config.load()
    hit = orch_ident.pane_of_dir(Path(d)) if cfg.get("pane_next_plan") else None
    got = _candidate(Path(d), cfg, *hit) if hit else None
    return got["id"] if got else ""


def _candidate(d, cfg, me, repo):
    from ccbridge import askq, orch_nextplan, watch_round
    try:
        with watch_round.one():                     # one process list and one reading of the records for the whole look
            every = orch_nextplan.records()
            work = orch_nextplan.open_work(me, every)
            if any(t.data.get("mode") == "plan" for t in work):
                _drop(d)                            # it goes on already: its next turns cost nothing
            return None if work or askq.holds(me) else orch_nextplan.first(cfg, me, repo, every)
    except (orch_nextplan.Unreadable, UnicodeError): # not known to be free: `plan take` names the record
        return None


# --- in the commands and the watch ---------------------------------------------------------------------------------------------
def _dir(me, repo):
    """The pane dir of `me` (`<repo>/p<n>`) of `repo`, None: no such folder."""
    from . import termguard, termsess
    d = termsess.pane_path(termguard.repo_key(repo), int(me.rpartition("/p")[2]))
    return d if d.is_dir() else None


def note(me, repo, plan):
    """`plan` of the pane `me` ended in its conversation now."""
    d = _dir(me, repo)
    if d is not None:
        with _locked(d):
            _write(d, {"ended": plan, "sid": _sid(d), "at": time.time(), "told": []})


def forget(me, repo):
    """The pane `me` has work again. Never raises."""
    with contextlib.suppress(Exception):
        d = _dir(me, repo)
        if d is not None and (d / FILE).exists():
            with _locked(d):
                _drop(d)


def event(cfg, me):
    """For the watch of the caller `me`: (candidate id, line) when it is a pane whose last plan ended here, that owns nothing and could
    take one, else None."""
    from . import orch_ident, orch_nextplan
    if not cfg.get("pane_next_plan") or not orch_nextplan.is_pane(me):
        return None
    who, repo, src = orch_ident.whoami()
    d = _dir(me, repo) if who == me and src == "pane" and repo else None
    if d is None or not (d / FILE).exists() or not _record(d):
        return None
    got = _candidate(d, cfg, me, repo)
    return (got["id"], f"{got['id']}: next_plan: this pane is free and may take it: ccbridge plan take") if got else None
