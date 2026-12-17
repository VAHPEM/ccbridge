# -*- coding: utf-8 -*-
"""CLI: `pause on [--ve-words W] [--dry-run] | off [--dry-run] | status` (`pause`) and `doctor`'s row. `on` / `off` are the
orchestrator's (refused inside a worker: a worker must not lift Ve's pause); `status` is open. Exit 1 when something
failed (each error listed)."""
from . import orchestrator, pause


def add_parsers(sub):
    p = sub.add_parser("pause", help="pause all work, also over a restart: jobs, merge runs and background runs stop, "
                       "nothing new starts until `pause off`, which starts them again (panes, board and VMs stay)")
    s = p.add_subparsers(dest="what", required=True, metavar="on | off | status")
    q = s.add_parser("on", help="stop what runs now, queue every new task start")
    q.add_argument("--ve-words", default=None, metavar="W", help="Ve's words that asked for it")
    q.add_argument("--dry-run", action="store_true", help="print what it would stop; change nothing")
    q = s.add_parser("off", help="continue: start again what the pause stopped, then what was queued")
    q.add_argument("--dry-run", action="store_true", help="print what it would start; change nothing")
    s.add_parser("status", help="paused, held by an open app (config pause_apps) or free; what `off` brings back")
    p.set_defaults(fn=cmd_pause)


def _status_lines(st):
    out = [st["held"] or "free: new work may start"]
    if st["words"]:
        out.append(f"Ve's words: {st['words']}")
    app = st["app"]
    if app:
        out.append(f"{app['name']}: " + ("open" if app["open"] else f"closed; new work from {str(app['until'])[11:16]}"))
    s = st["stopped"]
    return out + [f"starts again: {n}" for n in [x["name"] for x in s["jobs"] + s["bg"]]
                  + [f"merge queue {x['name']}" for x in s["merge"]]]


def cmd_pause(args):
    if args.what == "status":
        print("\n".join(_status_lines(pause.status())))
        return 0
    orchestrator.refuse_inside_worker()
    if args.what == "on":
        res = pause.pause("cli", words=args.ve_words, dry_run=args.dry_run)
        c = res["counts"]
        lines = [f"{'would stop' if args.dry_run else 'stopped'}: {c['jobs']} job(s), {c['merge']} merge batch(es), "
                 f"{c['bg']} background run(s)"]
    else:
        res = pause.resume("cli", dry_run=args.dry_run)
        lines = [f"{'would start' if args.dry_run else 'started'} {x}" for x in res["started"]]
        lines += [f"running already: {x}" for x in res.get("running", [])]
        lines += [f"waiting: {x}" for x in res["waiting"]]
    lines += [res["note"]] if res.get("note") else []
    lines += [f"error: {e}" for e in res["errors"]]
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
