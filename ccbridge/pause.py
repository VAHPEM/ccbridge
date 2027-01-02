# -*- coding: utf-8 -*-
"""`ccbridge pause` and the hold while an app of config `pause_apps` is open (prior art: BOINC's `<exclusive_app>`).

- **State** `<home>/pause.json` (config `store` on: the document `<person>/pause`, `store_brake`; 0600; atomic writes under `pause.lock`; this module is its one writer) {"paused", "since",
  "since_ts", "by", "words", "seq", "on_seq" (the `seq` that began this pause), "stopped": {kind: [entry]},
  "owed", "app"}. An entry: {"item" (`stopall_parts`' own), "name", "n" (the `seq` that listed it), "why" / "next_ts"
  after a start that failed}. Kinds: `KINDS` (what `pause`
  stopped) and "runs" (REQ background runs the app hold paused). "owed": a hold began, so what it queued is started
  without an orchestrator (`pause_step`). "app": {"name", "path", "open", "since_ts", "open_ts" (opened, also
  again in the quiet time), "seen_ts" (last seen open)}.
- **`line()`** = why nothing new starts (None: free). Every start path asks it (docs/ARCHITECTURE.md "Pause" lists them):
  a task is queued with it (`orch_tasks._new_task_job`), a bare job / `req bg` start refused (`refuse`), no merge batch
  (`no_merge`, `stopall.cutting`), recover and the token audit wait. Panes, the board and VMs are never touched.
- **`pause(by)`**: the state first, under the start lock (a start past its check has its meta: it is seen), what runs is
  listed, then stopped through `stopall_parts.stop_everything`; all of it under `pause-on.lock`, so a Continue, a Restart
  all or a second pause waits until everything is stopped (a "bg" item is noted `stopping` until then, for a pause that
  is cut off). **`resume(by)`**: the state cleared, then `pause_back`.
  A record that cannot be read counts as paused (`broken`): `update` refuses, only `resume` moves it aside (`_reset`).
- **The app**: the executable's path of each process (`ps` for the pids, /proc for the path; NEVER the arguments: a game's hold login tokens),
  at most every `LOOK_S` per process. A failed `ps` keeps what the last look said. Standard library only."""
import os
import subprocess
import sys
import time

from . import brake_people, config, pause_list, procenv, store_door_switch, tasks, watch_round

NAME, LOCK, ON = "pause.json", "pause.lock", "pause-on.lock"
KINDS = pause_list.KINDS
ALL = KINDS + ("runs",)
LOOK_S, QUIET_MIN, RETRY_S = 10.0, 10, 300.0    # s between two `ps`; config pause_app_quiet_min; a failed start again
PS = ["/bin/ps", "-axo", "pid=,comm="]
HOLD_BY = "ccbridge (an app of pause_apps is open)"      # who paused / resumed a REQ run, in its record
WHY, SHOWN = "paused by hand; it starts again when the pause ends", "the pause"      # a REQ run's record: why, by whom
_now, _mono = time.time, time.monotonic
_last = {"t": None, "at": 0.0, "comms": None}   # this process's last look


# --- the state file ---------------------------------------------------------------------------------------------------
def path():
    return config.home() / NAME


def read(strict=""):
    """The state, well-formed (a missing file: free; one that cannot be read: paused, "broken" says why). Never writes, never raises. Config `store` on: the
    document `<person>/pause`; a server that is away is no "free": "down" says so (`strict`: raises, "`strict` needs the store"), the rest is what this home knows."""
    if tasks.on():
        from . import store_brake
        return store_brake.view(SPEC, strict)
    try:
        d = watch_round.load(path())
        why = None if isinstance(d, dict) else "no record in it"
    except FileNotFoundError:
        d, why = {}, None
    except Exception as e:  # noqa: BLE001 - there, and nobody can say what it holds
        d, why = {}, type(e).__name__
    return dict(_shape(d), **({"paused": True, "broken": f"{path()} cannot be read ({why})"} if why else {}))


def _shape(d):
    d = d if isinstance(d, dict) else {}
    st = d.get("stopped") if isinstance(d.get("stopped"), dict) else {}
    d["stopped"] = {k: [e for e in (st.get(k) if isinstance(st.get(k), list) else [])
                        if isinstance(e, dict) and isinstance(e.get("item"), dict)] for k in ALL}
    d["paused"] = d.get("paused") is True
    d["seq"] = d["seq"] if isinstance(d.get("seq"), int) else 0
    app = d.get("app")
    d["app"] = app if isinstance(app, dict) and isinstance(app.get("seen_ts"), (int, float)) else None
    return d


SPEC = ("pause", _shape, lambda e: e["item"])            # `store_brake`


def update(fn, late=False):
    """`late` (store on): what `fn` notes was done already, a stop or a start; without the server it waits in a file (`store_brake`)."""
    from . import stopall
    from .stopall_bg import write_private                # 0600: background work's argv / cwd / env
    with stopall._flock(LOCK):
        if tasks.on():
            from . import store_brake
            return store_brake.update(SPEC, fn, late)
        d = read()
        if d.get("broken"):                     # never written over: it may name stopped work
            from .orch_base import OrchestratorError
            raise OrchestratorError(_paused(d))
        fn(d)
        write_private(path(), d)
        return d


def _reset():
    """The unreadable record goes aside, an empty one that owes the queue its start comes. -> what to say."""
    from . import stopall, store_brake
    from .stopall_bg import write_private
    with stopall._flock(LOCK):
        if not read().get("broken"):
            return None
        said = store_brake._aside(path())
        write_private(path(), dict(_shape({}), owed=True))
    return said


def _iso(ts):
    from . import stopall
    return stopall._iso(ts) if isinstance(ts, (int, float)) else None


def _hhmm(ts):
    return time.strftime("%H:%M", time.localtime(ts)) if isinstance(ts, (int, float)) else "?"


def _log(cfg, text, level="info"):
    from . import stopall
    stopall._log(cfg, text, level)


# --- the app ------------------------------------------------------------------------------------------------------------
def apps(cfg):
    """Config `pause_apps`, the usable entries: {"name", "path"} with an absolute path (an empty one fits everything)."""
    got = cfg.get("pause_apps")
    return [a for a in (got if isinstance(got, list) else []) if isinstance(a, dict) and isinstance(a.get("path"), str)
            and a["path"].startswith("/") and len(a["path"]) > 1]


def _quiet_s(cfg):
    try:
        return max(0.0, float(cfg.get("pause_app_quiet_min", QUIET_MIN))) * 60.0
    except (TypeError, ValueError):
        return QUIET_MIN * 60.0


def _ps():
    """The executable's path of every process (its short name where /proc does not tell), or None: could not look."""
    try:
        r = subprocess.run(brake_people.ps(PS), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    rows = [ln.split(None, 1) for ln in r.stdout.decode("utf-8", "replace").splitlines()]
    return ([procenv.link(x[0], "exe") or x[1].strip() for x in rows if len(x) == 2] or None) if r.returncode == 0 else None


def _open(mine, comms):
    """The first app of `mine` that is open; its path may lead there through a link."""
    return next((a for a in mine for p in (a["path"], os.path.realpath(a["path"]) + "/" * a["path"].endswith("/"))
                 if any(c.startswith(p) for c in comms or [])), None)


def _look():
    t = _mono()
    if _last["t"] is None or t - _last["t"] >= LOOK_S:
        _last.update(t=t, at=_now(), comms=_ps())
    return _last["comms"]


def _until(app, cfg):
    """When the hold of a closed app ends."""
    return float(app["seen_ts"]) + _quiet_s(cfg)


def _clock_back(d):
    """A "last seen" later than now (the clock was set back): now, written once, so the quiet time runs from here."""
    if d["app"] and d["app"]["seen_ts"] > _now():
        d["app"]["seen_ts"] = _now()


def app_hold(cfg=None):
    """Look, write down what changed. -> the app's record while it holds new work, else None."""
    cfg = config.load() if cfg is None else cfg
    mine, known = apps(cfg), read()
    cur = known["app"]
    if not mine and cur is None or known.get("down") or known.get("broken"):      # `line` holds by itself, nothing can be written
        return None
    if cur and cur["seen_ts"] > _now():
        cur = update(_clock_back)["app"]
    comms = _look() if mine else []
    if comms is None:                           # could not look: what the last look said, never "closed"
        return cur if cur and (cur.get("open") or _now() < _until(cur, cfg)) else None
    hit = _open(mine, comms)
    if cur is None and hit is None:
        return None
    if cur and not hit and not cur.get("open") and mine and _now() < _until(cur, cfg):
        return cur                              # closed, still quiet time: nothing to write
    at = min(float(_last["at"]), _now()) if mine else _now()
    if cur and mine and cur.get("open") and cur["seen_ts"] >= at:
        return cur                              # seen open after (or at) this process's look: nothing newer to say
    said = []

    def change(d):
        a, t = d["app"], _now()
        if a and not hit and a.get("open") and mine and a["seen_ts"] >= at:
            return                              # another process saw it open since
        if hit:
            if not a or (not a.get("open") and t >= _until(a, cfg)):
                name = str(hit.get("name") or hit["path"].rstrip("/").rsplit("/", 1)[-1])
                a = {"name": name[:80], "path": hit["path"], "since_ts": t}
                d["owed"] = True
                said.append(f"{a['name']} is open: new jobs, merges and background runs wait until it has been closed "
                            f"for {_quiet_s(cfg) / 60:g} min")
            if a.get("path") != hit["path"]:    # another app of the list now holds
                a = dict(a, name=str(hit.get("name") or hit["path"])[:80], path=hit["path"])
            d["app"] = dict(a, open=True, seen_ts=at, open_ts=a.get("open_ts", a.get("since_ts")) if a.get("open") else t)
        elif a:
            a["open"] = False
            if not mine or t >= _until(a, cfg):
                d["app"] = None
                said.append(f"{a.get('name')} is closed: the work that waited for it may start again")
    d = update(change)
    for text in said:
        _log(cfg, text)
    return d["app"]


# --- what every start path asks ---------------------------------------------------------------------------------------
def line(cfg=None):
    """The one line why nothing new starts, the same text for a whole pause / hold; None: free."""
    cfg = config.load() if cfg is None else cfg
    try:
        app = app_hold(cfg)                     # also under a pause by hand: "last seen open" stays true
    except Exception as e:  # noqa: BLE001 - store on: it went away before the note was saved; a worker may look, never write
        from .store import StoreError, orch_base
        if not (tasks.on() and isinstance(e, orch_base.OrchestratorError)):
            raise
        return _down(e) if isinstance(e, StoreError) else peek(cfg)
    d = read()
    if d["paused"]:
        return _paused(d)
    if d.get("down"):
        return _down(d["down"])
    return _app_text(app, cfg) if app else None


def _paused(d):
    if d.get("broken"):
        return f"ccbridge is paused: {d['broken']}, so nothing new starts; `ccbridge pause off` moves it aside and continues"
    return f"ccbridge is paused since {_hhmm(d.get('since_ts'))} (by {d.get('by') or '?'}): nothing new starts; `ccbridge pause off` continues"


def _down(why):                                 # no answer is never "free"
    return f"held, nothing new starts: {why}"


def _app_text(app, cfg):
    return (f"paused since {_hhmm(app.get('since_ts'))} for {app.get('name')}: new work starts by itself once it "
            f"has been closed for {_quiet_s(cfg) / 60:g} min")


def peek(cfg=None):
    """`line` that writes nothing (`pause wait` when a write or the config failed; `cfg` None: config unreadable): the
    pause, else an app open now by a look (or recorded open / in its quiet time), else None. Never raises on files."""
    d, cfg0 = read(), cfg or {}
    if d["paused"]:
        return _paused(d)
    if d.get("down"):
        return _down(d["down"])
    app, comms = d["app"], (_look() if cfg and apps(cfg) else None)
    hit = _open(apps(cfg), comms) if cfg else None
    if hit:
        return _app_text(app or {"name": hit.get("name") or hit["path"], "since_ts": _now()}, cfg0)
    if app and (comms is None and app.get("open") or _now() < _until(app, cfg0)):
        return _app_text(app, cfg0)
    return None


def refuse():
    msg = line()
    if msg:
        from . import store_brake
        raise store_brake.refusal(msg, False)


def cut_by():
    """What cut a batch (the runner's event line): "Stop all", "a pause", else "stopped" (it was over by now)."""
    from . import corehome, stopall
    d = stopall.read()                          # a store that is away holds starts back: that is nobody's Stop all
    return "a brake of all in it" if corehome.is_core() else "Stop all" if stopall.stopped() and (d["state"] in stopall.LOCKED or not d.get("down")) else "a pause" if read()["paused"] else "stopped"


def no_merge():
    """The merge runner's question: stopped by Stop all, paused or held (with more people: all of them): no batch starts."""
    from . import stopall
    return brake_people.all_held() if brake_people.several() else stopall.stopped() or line() is not None


def status():
    """The contract with the board (docs/ARCHITECTURE.md "Pause"); never raises for a missing / broken state."""
    try:
        cfg = config.load()
        held, d = line(cfg), read()
        app = d["app"] and {"name": d["app"].get("name"), "open": bool(d["app"].get("open")),
                            "until": None if d["app"].get("open") else _iso(_until(d["app"], cfg))}
    except (Exception, SystemExit) as e:  # noqa: BLE001 - a broken config: the state itself is still shown
        print(f"pause: {type(e).__name__}: {e}", file=sys.stderr)
        d, app = read(), None
        held = _paused(d) if d["paused"] else None
    st = d["stopped"]

    def failed(e):                              # its last start failed; `next` None: nothing tries it by itself
        nxt = None if e.get("starting") else _iso(e.get("next_ts"))
        return {"why": str(e["why"]), "next": nxt} if e.get("why") else {}
    return {"paused": d["paused"], "since": d.get("since") if d["paused"] else None,
            "by": d.get("by") if d["paused"] else None, "words": d.get("words") if d["paused"] else None,
            "stopped": {"jobs": [{"job": e["item"].get("job"), "task": e["item"].get("task"), "name": e.get("name"),
                                  **failed(e)} for e in st["jobs"]],
                        "merge": [{"repo": e["item"].get("repo"), "name": e.get("name"), **failed(e)} for e in st["merge"]],
                        "bg": [{"name": e.get("name"), **failed(e)} for e in st["bg"]]},
            "app": app, "held": held}


def board_view(cfg=None):
    """What `mark` needs, read once per board: (held, {jobs a pause stopped that start again by themselves})."""
    try:
        return line(cfg) is not None, {e["item"].get("job") for e in read()["stopped"]["jobs"] if not e.get("why")}
    except Exception:  # noqa: BLE001 - the board shows the rest
        return False, set()


def stops(job_id, job_status=None, view=None):
    """This job starts again by itself (the board's `needs_of` asks nobody to): a pause stopped it, or a restart lost it
    while new work is held. `view`: `board_view()`, read once per board."""
    held, stopped = board_view() if view is None else view
    return job_id in stopped or (held and job_status == "lost")


def mark(v, view):
    """A task the pause stopped (or a restart lost while held) is `paused` on the board, nobody is asked to continue it;
    a queued one waits for the pause, not for a free slot."""
    if v["status"] == "needs_orchestrator" and stops(v["job"], v["job_status"], view):
        v["status"] = "paused"
    elif view[0] and v["status"] == "queued":
        v["waiting"] = v["waiting"] or "paused"


# --- pause by hand ------------------------------------------------------------------------------------------------------
def _ident(x):
    from . import stopall
    return stopall._key(x)


def _key(e):
    return _ident(e["item"])


def _add(d, p, found):
    """List `found` (an item listed before: its new entry, so that a Continue under way does not drop it)."""
    for k in found:
        new = [pause_list.entry(p, k, x, d["seq"]) for x in found[k]]
        keys = {_key(e) for e in new}
        d["stopped"][k] = [e for e in d["stopped"][k] if _key(e) not in keys] + new


def pause(by, words=None, dry_run=False):
    """Everything that starts work waits and what runs stops, until `resume`. -> {"counts", "errors", "pause"} (+ "note")."""
    from . import stopall
    cfg, p = config.load(), stopall._parts()
    if dry_run:
        found, errors = pause_list.find(p, cfg)
        return {"counts": {k: len(found[k]) for k in ("jobs", "merge", "bg")}, "errors": errors, "pause": status()}
    with store_door_switch.brake(), stopall._flock(ON):
        return _pause(p, cfg, by, words)


def _pause(p, cfg, by, words):
    from . import jobbrake, pause_ollama, resources, stopall_items
    was = []
    def on(d):
        was.append(d["paused"])
        if not d["paused"]:
            t = _now()
            d.update(paused=True, since_ts=t, since=_iso(t), by=str(by), words=None, on_seq=d["seq"] + 1)
        d.update(seq=d["seq"] + 1, owed=True, words=str(words)[:500] if words else d.get("words"))
    with resources.lock():                      # no start is between its check and its meta now: every one is seen
        d = update(on, late=True)
    if not was[0]:                              # `pause on` again: a model loaded since is Ve's
        pause_ollama.nudge(cfg, None, d, begin=True)    # a detached process: the loaded models leave the memory
    counts, errors, seen = dict.fromkeys(("jobs", "merge", "bg"), 0), list(d.get("moved") or []), set()
    for _ in range(2):                          # twice: a start that raced the first look
        found, errs = pause_list.find(p, cfg)
        errors += [e for e in errs if e not in errors]
        found = {k: [x for x in v if (k, _ident(x)) not in seen] for k, v in found.items()}
        if not any(found.values()):
            break
        seen |= {(k, _ident(x)) for k, v in found.items() for x in v}
        listing = dict(found, bg=[dict(x, stopping=_now()) for x in found["bg"]])
        update(lambda d, f=listing: _add(d, p, f), late=True)       # listed before it is stopped: the machine may die in between
        got, errs = p.stop_everything(cfg, found={k: [dict(x, why=WHY, by=SHOWN) if x.get("kind") == "reqbg" else x for x in v]
                                                  for k, v in found.items()})
        errors += errs
        ok = {(k, _ident(x)) for k in KINDS for x in got.get(k) or []}
        gone = {(k, _ident(x)) for k, v in found.items() for x in v
                if (k, _ident(x)) not in ok and pause_list.ended(p, k, x, errs)}

        def after(d, g=gone):
            d["stopped"].update({k: [e for e in d["stopped"][k] if (k, _key(e)) not in g] for k in KINDS})
            for e in d["stopped"]["bg"]:
                e["item"].pop("stopping", None)
        update(after, late=True)
        for k in counts:
            counts[k] += sum(1 for kind, _ in ok if kind == k)
    apart = stopall_items.apart(d, read()) or next((e for e in errors if e in jobbrake.NOTES), "")
    errors = [e for e in errors if e not in jobbrake.NOTES]
    if not was[0] or any(counts.values()):
        _log(cfg, f"Pause by {by}: {counts['jobs']} jobs, {counts['merge']} merge batches, {counts['bg']} background runs "
             "stopped; nothing new starts until Continue" + (f"; {len(errors)} error(s)" if errors else ""),
             "warn" if errors else "info")
    note = "; ".join((["paused already"] if was[0] else []) + ([apart] if apart else []))
    return dict({"counts": counts, "errors": errors, "pause": status()}, **({"note": note} if note else {}))


# --- continue -----------------------------------------------------------------------------------------------------------
def listed(d, due=False, kinds=ALL):
    t = _now()                      # a `next_ts` further away than RETRY_S: the clock was set back, so it is due
    return [(k, e) for k in kinds for e in d["stopped"][k]
            if not due or not t < float(e.get("next_ts") or 0) <= t + RETRY_S]


def _label(kind, e):
    return f"{'merge queue ' if kind == 'merge' else ''}{e.get('name')}"


def resume(by, dry_run=False):
    """End the pause by hand, start what it stopped. -> {"started", "waiting", "errors", "running", "pause"} (+ "note");
    `running`: labels of items that needed no start, they run again already."""
    from . import pause_back, pause_step, stopall
    cfg, out = config.load(), {"started": [], "waiting": [], "errors": [], "running": []}
    if dry_run:
        d = read(strict="pause off")            # a broken record: nothing listed, `held` of the status says it
        names = [_label(k, e) for k, e in listed(d, kinds=KINDS)]
        return dict(out, started=names, pause=status(), **({} if d["paused"] or names else {"note": "not paused"}))
    with stopall._flock(ON):                    # a pause under way stops everything first, then it ends
        d = read(strict="pause off")
        aside = _reset() if d.get("broken") else None
        if d["paused"] and not aside:
            update(lambda d: d.update(paused=False, owed=True))
    if not d["paused"] and not listed(d, kinds=KINDS):
        return dict(out, pause=status(), note="not paused")
    out = pause_back.bring_back(cfg, by)
    if d["paused"]:
        _log(cfg, f"Continue by {by}: {len(out['started'])} started, {len(out['waiting'])} waiting"
             + (f", {len(out['running'])} running already" if out["running"] else "")
             + (f"; {len(out['errors'])} error(s)" if out["errors"] else ""), "warn" if out["errors"] else "info")
    pause_step.nudge(cfg)                       # what was queued meanwhile, also without an orchestrator
    return dict(out, pause=status(), **({"note": aside} if aside else {}))


def blocked(cfg):
    from . import stopall
    return stopall.line() or line(cfg)
