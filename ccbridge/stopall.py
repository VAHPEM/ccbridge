# -*- coding: utf-8 -*-
"""Stop all / Restart all and THE stop lock (plan stopall-1211 T1; prior art: pm2 `stop` keeps a process listed apart
from `delete`, `resurrect` brings a saved list back). The parts (what runs, how each kind stops and starts again):
`stopall_parts`; the commands: `cli_stopall`.

- **State** `<home>/stopall.json` {"state": running | stopping | stopped | restarting, "since" (ISO), "since_ts",
  "by", "stopped": {"jobs": [{job, task}], "panes": [{repo, pane, key, mid, armed}], "merge": [{repo, batch, name}],
  "vms": [name]}, "errors", "last_restart"}: this module is its one writer (atomic `jobs.write_json` under
  `stopall.lock`). What a Restart all could not start stays listed for the next one.
- **The lock**: `stopped()` is True from Stop all until Restart all clears it (state stopping / stopped). Every start
  path refuses then with `line()`: `refuse()` (OrchestratorError, CLI exit 2) in `jobs.new_job` (every job: task,
  plan, review, `--req`, `run` / `resume`, token audit), `create_task`, `continue_task`, `start_task`; `tick` / `watch`
  start nothing and print the line (`orch_board.tick_items`, `cli_watch`), so do `auto_round`, `board`; the merge
  runner (`mergeq.ensure_runner`, `mergeq_run`: `halting`); Claude Code / Eureka pane starts (`termsess.start`,
  `termrestart.restart`, `eureka_pane.server_restart`, `eureka_sched`; shells (pane 0) stay startable: Stop all
  leaves them running); the boot restore (`termrestore._gate`, `go`), `recover`. Read-only commands keep working.
- **Stop all** (`stop_all`): the lock first, set under the start lock `resources.lock()` (a start that passed its check
  has its meta written: it is seen), then at once (threads): every live job like `ccbridge stop`, every Claude Code /
  Eureka pane (`termsess.stop`: kept in the intended record, session ids kept), the merge queue's running batch (its
  suite tree killed; the runner puts it back at the queue's front and exits; main unchanged), the started UTM VMs
  (shutdown request, VM_WAIT_S, forced stop). An error is recorded, never aborts the rest.
- **Restart all** (`restart_all`): the lock cleared first (restarting, then running); one start at a time,
  SPACING_S apart, `bootinfo.memory_ok` before each (low: waits up to MEM_WAIT_S, then it and the rest are skipped
  with the reason); no suite wait, no hold window. Order: the VMs, the panes, the jobs, the merge runners with work,
  then recorded panes that are not running and the jobs a restart lost (`recover_jobs`). Standard library only."""
import contextlib
import datetime
import fcntl
import json
import os
import sys
import time

from . import config

NAME, LOCK, BUSY = "stopall.json", "stopall.lock", "restartall.lock"
STATES = ("running", "stopping", "stopped", "restarting")
LOCKED = ("stopping", "stopped")
KINDS = ("jobs", "panes", "merge", "vms")
SPACING_S, MEM_WAIT_S, MEM_POLL_S = 10.0, 120.0, 15.0      # config restart_all_spacing_s, restart_all_mem_wait_s
_now, _sleep = time.time, time.sleep
parts = None                     # stopall_parts' contract; tests inject a fake


class Halt(Exception):
    """Inside the merge runner: Stop all came while its batch ran (`halting`); the batch goes back to the front."""


def _parts():
    if parts is not None:
        return parts
    from . import stopall_parts
    return stopall_parts


def path():
    return config.home() / NAME


@contextlib.contextmanager
def _flock(name, block=True):
    h = config.home()
    h.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(str(h / name), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | (0 if block else fcntl.LOCK_NB))
        except OSError:
            yield False
            return
        yield True
    finally:
        os.close(fd)


def _empty():
    return {k: [] for k in KINDS}


def read():
    """The state as stored, well-formed (a missing or broken file: running, nothing stopped). Never writes."""
    from .jobs import read_json
    try:
        d = read_json(path(), {})
    except OSError:
        d = {}
    d = d if isinstance(d, dict) else {}
    st = d.get("stopped") if isinstance(d.get("stopped"), dict) else {}
    d["stopped"] = {k: [x for x in st.get(k) if isinstance(x, (dict, str))] if isinstance(st.get(k), list) else []
                    for k in KINDS}
    if d.get("state") not in STATES:
        d["state"] = "running"
    return d


def _update(fn):
    from .jobs import write_json
    with _flock(LOCK):
        d = read()
        fn(d)
        write_json(path(), d)
        return d


def stopped():
    """True from Stop all until Restart all cleared the lock."""
    return read()["state"] in LOCKED


def _hhmm(d):
    ts = d.get("since_ts")
    return time.strftime("%H:%M", time.localtime(float(ts))) if isinstance(ts, (int, float)) else "?"


def line():
    """The one line every refused start and `tick` / `watch` / `board` show while stopped, else None."""
    d = read()
    if d["state"] not in LOCKED:
        return None
    return f"ccbridge is stopped since {_hhmm(d)} (Stop all by {d.get('by') or '?'}); `ccbridge restart-all` resumes"


def refuse():
    """Raise ccbridge's refusal (OrchestratorError: nothing changed, exit 2) while stopped."""
    msg = line()
    if msg:
        from .orch_base import OrchestratorError
        raise OrchestratorError(msg)


def halting(fn, *a):
    """`fn(*a)` (the merge runner's suite) between two looks at the lock: stopped before or after -> Halt."""
    if stopped():
        raise Halt()
    out = fn(*a)
    if stopped():
        raise Halt()
    return out


def status():
    d = read()
    try:
        wait = [dict({k: w[k] for k in ("repo", "pane", "why")}, **_parts().display(w)) for w in _parts().waiting(d)]
    except Exception as e:  # noqa: BLE001 - the state itself is still worth showing
        wait = [{"repo": None, "pane": None, "why": f"could not look: {type(e).__name__}: {e}"[:200]}]
    return {"state": d["state"], "since": d.get("since"), "by": d.get("by"), "stopped": d["stopped"],
            "waiting": wait}


def _iso(t):
    return datetime.datetime.fromtimestamp(t).astimezone().isoformat(timespec="seconds")


def _add(old, new):
    """`old` + `new`; an item in both: the new record (a pane's `mid` / `armed` as this Stop all saw them)."""
    keys = [_ident(x) for x in new]
    return [x for x in old if _ident(x) not in keys] + new


def _key(x):
    return json.dumps(_ident(x))


def _seq(d):
    return d["seq"] if isinstance(d.get("seq"), int) else 0


def _ident(x):
    if isinstance(x, str) or not isinstance(x, dict):
        return x
    if x.get("job"):
        return x["job"]
    if "batch" in x:                               # a merge queue: by its name (a plan entry has no batch)
        return ("merge", x.get("name") or x.get("repo"))
    return x.get("name") or (x.get("key"), str(x.get("pane")))


def _log(cfg, text, level="info"):
    try:
        from . import logs
        logs.write(text[:logs.MSG_CHARS], repo=str(config.repo_root()), level=level, source="ccbridge", cfg=cfg,
                   by="board")
    except Exception as e:  # noqa: BLE001 - the Log tab is a report, never a reason to fail
        print(f"stopall: log: {type(e).__name__}: {e}", file=sys.stderr)


def _warn(errors):
    """-> (errors, warnings): a VM look macOS refused (Automation, -1743) is a warning, never a failure."""
    w = [e for e in errors if e == getattr(_parts(), "AUTOMATION", None)]
    return [e for e in errors if e not in w], list(dict.fromkeys(w))


def _count(got):
    return ", ".join(f"{len(got[k])} {k if k != 'merge' else 'merge batches'}" for k in KINDS)


# --- Stop all -----------------------------------------------------------------------------------------------------
def stop_all(by, *, dry_run=False):
    """-> {"stopped": {jobs, panes, merge, vms}, "errors": [str]}. `dry_run`: what it would stop; changes nothing."""
    p, cfg = _parts(), config.load()
    if dry_run:
        found, errors = p.find(cfg)
        errors, warns = _warn(errors)
        return {"stopped": {k: [p.public(k, x) for x in found[k]] for k in KINDS}, "errors": errors, "warnings": warns}
    from . import resources
    t = _now()

    def lock(d):
        if d["state"] not in LOCKED:
            d.update(since=_iso(t), since_ts=t, by=str(by))
        d.update(state="stopping")
    with resources.lock():           # no start is between its check and its meta now: every job started is seen
        _update(lock)
    got, errors = p.stop_everything(cfg)
    more, errs2 = p.stop_everything(cfg, only="jobs")        # a job whose start raced the lock
    got["jobs"] += [j for j in more["jobs"] if _ident(j) not in [_ident(x) for x in got["jobs"]]]
    errors, warns = _warn(errors + errs2)

    def done(d):
        d["seq"] = n = _seq(d) + 1                 # Restart all keeps what a Stop all after its start stopped again
        marks = d["marks"] = {k: v for k, v in (d.get("marks") or {}).items() if isinstance(v, dict)}
        for k in KINDS:
            d["stopped"][k] = _add(d["stopped"][k], [p.public(k, x, keep=True) for x in got[k]])
            marks.setdefault(k, {}).update({_key(x): n for x in got[k]})
        d.update(state="stopped", errors=errors[-50:])
    _update(done)
    _log(cfg, f"Stop all by {by}: {_count(got)} stopped; nothing starts until Restart all"
         + (f"; {len(errors)} error(s)" if errors else "") + ("; lab VMs not looked at: macOS Automation refused"
                                                               if warns else ""), "warn" if errors or warns else "info")
    for x in [x for x in got["panes"] if x.get("own")]:   # typed in a pane: that pane last (this process ends too)
        try:
            p.stop_own(x)
        except Exception as e:  # noqa: BLE001 - recorded; the rest is stopped already
            errors.append(f"{p.label('panes', x)}: {type(e).__name__}: {e}"[:300])
    return {"stopped": {k: [p.public(k, x) for x in got[k]] for k in KINDS}, "errors": errors, "warnings": warns}


# --- Restart all --------------------------------------------------------------------------------------------------
def _memory(cfg):
    """-> None when a start may go, else why not (after waiting up to MEM_WAIT_S)."""
    from . import bootinfo
    end = _now() + float(cfg.get("restart_all_mem_wait_s", MEM_WAIT_S))
    while True:
        ok, why = bootinfo.memory_ok(cfg)
        if ok is True:
            return None
        if _now() >= end:
            return f"memory {'low' if ok is False else 'unknown'}: {why}"
        _sleep(MEM_POLL_S)


def restart_all(by, *, dry_run=False):
    """-> {"started": {jobs, panes, merge, vms}, "skipped": [{what, why}], "errors": [str]}. `dry_run`: what it
    would start; changes nothing."""
    p, cfg = _parts(), config.load()
    d = read()
    plan, errors = p.plan(d, cfg)
    started, skipped = _empty(), []
    if dry_run:
        for kind, x in plan:
            started[kind].append(p.public(kind, x))
        return {"started": started, "skipped": skipped, "errors": errors}
    with _flock(BUSY, block=False) as mine:
        if not mine:
            return {"started": started, "skipped": [], "errors": ["Restart all is running already"]}
        t = _now()
        seq0 = _seq(_update(lambda d: d.update(state="restarting", since=_iso(t), since_ts=t, by=str(by))))
        gone, last, low, when = _empty(), None, None, _iso(t)
        spacing = float(cfg.get("restart_all_spacing_s", SPACING_S))
        for kind, x in plan:
            what = p.label(kind, x)
            if stopped():                          # a Stop all came in meanwhile: the rest stays stopped
                low = low or "Stop all came in while Restart all ran"
            if low is None and last is not None:
                _sleep(max(0.0, last + spacing - _now()))
            if low is None:
                low = _memory(cfg)
            if low is not None:
                skipped.append({"what": what, "why": low})
                continue
            try:
                state, why = p.start(kind, x, cfg, by, when)
            except Exception as e:  # noqa: BLE001 - one start failing never keeps the others stopped
                state, why = "failed", f"{type(e).__name__}: {e}"
            if state == "failed":
                errors.append(f"{what}: {why}"[:300])
                continue
            if state == "kept":                    # not started, not failed (macOS Automation): the next one tries
                skipped.append({"what": what, "why": why})
                continue
            gone[kind].append(_ident(x))           # started, or nothing to start: no longer Stop all's to bring back
            if state == "started":
                started[kind].append(p.public(kind, x))
                last = _now()
            else:
                skipped.append({"what": what, "why": why})
        halted = stopped()

        def fin(d):
            marks = d.get("marks") if isinstance(d.get("marks"), dict) else {}
            mine = {k: {i for i in gone[k] if (marks.get(k) or {}).get(json.dumps(i), 0) <= seq0} for k in KINDS}
            d["stopped"] = {k: [x for x in d["stopped"][k] if _ident(x) not in mine[k]] for k in KINDS}
            d["marks"] = {k: {_key(x): (marks.get(k) or {}).get(_key(x), 0) for x in d["stopped"][k]} for k in KINDS}
            d["last_restart"] = {"by": str(by), "at": when, "started": _count(started), "skipped": len(skipped),
                                 "errors": errors[-20:]}
            if not halted:
                d.update(state="running", since=_iso(_now()), since_ts=_now(), by=str(by))
        _update(fin)
    _log(cfg, f"Restart all by {by}: {_count(started)} started" + (f", {len(skipped)} skipped" if skipped else "")
         + (f"; {len(errors)} error(s)" if errors else ""), "warn" if errors or skipped else "info")
    return {"started": started, "skipped": skipped, "errors": errors}
