# -*- coding: utf-8 -*-
"""Stop all / Restart all and THE stop lock (plan stopall-1211 T1; prior art: pm2 `stop` keeps a process listed apart
from `delete`, `resurrect` brings a saved list back). The parts (what runs, how each kind stops and starts again):
`stopall_parts`; the commands: `cli_stopall`.

- **State** `<home>/stopall.json` (config `store` on: the document `<person>/stopall`, `store_brake`) {"state": running | stopping | stopped | restarting, "since" (ISO), "since_ts",
  "by", "stopped": {"jobs": [{job, task}], "panes": [{repo, pane, key, mid, armed}], "merge": [{repo, batch, name}],
  "vms": [name], "bg": [item]}, "safe" (while a safe stop waits), "errors", "last_restart"}: this module is its one
  writer (atomic `jobs.write_json` under `stopall.lock`). What a Restart all could not start stays listed for the next.
- **The lock**: `stopped()` is True from Stop all until Restart all clears it (state stopping / stopped). Every start
  path refuses then with `line()`: `refuse()` (OrchestratorError, CLI exit 2) in `jobs.new_job` (every job: task,
  plan, review, `--req`, `run` / `resume`, token audit), `create_task`, `continue_task`, `start_task`; `tick` / `watch`
  start nothing and print the line (`orch_board.tick_items`, `cli_watch`), so do `auto_round`, `board`; the merge
  runner (`mergeq.ensure_runner`, `mergeq_run`: `halting`); Claude Code / Eureka pane starts (`termsess.start`,
  `termrestart.restart`, `eureka_pane.server_restart`, `eureka_sched`; shells (pane 0) stay startable: Stop all
  leaves them running); the boot restore (`termrestore._gate`, `go`), `recover`. Read-only commands keep working.
- **Stop all** (`stop_all`): the lock first, set under the start lock `resources.lock()` (a start that passed its check
  has its meta written: it is seen). Mode "safe" (default; `stopall_safe`): what is busy stops at the end of its turn,
  forced at the deadline (`safe`). Mode "now" / that end, at once (threads): every live job like `ccbridge stop`, every
  Claude Code / Eureka pane (`termsess.stop`: kept in the intended record, session ids kept), the merge queue's running
  batch (its suite tree killed; back at the queue's front; main unchanged), the started UTM VMs (shutdown request,
  VM_WAIT_S, forced stop), detached background work (`stopall_bg`). An error is recorded, never aborts the rest.
- **Restart all** (`restart_all`): the lock cleared first (restarting, then running); one start at a time,
  SPACING_S apart, `bootinfo.memory_ok` before each (low: waits up to MEM_WAIT_S, then it and the rest are skipped
  with the reason); no suite wait, no hold window. Order: the VMs, the panes, the jobs, the merge runners with work,
  then recorded panes that are not running and the jobs a restart lost (`recover_jobs`). Standard library only."""
import contextlib
import fcntl
import json
import os
import sys
import time

from . import brake_people, config, launchlog, pause, store_door_switch, tasks
from .stopall_items import KINDS, _add, _count, _empty, _ident, _iso, _key, _kinds, _seq

NAME, LOCK, BUSY = "stopall.json", "stopall.lock", "restartall.lock"
STATES = ("running", "stopping", "stopped", "restarting")
LOCKED = ("stopping", "stopped")
MODES = ("safe", "now")                                # safe: `stopall_safe` (the default); now: everything at once
SPACING_S, MEM_WAIT_S, MEM_POLL_S = 10.0, 120.0, 15.0      # config restart_all_spacing_s, restart_all_mem_wait_s
_now, _sleep = time.time, time.sleep
parts = None                     # stopall_parts' contract; tests inject a fake


class Halt(Exception):
    """Inside the merge runner: Stop all came while its batch ran (`halting`); the batch goes back to the front."""


def _parts():
    from . import stopall_parts
    return stopall_parts if parts is None else parts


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


def read(strict=""):
    """The state as stored, well-formed (a missing or broken file: running, nothing stopped). Never writes. Config `store` on: the
    document `<person>/stopall`, as `pause.read`: "down" when the server is away."""
    from .jobs import read_json
    if tasks.on():
        from . import store_brake
        return store_brake.view(SPEC, strict)
    try:
        d = read_json(path(), {})
    except OSError:
        d = {}
    return _shape(d)


def _shape(d):
    d = d if isinstance(d, dict) else {}
    st = d.get("stopped") if isinstance(d.get("stopped"), dict) else {}
    d["stopped"] = {k: [x for x in st.get(k) if isinstance(x, (dict, str))] if isinstance(st.get(k), list) else []
                    for k in KINDS}
    if d.get("state") not in STATES:
        d["state"] = "running"
    return d


SPEC = ("stopall", _shape, lambda x: x)                  # `store_brake`


def _update(fn, late=False):
    """`late`: as `pause.update`."""
    from .stopall_bg import write_private as write_json     # 0600: background work's argv / cwd / env
    with _flock(LOCK):
        if tasks.on():
            from . import store_brake
            return store_brake.update(SPEC, fn, late)
        d = read()
        fn(d)
        write_json(path(), d)
        return d


def stopped():
    """True from Stop all until Restart all cleared the lock; also while the store cannot say it: nothing starts then."""
    d = read()
    return d["state"] in LOCKED or bool(d.get("down"))


def cutting():
    """This process's running work is cut now (`halting`): with more people a batch goes by those who are in it."""
    said = brake_people.cuts()
    return cutting_own() if said is None else said


def cutting_own():
    """This person's running work is cut now: stopped, a Stop now, a safe stop past its deadline, a pause / app hold."""
    from . import stopall_safe
    d = read()
    text = None if d.get("down") else pause.line()
    away = d.get("down") or (text or "").startswith(pause._down(""))       # also one that went between the two looks: it cuts nothing
    held = pause.read()["paused"] if away else text is not None
    return d["state"] == "stopped" or held or d["state"] == "stopping" and (
        not isinstance(d.get("safe"), dict) or stopall_safe.expired(d))


def _hhmm(d):
    ts = d.get("since_ts")
    return time.strftime("%H:%M", time.localtime(float(ts))) if isinstance(ts, (int, float)) else "?"


def line(expire=False):
    """The one line every refused start and `tick` / `watch` / `board` show while stopped, else None. `expire` (tick):
    an expired safe stop's deadline is acted on first."""
    if expire:
        from . import stopall_safe
        stopall_safe.expire()
    d = read()
    if d["state"] not in LOCKED:
        return f"ccbridge starts nothing: {d['down']}" if d.get("down") else None
    s = d.get("safe") if d["state"] == "stopping" and isinstance(d.get("safe"), dict) else None
    how = f"; safe stop, forced at {_hhmm({'since_ts': s.get('deadline_ts')})}" if s else ""
    return (f"ccbridge is {'stopping' if s else 'stopped'} since {_hhmm(d)} (Stop all by {d.get('by') or '?'}{how}); "
            "`ccbridge restart-all` resumes")


def refuse(bare=False):
    """Raise ccbridge's refusal (OrchestratorError: nothing changed, exit 2) while stopped; `bare`: also while paused."""
    msg = line() or (pause.line() if bare else None)
    if msg:
        from . import store_brake
        raise store_brake.refusal(msg, read()["state"] in LOCKED)


def halting(fn, *a):
    """`fn(*a)` (the merge runner's suite) between two looks at the lock: cut before or after -> Halt (a safe stop
    lets a running batch finish inside its window: `cutting`); `seq`: a pause that came and ended meanwhile cut it too."""
    seq = pause.read()["seq"]
    if cutting():
        raise Halt()
    out = fn(*a)
    if cutting() or pause.read()["seq"] != seq and brake_people.alone():
        raise Halt()
    return out


def status():
    from . import reqbg_stopall, stopall_safe
    stopall_safe.expire()                          # an expired deadline is acted on by the board's poll
    d = read()
    try:
        wait = [dict({k: w[k] for k in ("repo", "pane", "why")}, **_parts().display(w)) for w in _parts().waiting(d)]
    except Exception as e:  # noqa: BLE001 - the state itself is still worth showing
        wait = [{"repo": None, "pane": None, "why": f"could not look: {type(e).__name__}: {e}"[:200]}]
    out = {"state": d["state"], "since": d.get("since"), "by": d.get("by"), "waiting": wait,
           "stopped": {k: [reqbg_stopall.public(x) if k == "bg" and isinstance(x, dict) else x for x in v]
                       for k, v in d["stopped"].items()}}          # bg: never its env / argv record (board GET)
    out["notrec"] = launchlog.notrec(config.home())          # found, not in the launch log: never stopped
    if d["state"] == "stopping":
        out["stopping"] = stopall_safe.info(d)
    return out


def _log(cfg, text, level="info"):
    try:
        from . import logs
        logs.write(text[:logs.MSG_CHARS], repo=str(config.repo_root()), level=level, source="ccbridge", cfg=cfg,
                   by="board")
    except Exception as e:  # noqa: BLE001 - the log is a report, never a reason to fail
        print(f"stopall: log: {type(e).__name__}: {e}", file=sys.stderr)


def _warn(errors):
    """-> (errors, warnings): a VM look macOS refused (Automation, -1743), or jobs found without the store: a warning, never a failure."""
    from .jobbrake import NOTES
    w = [e for e in errors if e in (getattr(_parts(), "AUTOMATION", None), *NOTES)]
    return [e for e in errors if e not in w], list(dict.fromkeys(w))


# --- Stop all -----------------------------------------------------------------------------------------------------
def _out(p, got, errors, warns, **more):          # notrec: launchd jobs found, not in the launch log: never stopped
    return dict({"stopped": {k: [p.public(k, x) for x in got[k]] for k in KINDS}, "errors": errors,
                 "warnings": warns, "notrec": launchlog.notrec(config.home())}, **more)


@store_door_switch.brake()
def stop_all(by, *, dry_run=False, mode="safe"):
    """-> {"stopped": {jobs, panes, merge, vms, bg}, "errors": [str], "warnings"} (+ "stopping": `stopall_safe.info`
    while a safe stop waits). `mode` "safe" (the default, `stopall_safe`): the lock at once, what is at rest stops now,
    what is busy at the end of its turn or at the deadline; "now": everything at once (also cuts a safe stop's wait).
    `dry_run`: what it would stop ("busy": what a safe stop would wait for); changes nothing."""
    if mode not in MODES:
        raise ValueError("mode: safe | now")
    from . import jobbrake, resources, stopall_items, stopall_safe
    p, cfg = _parts(), config.load()
    if dry_run:
        found, errors = p.find(cfg)
        found, (errors, warns) = _kinds(found), _warn(errors)
        busy = (getattr(p, "busy", None) or (lambda c, f: []))(cfg, found) if mode == "safe" else []
        return _out(p, found, errors, warns, mode=mode, grace_min=stopall_safe.grace_s(cfg) / 60.0,
                    busy=[{"kind": k, "what": p.label(k, x), "why": why} for k, x, why in busy])
    t = _now()
    end = t + stopall_safe.grace_s(cfg)

    def lock(d):
        if d["state"] not in LOCKED:
            d.update(since=_iso(t), since_ts=t, by=str(by))
        keep = d["state"] == "stopping" and isinstance(d.get("safe"), dict)
        if mode == "now":
            d.pop("safe", None)                    # Stop now: a safe stop's wait is cut
        elif not keep:
            d["safe"] = {"mode": "safe", "by": str(by), "deadline_ts": end, "deadline": _iso(end), "busy": []}
        d.update(state="stopping", seq=_seq(d) + 1, errors=[])   # marks: Restart all keeps what a later Stop all stops
    with resources.lock():           # no start is between its check and its meta now: every job started is seen
        d = _update(lock, late=True)
    with stopall_safe.driving(True):     # one stepper at a time: a Stop now waits for a driver's step in flight
        state, got, errors, warns = _step(p, cfg, by, first=True)
    if state == "waiting":
        stopall_safe.spawn_driver()
    errors[:0] = d.get("moved") or []
    now = read()
    apart = stopall_items.apart(d, now)            # it says all that `jobbrake.NOTES` say
    warns = [w for w in warns if w not in jobbrake.NOTES] + [apart] if apart else warns
    res = _out(p, got, errors, warns)
    if state == "waiting":
        res["stopping"] = stopall_safe.info(now)
    for x in [x for x in got["panes"] if x.get("own")]:   # typed in a pane: that pane last (this process ends too)
        try:
            p.stop_own(x)
        except Exception as e:  # noqa: BLE001 - recorded; the rest is stopped already
            errors.append(f"{p.label('panes', x)}: {type(e).__name__}: {e}"[:300])
    return res


def safe_step(by=None):
    """One step of a safe stop (`stopall_safe.step`, under the drive lock). -> "done" | "waiting"."""
    p, cfg = _parts(), config.load()
    state, got, errors, _w = _step(p, cfg, by)
    for x in [x for x in got["panes"] if x.get("own")]:
        p.stop_own(x)
    return state


def _record(p, got, errors, final, busy=None):
    def fn(d):
        n = _seq(d)
        marks = d["marks"] = {k: v for k, v in (d.get("marks") or {}).items() if isinstance(v, dict)}
        for k in KINDS:
            d["stopped"][k] = _add(d["stopped"][k], [p.public(k, x, keep=True) for x in got[k]])
            marks.setdefault(k, {}).update({_key(x): n for x in got[k]})
        d["errors"] = ([e for e in d.get("errors") or [] if isinstance(e, str) and e not in errors] + errors)[-50:]
        if final:
            d.pop("safe", None)
            d["state"] = "stopped"
        elif isinstance(d.get("safe"), dict):
            d["safe"]["busy"] = busy or []
    d = _update(fn, late=True)
    errors += d.get("moved") or []
    return d


def _step(p, cfg, by, first=False):
    """-> (state, got, errors, warnings). Not stopping (a Restart all or a Stop now came first): "done", nothing."""
    from . import stopall_safe
    d = read()
    if d["state"] != "stopping":
        return "done", _empty(), [], []
    by = by or d.get("by") or "?"
    safe = d.get("safe") if isinstance(d.get("safe"), dict) else None
    if safe is None or stopall_safe.expired(d):
        return _stop_now(p, cfg, by, d, forced=safe is not None)
    found, errors = p.find(cfg)
    found = _kinds(found)
    busy = (getattr(p, "busy", None) or (lambda c, f: []))(cfg, found)
    if not busy and not stopall_safe.away(errors):     # everything at rest: the rest stops as Stop now does
        return _stop_now(p, cfg, by, d)
    n, held = _seq(d), {(k, _key(x)) for k, x, _ in busy}
    termed = {k for k, v in ((d.get("marks") or {}).get("bg") or {}).items() if v == n}
    ready = {k: [x for x in found[k] if (k, _key(x)) not in held] for k in KINDS}
    soft = [x for x in found["bg"] if _key(x) not in termed]       # SIGTERM once (launchd: removed): time to save
    got, errs = p.stop_everything(cfg, found=ready) if any(ready.values()) else (_empty(), [])
    got = _kinds(got)
    if soft:
        g2, e2 = p.stop_everything(cfg, found=dict(_empty(), bg=soft), soft=True)
        got["bg"] += _kinds(g2)["bg"]
        errs += e2
    errors, warns = _warn(errors + errs)
    rows = [{"kind": k, "what": p.label(k, x), "why": why} for k, x, why in busy]
    _record(p, got, errors, False, rows)
    if first:
        _log(cfg, f"Stop all (safe) by {by}: {_count(got)} stopped at once; {len(rows)} still running (stopped at the "
             f"end of their turn, at the latest {_hhmm({'since_ts': safe.get('deadline_ts')})}); nothing starts "
             "until Restart all")
    return "waiting", got, errors, warns


def _stop_now(p, cfg, by, d, forced=False):
    """Today's Stop all (mode now; the end of a safe stop): everything at once, then the jobs a start raced in."""
    from . import reqbg_stopall, stopall_safe
    got, errors = p.stop_everything(cfg)
    more, errs2 = p.stop_everything(cfg, only="jobs")         # a job whose start raced the lock
    got, more = _kinds(got), _kinds(more)
    got["jobs"] += [j for j in more["jobs"] if _ident(j) not in [_ident(x) for x in got["jobs"]]]
    left = []
    if forced:                                     # the deadline: background work still alive after its SIGTERM
        try:
            n = _seq(d)
            left = reqbg_stopall.kill_left([x for x in d["stopped"]["bg"] if isinstance(x, dict) and
                                         ((d.get("marks") or {}).get("bg") or {}).get(_key(x)) == n])
        except Exception as e:  # noqa: BLE001 - recorded; the rest is stopped
            errors.append(f"bg: could not kill what was left: {type(e).__name__}: {e}"[:300])
    errors, warns = _warn(errors + [e for e in errs2 if e not in errors])
    _record(p, got, errors, not stopall_safe.away(errors))
    if stopall_safe.away(errors):
        return "waiting", got, errors, warns
    how = f" (safe stop: forced at its deadline{f', {len(left)} background killed' if left else ''})" if forced else ""
    _log(cfg, f"Stop all by {by}{how}: {_count(got)} stopped; nothing starts until Restart all"
         + (f"; {len(errors)} error(s)" if errors else "") + ("; lab VMs not looked at: macOS Automation refused" if getattr(
             p, "AUTOMATION", None) in warns else "; without the store" if warns else ""), "warn" if errors or warns else "info")
    return "done", got, errors, warns


# --- Restart all --------------------------------------------------------------------------------------------------
def _memory(cfg, over=None):
    """-> None when a start may go, else why not (after waiting up to MEM_WAIT_S for memory). With more people it also waits for its turn after
    anybody's last start, without that limit, until `over()`: also None, the caller looks at the hold itself (default: `pause.blocked`)."""
    from . import bootinfo, startturn
    end = _now() + float(cfg.get("restart_all_mem_wait_s", MEM_WAIT_S))
    while True:
        ok, why = bootinfo.memory_ok(cfg)
        left = startturn.turn(float(cfg.get("restart_all_spacing_s", SPACING_S))) if ok is True else MEM_POLL_S
        if not left or ok is True and (over() if over else pause.blocked(cfg)):
            return None
        if ok is True:                                 # memory enough: its limit begins anew when that ends
            end = _now() + float(cfg.get("restart_all_mem_wait_s", MEM_WAIT_S))
        elif _now() >= end:
            return f"memory {'low' if ok is False else 'unknown'}: {why}"
        _sleep(min(left, MEM_POLL_S))


def restart_all(by, *, dry_run=False):
    """-> {"started": {jobs, panes, merge, vms}, "skipped": [{what, why}], "errors": [str]}. `dry_run`: what it
    would start; changes nothing. During a safe Stop all's wait (`stopping`) it CANCELS that stop: what it stopped
    starts again, what it had not stopped yet runs on ("cancelled": True)."""
    from . import pause_back, stopall_safe
    p, cfg = _parts(), config.load()
    started, skipped = _empty(), []
    if dry_run:
        plan, errors = p.plan(pause_back.give(read(strict="Restart all")), cfg)
        why = pause.app_hold(cfg) and "an app of pause_apps is open: it starts by itself after it"
        skipped = [{"what": p.label(k, x), "why": why} for k, x in plan if why and k in pause.KINDS]
        for kind, x in plan:
            started[kind] += [] if why and kind in pause.KINDS else [p.public(kind, x)]
        return {"started": started, "skipped": skipped, "errors": errors}
    read(strict="Restart all")
    with _flock(BUSY, block=False) as mine:
        if not mine:
            return {"started": started, "skipped": [], "errors": ["Restart all is running already"]}
        t = _now()

        def go(d):
            go.cancelled = d["state"] == "stopping"
            d.pop("safe", None)
            pause_back.give(d).update(state="restarting", since=_iso(t), since_ts=t, by=str(by))     # a pause ends too
        with pause_back.handover(), stopall_safe.driving(True):     # no safe-stop step, pause or its start in flight
            seq0 = _seq(_update(go))
            pause_back.ended()
        plan, errors = p.plan(read(), cfg)
        gone, last, low, when = _empty(), None, None, _iso(t)
        spacing = float(cfg.get("restart_all_spacing_s", SPACING_S))
        for kind, x in plan:
            what = p.label(kind, x)
            if stopped():                          # a Stop all came in meanwhile: the rest stays stopped
                low = low or read().get("down") or "Stop all came in while Restart all ran"
            held = pause_back.held(kind, cfg)      # an app is open or a new pause: `begin` lists it, nothing starts
            if low is None and last is not None and not held:
                _sleep(max(0.0, last + spacing - _now()))
            if low is None and not held:
                low = _memory(cfg, lambda: stopped() or pause_back.held(kind, cfg))     # noqa: B023 - called at once
                if low is None and stopped():
                    low = read().get("down") or "Stop all came in while Restart all ran"
            if low is not None and not held:
                skipped.append({"what": what, "why": low})
                continue
            try:
                state, why = pause_back.begin(p, kind, x, cfg, by, when)
            except Exception as e:  # noqa: BLE001 - one start failing never keeps the others stopped
                state, why = "failed", f"{type(e).__name__}: {e}"
            if state in ("failed", "kept"):        # kept: not started, not failed (macOS Automation): the next one tries
                (errors.append(f"{what}: {why}"[:300]) if state == "failed" else skipped.append({"what": what, "why": why}))
                continue
            gone[kind].append(_ident(x))           # started, nothing to start or the pause's: not Stop all's any more
            if state == "started":
                started[kind].append(p.public(kind, x))
                last = _now()
            else:
                skipped.append({"what": what, "why": why})
        halted = read()["state"] in LOCKED

        def fin(d):
            marks = d.get("marks") if isinstance(d.get("marks"), dict) else {}
            mine = {k: {i for i in gone[k] if (marks.get(k) or {}).get(json.dumps(i), 0) <= seq0} for k in KINDS}
            d["stopped"] = {k: [x for x in d["stopped"][k] if _ident(x) not in mine[k]] for k in KINDS}
            d["marks"] = {k: {_key(x): (marks.get(k) or {}).get(_key(x), 0) for x in d["stopped"][k]} for k in KINDS}
            d["last_restart"] = {"by": str(by), "at": when, "started": _count(started), "skipped": len(skipped),
                                 "errors": errors[-20:]}
            if not halted:
                d.update(state="running", since=_iso(_now()), since_ts=_now(), by=str(by))
        _update(fin, late=True)                # without the store too: what runs again is on no list any more
    _log(cfg, f"Restart all by {by}" + (" (the safe Stop all under way cancelled)" if go.cancelled else "")
         + f": {_count(started)} started" + (f", {len(skipped)} skipped" if skipped else "")
         + (f"; {len(errors)} error(s)" if errors else ""), "warn" if errors or skipped else "info")
    return dict({"started": started, "skipped": skipped, "errors": errors}, **({"cancelled": True} if go.cancelled
                                                                              else {}))
