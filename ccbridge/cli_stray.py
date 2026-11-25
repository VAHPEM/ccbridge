# -*- coding: utf-8 -*-
"""CLI: `stray list` / `stray ack` — the processes left after a job ended (pol-rev5 F4, `jobstray`): started while a
job ran, outside its dir, so not killed. One line per process (pid + start time) with the jobs it overlapped and
whether a job's kill tag ties it to one; `ack` marks a person's own processes (stored by pid + start time in
`~/.ccbridge/stray_ack.json`) so they are no longer warned about while they live."""
from . import jobstray, orchestrator
from .cli_base import UsageError


def _listing():
    entries = jobstray.attribute(jobstray.leftovers())
    acked, problem = jobstray.acks()
    return entries, acked, problem


def stray_rows(row):
    """`doctor`'s rows: one WARN with one line per process not acknowledged, one INFO for the acknowledged."""
    entries, acked, problem = _listing()
    if problem:
        row("WARN", "stray ack file", problem)
    left = jobstray.unacked(entries, acked)
    if left:
        row("WARN", "processes left after a job ended", f"{len(left)} (not killed: outside the job's dir; kill them "
            "if they are not yours, `ccbridge stray ack PID...` if they are):\n     "
            + "\n     ".join(jobstray.entry_line(e) for e in left))
    mine = len(entries) - len(left)
    if mine:
        row("INFO", "processes left after a job ended", f"{mine} acknowledged as yours (`ccbridge stray list --all`)")


def cmd_stray(args):
    if args.op == "list":
        entries, acked, problem = _listing()
        if problem:
            print(f"note: {problem}")
        shown = [e for e in entries if args.all or (e["pid"], e["start"]) not in acked]
        for e in shown:
            print(jobstray.entry_line(e, (e["pid"], e["start"]) in acked))
        hidden = len(entries) - len(shown)
        if not shown:
            print("no process left after a job ended" + (f" ({hidden} acknowledged: --all shows them)" if hidden
                                                          else ""))
        elif hidden:
            print(f"({hidden} acknowledged not shown: --all shows them)")
        return 0
    orchestrator.refuse_inside_worker()     # it silences a warning meant for Ve: never the worker's call
    if not args.pids and not args.all:
        raise UsageError("stray ack: give PID... or --all")
    ok, refused = jobstray.acknowledge(args.pids, every=args.all, force=args.force)
    for e in ok:
        print("acknowledged: " + jobstray.entry_line(e))
    for pid, why in refused:
        print(f"not acknowledged: pid {pid}: {why}")
    return 1 if refused and not ok else 0
