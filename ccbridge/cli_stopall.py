# -*- coding: utf-8 -*-
"""CLI: `stop-all --yes [--now] [--dry-run]` (safe by default: `stopall_safe`) and `restart-all [--dry-run] [--adopt PLAN ...]` (`stopall`, `orch_handoff`).
Both are the orchestrator's (refused inside a worker); `stop-all` without `--yes` refuses, nothing stopped. Exit 0,
1 when something failed (each error listed), 2 when an `--adopt` plan was refused (not an orphan). A VM look macOS
refused (Automation) is a `warning:` line, never a failure."""
from . import orchestrator, stopall, store_door_switch
from .cli_base import UsageError


def add_parsers(sub):
    p = sub.add_parser("stop-all", help="stop every job, Claude Code / Eureka pane, merge batch, started UTM VM and "
                       "detached background work (files and sessions kept; shells run on); safe: new starts locked at "
                       "once, each stops at the end of its turn, forced after `stopall_grace_min` (5); nothing starts "
                       "until `restart-all`")
    p.add_argument("--yes", action="store_true", help="required: yes, stop all")
    p.add_argument("--now", action="store_true", help="stop everything at once (also cuts a safe stop's wait)")
    p.add_argument("--dry-run", action="store_true", help="print what it would stop; change nothing")
    p.set_defaults(fn=cmd_stop_all)
    p = sub.add_parser("restart-all", help="clear Stop all's lock, start what it stopped, then recorded panes not "
                       "running and jobs a restart lost (one at a time, memory guard only)")
    p.add_argument("--dry-run", action="store_true", help="print what it would start; change nothing")
    p.add_argument("--adopt", nargs="+", default=[], metavar="PLAN",
                   help="then hand each orphan plan to an orchestrator, as the board does (only plans `plan orphans` "
                        "lists; others refused with the reason)")
    p.set_defaults(fn=cmd_restart_all)


def _lines(head, got):
    out = []
    for kind in stopall.KINDS:
        for x in got.get(kind) or []:
            if kind == "merge" and "queued" in x:        # a runner Restart all starts, no batch yet
                out.append(f"{head} the merge runner of queue {x.get('queue')}: {x.get('repo') or '?'}, "
                           f"{x['queued']} queued")
                continue
            if kind == "bg":                               # detached background work: what it runs
                out.append(f"{head} {x.get('what') or x}")
                continue
            out.append(f"{head} {kind[:-1] if kind != 'merge' else 'merge batch'}: "
                       + (x if isinstance(x, str) else ", ".join(f"{k} {v}" for k, v in x.items() if v is not None)))
    return out


@store_door_switch.brake()         # also around the last question, `stopall.line`
def cmd_stop_all(args):
    orchestrator.refuse_inside_worker()
    if not args.yes:
        raise UsageError("stop-all stops every job, Claude Code / Eureka pane, merge batch and lab VM: add --yes")
    res = stopall.stop_all("cli", dry_run=args.dry_run, mode="now" if args.now else "safe")
    lines = _lines("would stop" if args.dry_run else "stopped", res["stopped"]) or ["nothing runs"]
    if args.dry_run and res.get("busy"):
        lines.append(f"a safe stop waits up to {res.get('grace_min', 5):g} min for:")
    s = res.get("stopping") or {}
    if s:
        lines.append(f"stopping: {len(s.get('running') or [])} still running, each stopped at the end of its turn; "
                     f"forced at {(s.get('deadline') or '?')[11:16]} (`ccbridge stop-all --yes --now` cuts the wait)")
    lines += [f"  {r['what']}: {r['why']}" for r in (res.get("busy") if args.dry_run else s.get("running")) or []]
    lines += [f"{x.get('what')}: {x.get('why')}" for x in res.get("notrec") or []]     # never stopped (launchlog)
    lines += [f"error: {e}" for e in res["errors"]] + [f"warning: {w}" for w in res.get("warnings") or []]
    if not args.dry_run:
        lines.append(stopall.line() or "")
    print("\n".join(x for x in lines if x))
    return 1 if res["errors"] else 0


def cmd_restart_all(args):
    orchestrator.refuse_inside_worker()
    res = stopall.restart_all("cli", dry_run=args.dry_run)
    lines = _lines("would start" if args.dry_run else "started", res["started"]) or ["nothing to start"]
    if res.get("cancelled"):
        lines.insert(0, "the safe Stop all under way was cancelled: what it had not stopped yet runs on")
    lines += [f"skipped {s['what']}: {s['why']}" for s in res["skipped"]]
    lines += [f"error: {e}" for e in res["errors"]] + [f"warning: {w}" for w in res.get("warnings") or []]
    failed, refused = bool(res["errors"]), False
    if args.adopt:
        out, bad, refused = adopt(args.adopt, "cli", dry_run=args.dry_run)
        lines += out
        failed = failed or bad
    print("\n".join(lines))
    return 1 if failed else 2 if refused else 0


def adopt(plans, by, *, dry_run=False):
    """After a restart: `orch_handoff.handoff` for each plan `orch_handoff.orphans()` lists now (the restart may have
    brought an owner back); the others are refused with the reason. -> (lines, a handoff failed, one refused)."""
    from . import orch_handoff
    listed = {o.get("plan") for o in orch_handoff.orphans()}
    lines, bad, refused = [], False, False
    for plan in dict.fromkeys(plans):
        if plan not in listed:
            lines.append(f"refused adopt {plan}: not an orphan plan (`ccbridge plan orphans` does not list it)")
            refused = True
            continue
        try:
            r = orch_handoff.handoff(plan, by, dry_run=dry_run, after_restart=True)
        except Exception as e:  # noqa: BLE001 - one plan failing never keeps the others from their handoff
            r = {"plan": plan, "ok": False, "why": f"{type(e).__name__}: {e}"}
        where = f" to {r['repo']} pane {r['pane']}" if r.get("pane") is not None else ""
        lines.append(f"{'would hand off' if dry_run else 'handed off'} plan {plan}{where}: {r.get('why') or 'ok'}"
                     if r.get("ok") else f"error: adopt {plan}: {r.get('why') or 'handoff failed'}")
        bad = bad or not r.get("ok")
    return lines, bad, refused
