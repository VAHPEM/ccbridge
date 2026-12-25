# -*- coding: utf-8 -*-
"""CLI: `merge enqueue <task> [--trailer T ...] [--message M]`, `merge dequeue <task> [--why W]` and `merge status [--repo R]` (the merge queue)."""
from . import config, orchestrator, tasks
from .cli_base import read_text_arg


def cmd_merge_enqueue(args):
    cfg = config.load()
    t = tasks.resolve(args.task)
    msg = read_text_arg(args.message_file, "message") if args.message_file else args.message
    print("\n".join(orchestrator.merge_enqueue(t, cfg, trailers=args.trailer, message=msg)))
    return 0


def cmd_merge_dequeue(args):
    print("\n".join(orchestrator.merge_dequeue(tasks.resolve(args.task), why=args.why)))
    return 0


def cmd_merge_status(args):
    print(orchestrator.merge_status(args.repo))
    return 0


def add_parser(sub):
    p = sub.add_parser("merge", help="the merge queue: one full suite per batch, then each task's finish")
    msub = p.add_subparsers(dest="merge_cmd", required=True)
    q = msub.add_parser("enqueue", help="queue a verified task: its repo's runner makes its finish commit, tests "
                        "main + that commit with the full suite, then merges it like `task finish` (events: merge_done / merge_failed / "
                        "merge_conflict in watch and tick)")
    q.add_argument("task")
    q.add_argument("--trailer", action="append", help="extra commit trailer line")
    q.add_argument("--message")
    q.add_argument("--message-file")
    q.set_defaults(fn=cmd_merge_enqueue)
    q = msub.add_parser("dequeue", help="take a queued task out again: its owner only, only while its batch has not begun")
    q.add_argument("task")
    q.add_argument("--why", help="the reason, for the queue's and the task's log")
    q.set_defaults(fn=cmd_merge_dequeue)
    q = msub.add_parser("status", help="each queue, its running batch (tasks, base, since, suite output), results")
    q.add_argument("--repo", help="only this repo (path or name)")
    q.set_defaults(fn=cmd_merge_status)
