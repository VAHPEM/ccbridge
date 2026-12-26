# -*- coding: utf-8 -*-
"""CLI: `merge enqueue <task> [--trailer T ...] [--message M]`, `merge dequeue <task> [--why W]`,
`merge hold <task> --why W | --clear`, `merge status [--repo R] [--log]` (the merge queue) and `merge shadow` (`next_step` = `shadow`)."""
from . import config, orchestrator, store_public, tasks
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
    print(store_public.merges(args.repo, args.log) or orchestrator.merge_status(args.repo, args.log))
    return 0


def cmd_merge_hold(args):
    print("\n".join(orchestrator.merge_hold(tasks.resolve(args.task), why=args.why, clear=args.clear)))
    return 0


def cmd_merge_shadow(_args):
    print(orchestrator.merge_shadow())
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
    q = msub.add_parser("hold", help="no rule merges the task until --clear (config next_step = all); by hand it still can be queued")
    q.add_argument("task")
    q.add_argument("--why", help="the reason: it must not reach main, or it waits for another task")
    q.add_argument("--clear", action="store_true")
    q.set_defaults(fn=cmd_merge_hold)
    q = msub.add_parser("shadow", help="config next_step = shadow: how often the rule and the orchestrators agreed, and each case "
                        "where they differed")
    q.set_defaults(fn=cmd_merge_shadow)
    q = msub.add_parser("status", help="each queue, its running batch (tasks, base, since, suite output), results")
    q.add_argument("--repo", help="only this repo (path or name)")
    q.add_argument("--log", action="store_true", help="the newest 200 lines of its log")
    q.set_defaults(fn=cmd_merge_status)
