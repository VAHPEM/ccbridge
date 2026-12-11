# -*- coding: utf-8 -*-
"""CLI: `stop-all --yes [--dry-run]` and `restart-all [--dry-run]` (`stopall`). Both are the orchestrator's (refused
inside a worker); `stop-all` without `--yes` refuses, nothing stopped. Exit 0, or 1 when something failed (each
error listed)."""
from . import orchestrator, stopall
from .cli_base import UsageError


def add_parsers(sub):
    p = sub.add_parser("stop-all", help="stop every job, Claude Code / Eureka pane, merge batch and started UTM VM at "
                       "once (files and sessions kept; shells run on); nothing starts until `restart-all`")
    p.add_argument("--yes", action="store_true", help="required: yes, stop all")
    p.add_argument("--dry-run", action="store_true", help="print what it would stop; change nothing")
    p.set_defaults(fn=cmd_stop_all)
    p = sub.add_parser("restart-all", help="clear Stop all's lock, start what it stopped, then recorded panes not "
                       "running and jobs a restart lost (one at a time, memory guard only)")
    p.add_argument("--dry-run", action="store_true", help="print what it would start; change nothing")
    p.set_defaults(fn=cmd_restart_all)


def _lines(head, got):
    out = []
    for kind in stopall.KINDS:
        for x in got.get(kind) or []:
            out.append(f"{head} {kind[:-1] if kind != 'merge' else 'merge batch'}: "
                       + (x if isinstance(x, str) else ", ".join(f"{k} {v}" for k, v in x.items() if v is not None)))
    return out


def cmd_stop_all(args):
    orchestrator.refuse_inside_worker()
    if not args.yes:
        raise UsageError("stop-all stops every job, Claude Code / Eureka pane, merge batch and lab VM: add --yes")
    res = stopall.stop_all("cli", dry_run=args.dry_run)
    lines = _lines("would stop" if args.dry_run else "stopped", res["stopped"]) or ["nothing runs"]
    lines += [f"error: {e}" for e in res["errors"]]
    if not args.dry_run:
        lines.append(stopall.line() or "")
    print("\n".join(x for x in lines if x))
    return 1 if res["errors"] else 0


def cmd_restart_all(args):
    orchestrator.refuse_inside_worker()
    res = stopall.restart_all("cli", dry_run=args.dry_run)
    lines = _lines("would start" if args.dry_run else "started", res["started"]) or ["nothing to start"]
    lines += [f"skipped {s['what']}: {s['why']}" for s in res["skipped"]]
    lines += [f"error: {e}" for e in res["errors"]]
    print("\n".join(lines))
    return 1 if res["errors"] else 0
