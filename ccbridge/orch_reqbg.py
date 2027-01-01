# -*- coding: utf-8 -*-
"""REQ background runs (`ccbridge req bg start|list|pause|resume|stop`): what an Eureka needs to outlive its turn
(an experiment pipeline, a guard) started by ccbridge, never by a service manager, so the Factory can pause / resume / stop it
on Ve's word without Ve typing into the Eureka pane (docs/ARCHITECTURE.md "REQ background runs").

Record: `bg.json` beside req.json (`eureka_store.update_bg`, under bg.lock): {name: {name, argv, cwd, env, out, err,
state, pid, start, token, started_at, started_ts, by, exit, ended_at, why, runs, seq, events}}. States: running,
pausing / stopping (a pause / stop in flight), paused, stopped, ended (exit N, written by the wrapper:
`reqbg_proc`). `list` adds "gone" (recorded running, its pid + start time no longer there) and "could not look"
(ps failed). Who: `start` only the REQ's own Eureka (by process ancestry: `eureka_role.caller_role_owner`) while the
REQ is `working`; pause / resume / stop its owner orchestrator (`orch_ident`; any Factory caller for a REQ without
owner) or that owner's Eureka; `list` anyone. Every write passes `refuse_inside_worker`. Each change: one REQ history
entry, one `ccbridge log` line, one `req_bg` watch / tick line to the REQ's Eureka and the Factory (`lines`).

Config `store` on: the records are rows of `bg_runs`, and no transaction is held while a process starts (`_begin`): the record says
`running` with its token first, the process starts, its pid follows (the wrapper writes it too, `reqbg_proc._own_start`). All of it is
under the start lock, so a pause / stop that finds a record without a pid waits for that lock (`_settled`) and looks again."""
import contextlib
import os
import re
import secrets
import time

from . import config, eureka_store as store, jobs, orch_base, repoid_now, watch_round
from .orch_base import OrchestratorError

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,39}$")
LIVE = ("running", "pausing", "stopping")
EVENT_FRESH = 3600                   # s: a change older than this gives no watch line (a new watch never replays it)
EVENTS_KEPT = 20
STARTING_S = 30                      # s: store on, a record without a pid younger than this is a start on its way, not a dead one
LINE_MAX = 240
STOPALL, RESTARTALL = "Stop all", "Restart all"     # `reqbg_stopall`: ccbridge's own calls
now_iso = jobs.now_iso


def out_dir(rid, name):
    """Where a run's stdout / stderr go: under `scratch/eureka` (Eureka reads it; its Bash may not name the store)."""
    h = config.refuse_forbidden_home("REQ background run output", OrchestratorError)
    return h / "scratch" / "eureka" / "reqbg" / rid / name


def duration(s):
    s = int(s or 0)
    return f"{s // 3600}h{s % 3600 // 60:02d}m" if s >= 3600 else f"{s // 60}m{s % 60:02d}s" if s >= 60 else f"{s}s"


def event(rec, what, by, why="", ve_words="", **more):
    """Append one change to `rec["events"]` (its `seq` keys the watch line)."""
    rec["seq"] = int(rec.get("seq") or 0) + 1
    ev = dict({"seq": rec["seq"], "at": now_iso(), "ts": time.time(), "what": what, "by": by, "why": why,
               "ve_words": ve_words}, **more)
    rec["events"] = ([e for e in rec.get("events") or [] if isinstance(e, dict)] + [ev])[-EVENTS_KEPT:]
    return ev


def pid_seen(rec, pid, start):
    """The process of the start `rec` records, into it and into that start's event. A start time nobody could see (None) never replaces one
    that is there: the starter and the wrapper both write, in either order."""
    rec["pid"] = pid
    if start:
        rec["start"] = start
    ev = next((e for e in reversed(rec.get("events") or []) if e.get("what") in ("start", "resume", "restart")), {})
    if "pid" in ev:
        ev["pid"] = pid


def after(rid, name, what, by, why="", ve_words="", actor="factory"):
    """A change's REQ history entry and its `ccbridge log` line; neither failing undoes the change."""
    entry = {"at": now_iso(), "bg": what, "run": name, "actor": actor, "by": by, "why": why, "ve_words": ve_words}
    try:
        store.update_req(rid, lambda d: d.setdefault("history", []).append(entry))
    except Exception:  # noqa: BLE001 - the record holds the change; history is the report
        pass
    try:
        from . import logs
        repo = repoid_now.of(store.read_req(rid)) or None
        verb = {"ended": "ended", "start": "was started", "pause": "was paused", "resume": "was resumed",
                "stop": "was stopped"}.get(what, what)
        msg = f"{rid}'s background run {name} {verb}" + (f" by {by}" if what != "ended" else "") + (
            f": {why}" if why else "") + (f" (Ve: \"{ve_words}\")" if ve_words else "")
        logs.write(" ".join(msg.split())[:logs.MSG_CHARS], repo=repo, level="info", source="ccbridge",
                   by="ccbridge", kind="decision")
    except Exception:  # noqa: BLE001 - the log is a report, never a reason to fail
        pass


# --- who --------------------------------------------------------------------------------------------------------------
def caller():
    """(role, repo realpath, owner) by process ancestry (`eureka_role.caller_role_owner`): the seam tests patch."""
    from . import eureka_role
    return eureka_role.caller_role_owner()


def _owner(r):
    from .eureka_owner import owner_of
    return owner_of(r)


def _is_its_eureka(r, c):
    return c[0] == "eureka" and c[1] == repoid_now.of(r) and c[2] == _owner(r)


def _eureka_name(r):
    o = _owner(r)
    return f"the Eureka of {o}" if o else "the shared Eureka"


def gate_start(rid, r):
    """Only the REQ's own Eureka (repo and owner), only while the REQ is `working`. -> who, for the record."""
    orch_base.refuse_inside_worker()
    c = caller()
    if not _is_its_eureka(r, c):
        raise OrchestratorError(f"refused: `req bg start` is for {_eureka_name(r)} of {r.get('repo')} only (the "
                                f"Eureka pane working {rid}); the Factory pauses / resumes / stops runs")
    if r.get("state") != "working":
        raise OrchestratorError(f"refused: {rid} is {r.get('state')}: a background run starts only while it is working")
    return _eureka_name(r)


def gate_control(rid, r, what):
    """pause / resume / stop: the REQ's owner orchestrator or that owner's Eureka; workers, another owner and another
    owner's Eureka refused. -> (who, actor)."""
    from . import eureka_role, orch_ident
    orch_base.refuse_inside_worker()
    c = caller()
    if c[0] in eureka_role.EUREKAS:
        if _is_its_eureka(r, c):
            return _eureka_name(r), "eureka"
        raise OrchestratorError(f"refused: `req bg {what}` on {rid}: it belongs to {_eureka_name(r)} of "
                                f"{r.get('repo')}, not to this Eureka pane")
    me, _repo, src = orch_ident.whoami()
    if src == "worker":
        raise OrchestratorError(f"refused: `req bg {what}`: a process above this one runs under a worker job")
    owner = _owner(r)
    if owner is not None and me != owner:
        raise OrchestratorError(f"refused: `req bg {what}` on {rid} is for its owner {owner} (or its Eureka); this "
                                f"caller is {me}")
    return (me if orch_ident.valid(me) else "the Factory"), "factory"


# --- commands ---------------------------------------------------------------------------------------------------------
def _refuse_stopped():
    """No run starts while ccbridge is stopped (Stop all until Restart all), paused or held by an open app."""
    from . import stopall
    stopall.refuse(bare=True)


def _preflight():
    from . import reqbg_proc
    try:
        reqbg_proc.preflight()           # P6: fail closed: no sandbox, no run
    except RuntimeError as e:
        raise OrchestratorError(f"refused: {e}") from None


def _process(rid, name, rec, token):
    from . import reqbg_proc
    pid, start = reqbg_proc.spawn(rid, name, token, rec["argv"], rec["cwd"], rec.get("env") or {}, rec["out"],
                                  rec["err"])
    return {"pid": pid, "start": start}


def _spawn(rid, name, rec):
    """Start the run `rec`. Store on: only its record, `_begin` starts it once that is saved."""
    token = secrets.token_hex(8)
    if store.on():
        got = {"pid": None, "start": None}
    else:
        _preflight()
        got = _process(rid, name, rec, token)
    rec.update(got, state="running", token=token, started_at=now_iso(), started_ts=time.time(),
               exit=None, ended_at=None, runs=int(rec.get("runs") or 0) + 1)


def _begin(rid, name, change):
    """`change(runs, seen)` makes the record of a start with `_spawn` (or None: nothing to start). -> the record, or None. The caller holds
    the start lock. `seen(rec)`: `reqbg_proc.look`; store on, from a look at the processes before the transaction."""
    from . import reqbg_proc
    if not store.on():
        return store.update_bg(rid, lambda runs: change(runs, reqbg_proc.look))
    _preflight()
    t, was = reqbg_proc.table(), {}

    def claim(runs):
        was.update(rec=dict(runs[name]) if isinstance(runs.get(name), dict) else None)
        return change(runs, lambda rec: None if t is None else reqbg_proc.look(rec, t))
    rec = store.update_bg(rid, claim)
    if rec is None:
        return None

    def put(write):
        def own(runs):
            if runs[name].get("token") == rec["token"]:          # else a stop and a new start came in between
                write(runs)
        store.update_bg(rid, own)
    try:
        got = _process(rid, name, rec, rec["token"])
    except BaseException as e:           # nothing runs: the record as it was; a new one is a run that ended at once
        end = {"state": "ended", "exit": 127, "ended_at": now_iso(), "why": f"it could not be started: {type(e).__name__}"}
        put(lambda runs: runs.update({name: was["rec"] or dict(runs[name], **end)}))
        raise
    put(lambda runs: pid_seen(runs[name], **got))
    pid_seen(rec, **got)
    return rec


def _settled(rid, name):
    """The record of a run that is being started has no pid yet: wait until its start is over."""
    rec = store.read_bg(rid).get(name) or {}
    if store.on() and rec.get("state") in LIVE and rec.get("pid") is None:
        from . import resources
        with resources.lock():
            pass


def start(ref, name, argv, cwd=None):
    """`req bg start`. -> the record."""
    from . import reqbg_proc, resources
    rid = store.resolve_req(ref)
    r = store.read_req(rid)
    who = gate_start(rid, r)
    _refuse_stopped()
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise OrchestratorError(f"refused: --name {name!r}: 1-40 letters, digits, '.', '_', '-'")
    argv = [a for a in argv or [] if isinstance(a, str)]
    if not argv:
        raise OrchestratorError("refused: no command: `req bg start REQ-N --name NAME -- ARGV...`")
    cwd = os.path.realpath(os.path.expanduser(cwd or os.getcwd()))
    if not os.path.isdir(cwd):
        raise OrchestratorError(f"refused: --cwd {cwd} is not a folder")
    d = out_dir(rid, name)
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    env = reqbg_proc.run_env(dict(os.environ))

    def change(runs, look):
        old = runs.get(name)
        if isinstance(old, dict) and old.get("state") in LIVE and look(old) != "gone":
            raise OrchestratorError(f"refused: run {name} of {rid} is {old.get('state')} (pid {old.get('pid')}); "
                                    f"stop it first: `ccbridge req bg stop {rid} --name {name} --why ...`")
        rec = dict(old) if isinstance(old, dict) else {}
        rec.update(name=name, argv=argv, cwd=cwd, env=env, out=str(d / "out.log"), err=str(d / "err.log"), by=who,
                   why="")
        _spawn(rid, name, rec)
        event(rec, "start", who)
        runs[name] = rec
        return dict(rec)
    with resources.lock():               # as `_resume`
        _refuse_stopped()
        rec = _begin(rid, name, change)
    after(rid, name, "start", who, " ".join(argv)[:120], actor="eureka")
    return rec


def _names(rid, runs, name):
    if name is not None:
        if name not in runs:
            raise LookupError(f"{rid} has no background run {name!r}")
        return [name]
    if not runs:
        raise LookupError(f"{rid} has no background run")
    return sorted(runs)


def control(ref, what, name=None, why="", ve_words="", by=None, actor=None, shown=None):
    """`req bg pause|resume|stop`; without `name` every run of the REQ. `by` / `actor` given: Stop all's own call
    (no caller gate); `shown`: who the lines name instead of `by` (a pause). -> [(name, result text)]."""
    from . import reqbg_proc
    if what not in ("pause", "resume", "stop"):
        raise ValueError(what)
    rid = store.resolve_req(ref)
    r = store.read_req(rid)
    if by is None:
        if len(" ".join(str(why or "").split())) < 8:
            raise OrchestratorError("refused: --why needs a reason (at least 8 characters)")
        by, actor = gate_control(rid, r, what)
        if what == "resume":
            _refuse_stopped()
    out = []
    every = name is None
    for name in _names(rid, store.read_bg(rid), name):
        if what == "resume":
            try:
                out.append((name, _resume(rid, name, by, why, ve_words, shown)))
            except OrchestratorError as e:
                if not every:            # one named run: its refusal is the answer
                    raise
                out.append((name, f"not resumed: {e}"))     # every run: a stopped / ended one stays as it is
            continue
        final = "paused" if what == "pause" else "stopped"
        _settled(rid, name)

        def mark(runs, name=name):
            rec = runs.get(name) or {}
            st = rec.get("state")
            if st in LIVE:
                rec["state"] = "pausing" if what == "pause" else "stopping"
                return st, rec.get("token")
            from .pause import HOLD_BY
            if what == "pause" and st == "paused" and by != HOLD_BY and (rec.get("events") or [{}])[-1].get("by") == HOLD_BY:
                rec["why"] = why        # an open app's hold paused it, now its owner does: not resumed after the app
                event(rec, what, by, why, ve_words)
            # stop makes a paused run (or one Stop all stopped) final; anything else is left as it is
            stoppable = st == "paused" or (st == "stopped" and rec.get("stopped_by") == STOPALL)
            return (st, rec.get("token")) if what == "stop" and stoppable and by != STOPALL else None
        got = store.update_bg(rid, mark)
        if got is None:
            out.append((name, f"already {store.read_bg(rid)[name].get('state')}"))
            continue
        was, token = got
        marked = ("pausing" if what == "pause" else "stopping") if was in LIVE else was
        rec = store.read_bg(rid)[name]
        signalled = False
        if was in LIVE:
            try:
                signalled = reqbg_proc.stop_tree(rec)
            except Exception as e:  # noqa: BLE001 - could not look / stop: the record goes back as it was
                store.update_bg(rid, lambda runs, n=name, w=was, m=marked, k=token: runs[n].update(state=w)
                                if runs[n].get("state") == m and runs[n].get("token") == k else None)
                raise OrchestratorError(f"{rid} run {name}: {type(e).__name__}: {e}"[:300])

        def done(runs, name=name, final=final, token=token, marked=marked):
            rec = runs[name]
            if rec.get("token") != token or rec.get("state") != marked:
                return rec.get("state")      # P7: resumed / started again meanwhile: that start's record stands
            rec.update(state=final, why=why, stopped_at=now_iso(), stopped_by=STOPALL if by == STOPALL else None)
            event(rec, what if by != STOPALL else "stopall", shown or by, why, ve_words)
        other = store.update_bg(rid, done)
        if other is not None:
            out.append((name, f"not {final}: " + ("it was started again meanwhile" if other == "running" else
                                                   f"another call made it {other} meanwhile")))
            continue
        after(rid, name, what, shown or by, why, ve_words, actor)
        out.append((name, final + ("" if signalled or was not in LIVE else " (its process was gone already)")))
    return out


def _resume(rid, name, by, why, ve_words, shown=None):
    from . import resources

    def change(runs, look):
        rec = runs[name]
        st = rec.get("state")
        if st == "stopped" and rec.get("stopped_by") != STOPALL:
            raise OrchestratorError(f"refused: run {name} of {rid} was stopped for good ({rec.get('why')}); "
                                    "a stopped run is never resumed: Eureka starts a new one")
        if st in LIVE and look(rec) != "gone":
            return None
        if st == "ended":
            raise OrchestratorError(f"refused: run {name} of {rid} ended (exit {rec.get('exit')}); Eureka starts it "
                                    "again with `req bg start` if it should")
        if not os.path.isdir(rec.get("cwd") or ""):
            raise OrchestratorError(f"refused: run {name}'s folder is gone: {rec.get('cwd')}")
        _spawn(rid, name, rec)
        rec.update(why=why, stopped_by=None)
        event(rec, "restart" if by == RESTARTALL else "resume", shown or by, why, ve_words, pid=rec["pid"])
        return dict(rec)
    with resources.lock():               # the start lock: `pause on` finds the record, or this finds the pause
        _refuse_stopped()
        rec = _begin(rid, name, change)
    if rec is None:
        return "already running"
    after(rid, name, "resume", shown or by, why, ve_words)
    return f"running (pid {rec['pid']})"


def state_of(rec, t):
    """The state `list` shows: the record's, "gone" when recorded live but its pid + start time are not there,
    "could not look" when ps failed, or (store on) while its start is on its way: no pid yet, for `STARTING_S` at most."""
    from . import reqbg_proc
    st = rec.get("state")
    if st in LIVE:
        if store.on() and rec.get("pid") is None and 0 <= time.time() - float(rec.get("started_ts") or 0) < STARTING_S:
            return "could not look"
        seen = reqbg_proc.look(rec, t)
        return "could not look" if seen is None else st if seen == "running" else "gone"
    return f"ended exit {rec.get('exit')}" if st == "ended" else str(st)


def listing(ref=None):
    """[{req, name, state, pid, since, out, err, argv}] of one REQ's runs, or every REQ's."""
    from . import reqbg_proc
    t, out = reqbg_proc.table(), []
    with watch_round.one() if store.on() else contextlib.nullcontext():         # one question for all REQs
        rids = [store.resolve_req(ref)] if ref else [r["id"] for r in store.all_reqs(dirs_only=True)]
        found = [(rid, sorted(store.read_bg(rid).items())) for rid in rids]
    for rid, runs in found:
        for name, rec in runs:
            if not isinstance(rec, dict):
                continue
            since = rec.get("ended_at") or rec.get("stopped_at") if rec.get("state") not in LIVE else None
            out.append({"req": rid, "name": name, "state": state_of(rec, t), "pid": rec.get("pid"),
                        "since": since or rec.get("started_at"), "out": rec.get("out"), "err": rec.get("err"),
                        "argv": rec.get("argv")})
    return out


# --- watch / tick lines -----------------------------------------------------------------------------------------------
def lines(rid, now=None):
    """{"req:bg:<name>:<seq>": line} of each run's last change when fresh (`EVENT_FRESH`): one line per change; a
    start gives none (the Eureka started it itself)."""
    now = time.time() if now is None else now
    out = {}
    for name, rec in sorted(store.read_bg(rid).items()):
        ev = (rec.get("events") or [None])[-1] if isinstance(rec, dict) else None
        if not isinstance(ev, dict) or ev.get("what") == "start" or now - float(ev.get("ts") or 0) > EVENT_FRESH:
            continue
        if ev.get("what") == "ended":
            text = f"{rid}: req_bg: run {name} ended exit {ev.get('exit')} after {duration(ev.get('dur'))}"
        else:
            verb = {"pause": "paused", "resume": "resumed", "stop": "stopped for good", "stopall": "stopped",
                    "restart": "started again"}.get(ev.get("what"), ev.get("what"))
            text = f"{rid}: req_bg: run {name} {verb} by {ev.get('by')}" + (
                f": {ev.get('why')}" if ev.get("why") else "") + (
                f" (Ve: \"{ev.get('ve_words')}\")" if ev.get("ve_words") else "")
        text = " ".join(f"{text}; `ccbridge req bg list {rid}`".split())
        out[f"req:bg:{name}:{ev.get('seq')}"] = text if len(text) <= LINE_MAX else text[:LINE_MAX - 3] + "..."
    return out
