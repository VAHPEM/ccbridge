# -*- coding: utf-8 -*-
"""CLI: `pause on [--ve-words W] [--dry-run] | off [--dry-run] | status | wait [--max-min N]` (`pause`) and `doctor`'s row. `on` / `off` are the
orchestrator's (refused inside a worker: a worker must not lift Ve's pause); `status` and `wait` are open. Exit 1 when something
failed (each error listed)."""
import argparse
import math
import sys
import time

from . import config, orch_base, orchestrator, pause, pause_ollama

_sleep = time.sleep


def add_parsers(sub):
    p = sub.add_parser("pause", help="pause all work, also over a restart: jobs, merge runs and background runs stop, "
                       "nothing new starts until `pause off`, which starts them again (panes, board and VMs stay)")
    s = p.add_subparsers(dest="what", required=True, metavar="on | off | status | wait")
    q = s.add_parser("on", help="stop what runs now, queue every new task start")
    q.add_argument("--ve-words", default=None, metavar="W", help="Ve's words that asked for it")
    q.add_argument("--dry-run", action="store_true", help="print what it would stop; change nothing")
    q = s.add_parser("off", help="continue: start again what the pause stopped, then what was queued")
    q.add_argument("--dry-run", action="store_true", help="print what it would start; change nothing")
    q = s.add_parser("wait", help="return at once when nothing holds work, else wait until the hold is over (a worker's "
                     "script calls it between two items); exit 3 after --max-min")
    q.add_argument("--max-min", type=_minutes, default=None, metavar="N", help="give up after N minutes (exit 3)")
    s.add_parser("status", help="paused, held by an open app (config pause_apps) or free; what `off` brings back")
    p.set_defaults(fn=cmd_pause)


def running_holders():
    """{job: its resources} of the live jobs that hold one now ({} on a failure: the line is still right; None: the store does not answer)."""
    try:
        from . import resources
        jobs_ = {}
        for res, js in resources.holders().items():
            for j, _ in js:
                jobs_.setdefault(j.id, set()).add(res)
        return jobs_
    except orch_base.OperationFailed:
        return None
    except Exception:  # noqa: BLE001 - a hold's line never breaks for its count
        return {}


def count_text():
    """'1 running job that holds gpu goes on' for the running jobs that hold a resource; '' when none."""
    held = running_holders()
    if held is None:
        return "which jobs go on is not known: the store does not answer"
    if not held:
        return ""
    res = ", ".join(sorted(set().union(*held.values())))
    n = len(held)
    return f"{n} running job{'s' if n > 1 else ''} that {'hold' if n > 1 else 'holds'} {res} go{'' if n > 1 else 'es'} on"


def line_with_count():
    """`pause.line` plus the count, for a human (board, pause status); None: free."""
    msg = pause.line()
    if msg:
        extra = count_text()
        return f"{msg}; {extra}" if extra else msg
    return None


BLIND_S = 60.0                                  # no hold known and no way to look: this long, then the script goes on


def _look():
    """-> (the hold's line or None, could not look). Stop all counts like a pause. A failed write or config falls back
    to `pause.peek` (reads only); an unreadable `ps` with nothing recorded is "could not look", never "free"; so is an unreadable
    record of the pause (the second is the reason then)."""
    cfg = None
    try:
        cfg = config.load()
        from . import stopall
        msg = stopall.line()
        if not msg and (broken := pause.read().get("broken")):
            return None, broken                 # holds every start (`pause.line`); this only answers who waits
        msg = msg or pause.line(cfg)
        return msg, bool(not msg and pause.apps(cfg) and pause._last["comms"] is None)
    except (Exception, SystemExit):  # noqa: BLE001 - one failed look never ends a wait
        try:
            if broken := pause.read().get("broken"):
                return None, broken
            msg = pause.peek(cfg)
        except (Exception, SystemExit):  # noqa: BLE001
            msg = None
        return msg, not msg


def wait(max_min=None, out=None):
    """-> 0 free / the hold is over, 3 gave up after `max_min` minutes. Never 1: when it cannot look, it goes on waiting
    once a hold was seen, else it says so on stderr and returns 0 after `BLIND_S` (the script's work comes first)."""
    out = out or sys.stdout
    t0, said, seen, blind_t, warned = pause._mono(), False, False, None, False
    while True:
        msg, blind = _look()
        now = pause._mono()
        if msg and not said:
            print(msg, file=out, flush=True)
            said = True
        seen = seen or bool(msg)
        if not msg and not (blind and seen):
            if not blind:
                return 0
            if not warned:
                why = blind if isinstance(blind, str) else "could not look at the running apps"
                print(f"pause wait: {why}; trying again for 1 minute", file=sys.stderr, flush=True)
                warned = True
            blind_t = now if blind_t is None else blind_t
            if now - blind_t >= BLIND_S:
                return 0
        elif msg:
            blind_t = None
        if max_min is not None and now - t0 >= max_min * 60.0:
            return 3
        _sleep(pause.LOOK_S if max_min is None else max(0.0, min(pause.LOOK_S, max_min * 60.0 - (now - t0))))


def _minutes(v):
    try:
        x = float(v)
    except ValueError:
        x = float("nan")
    if not math.isfinite(x) or x < 0:
        raise argparse.ArgumentTypeError(f"{v!r}: a finite number of minutes, 0 or more")
    return x


def _more():
    t = count_text()
    return f"; {t}" if t else ""


def _status_lines(st):
    out = [st["held"] and (st["held"] + _more()) or "free: new work may start"]
    if st["words"]:
        out.append(f"Ve's words: {st['words']}")
    app = st["app"]
    if app:
        out.append(f"{app['name']}: " + ("open" if app["open"] else f"closed; new work from {str(app['until'])[11:16]}"))
    return out + [_failed_line(n, x, st) or f"starts again: {n}" for n, x in _listed(st)]


def _listed(st):
    s = st["stopped"]
    return [(x["name"], x) for x in s["jobs"] + s["bg"]] + [(f"merge queue {x['name']}", x) for x in s["merge"]]


def _failed_line(name, x, st):
    """An entry whose last start failed: its reason and the next try, never a promise; else None."""
    if not x.get("why"):
        return None
    if st["held"]:
        when = "tried again when new work may start"
    elif not x.get("next"):
        when = "not tried again by itself"
    else:
        when = f"tried again about {max(x['next'], pause._iso(pause._now()))[11:16]}"
    return f"{name}: not started yet: {x['why']}; {when}"


def _models(text):
    try:
        return pause_ollama.lines(config.load(), text)
    except (Exception, SystemExit) as e:  # noqa: BLE001 - the pause itself is shown without it
        return [f"the loaded Ollama models are not known: {type(e).__name__}"]


def _models_text(st):
    if (st["app"] or {}).get("open"):
        return "unloaded once it is idle: the Ollama model"
    if st["held"]:                              # the quiet time after an app, or a pause by hand
        return "not asked to unload now (only when a pause begins and while an app of pause_apps is open): the Ollama model"
    return "a pause or an open app of pause_apps would unload the Ollama model"


def cmd_pause(args):
    if args.what == "wait":
        return wait(args.max_min)
    if args.what == "status":
        st = pause.status()
        print("\n".join(_status_lines(st) + _models(_models_text(st))))
        return 0
    orchestrator.refuse_inside_worker()
    if args.what == "on":
        res = pause.pause("cli", words=args.ve_words, dry_run=args.dry_run)
        c = res["counts"]
        lines = [f"{'would stop' if args.dry_run else 'stopped'}: {c['jobs']} job(s), {c['merge']} merge batch(es), "
                 f"{c['bg']} background run(s)"]
        lines += _models("would unload: the Ollama model") if args.dry_run and not res["pause"]["paused"] else []
    else:
        res = pause.resume("cli", dry_run=args.dry_run)
        lines = [f"{'would start' if args.dry_run else 'started'} {x}" for x in res["started"]]
        lines += [f"running already: {x}" for x in res.get("running", [])]
        left = [] if args.dry_run else _listed(res["pause"])
        lines += [_failed_line(n, x, res["pause"]) or f"waiting: {n}" for n, x in left]
        told = [f"{n}: {x['why']}" for n, x in left if x.get("why")]        # its line has the reason already
    lines += [res["note"]] if res.get("note") else []
    lines += [f"error: {e}" for e in res["errors"] if args.what == "on" or e not in told]
    if not args.dry_run:
        lines += [res["pause"]["held"] or "free: new work may start"]
    print("\n".join(lines) or "nothing to start")
    return 1 if res["errors"] else 0


def doctor_row(row):
    """One row: paused / held by an open app / free."""
    try:
        st = pause.status()
        n = sum(len(v) for v in st["stopped"].values())
        row("INFO" if st["held"] or n else "OK", "pause", (st["held"] or "free") + (f"; {n} stopped item(s) to start "
                                                                                "again" if n else ""))
    except Exception as e:  # noqa: BLE001 - a doctor row never breaks doctor
        row("WARN", "pause", f"could not tell: {e}")
