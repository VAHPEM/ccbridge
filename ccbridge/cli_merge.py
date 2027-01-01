# -*- coding: utf-8 -*-
"""CLI: `merge enqueue <task> [--trailer T ...] [--message M]`, `merge dequeue <task> [--why W]`,
`merge hold <task> --why W | --clear`, `merge status [--repo R] [--log]` (the merge queue) and `merge shadow` (`next_step` = `shadow`);
`task join-main <task>` (`joinmerge`); `verify-all <task> [--show]` (`merge_checks`)."""
from . import brief, config, orchestrator, store_public, tasks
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
    text = store_public.merges(args.repo, args.log) or orchestrator.merge_status(args.repo, args.log)
    print(brief.merge_status(text) if not args.log and brief.on(args) else text)
    return 0


def cmd_merge_hold(args):
    print("\n".join(orchestrator.merge_hold(tasks.resolve(args.task), why=args.why, clear=args.clear)))
    return 0


def cmd_merge_shadow(_args):
    print(orchestrator.merge_shadow())
    return 0


def cmd_verify_all(args):
    lines, ok = orchestrator.verify_all(config.load(), tasks.resolve(args.task), run=not args.show)
    print("\n".join(lines))
    return 0 if ok else 1


def cmd_task_join_main(args):
    print("\n".join(orchestrator.join_main(tasks.resolve(args.task), config.load(), note=args.note, window=not args.no_window)))
    return 0


def add_join(tsub):
    p = tsub.add_parser("join-main", help="main moved: commit the task's work on its branch, merge main into its worktree (staged), and start "
                        "its worker only on a conflict; then `merge enqueue`")
    p.add_argument("task")
    p.add_argument("--note", help="more for the worker, after the files in conflict")
    p.add_argument("--no-window", action="store_true", help="accepted, does nothing")
    p.set_defaults(fn=cmd_task_join_main)


def add_parser(sub):
    p = sub.add_parser("verify-all", help="before a merge: run every check of the task again in its worktree, one result each, and say what "
                       "is left to read yourself; `merge enqueue` needs it green for the work as it is (exit 1: it blocks the merge)")
    p.add_argument("task")
    p.add_argument("--show", action="store_true", help="run nothing: the last results, and whether they still count")
    p.set_defaults(fn=cmd_verify_all)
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
    q.add_argument("--full", action="store_true", help="the whole output")
    q.set_defaults(fn=cmd_merge_status)
