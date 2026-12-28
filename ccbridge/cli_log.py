# -*- coding: utf-8 -*-
"""CLI: `ccbridge log` (logs.py). One of the three commands a worker may run (the others: `ccbridge read`, `ccbridge find`): it calls no `refuse_inside_worker()` for a line, writes only
under `<CCBRIDGE_HOME>/logs/`, and whose line it is, ccbridge finds out itself.

    store=off   a needs-ve or milestone line goes to the day file `ccbridge overview` reads; the other kinds have no reader: not written
    store=on    a worker's line is its job's `now` (one, replaced); any other is an event and must name its kind
    --about ID  the plan or task the line is about: a full id or a short name (P3, P3.T2). It is no part of the message
    --done ID   Ve did what the needs-ve line ID asked for (store=on; refused inside a worker). A line about a plan or task: only the
                person it belongs to; one that names neither: both

With config `log_lint` (default on) a line naming an internal id (`logs.lint`) is refused: Ve reads these lines."""
import os
import sys

from . import config, corehome, logs, names, orch_base, tasks
from .cli_base import UsageError

SAID = tuple(k for k in logs.KINDS if k != "progress")


def cmd_log(args):
    message, cfg = " ".join(args.message), config.load()
    if args.done is not None:
        return _done(args, message, cfg)
    if cfg.get("log_lint", config.DEFAULTS.get("log_lint", True)) is not False:
        bad = logs.lint(message)
        if bad:
            raise UsageError(f"refused: the line names the internal id {bad!r}; write for a reader who knows no "
                             "internal ids: say in plain English what happened and why it matters")
    try:
        logs.check(message, args.level, args.source, args.kind)
        if logs.stored(cfg):
            return _store(args, message)
        about, repo = _about(args)
        path = logs.write(message, repo=repo, level=args.level, source=args.source, cfg=cfg, kind=args.kind, about=about)
    except logs.LogError as e:
        raise UsageError(str(e))
    except OSError as e:
        raise UsageError(f"cannot write the log ({e.strerror or e}: {logs.root()}). In a --mast task this is by design: "
                         "its sandbox denies writes there; carry on without it")
    if path is None:
        print(f"not written: nobody reads a {args.kind or 'progress'} line (kept: {', '.join(logs.READ)})")
    elif args.verbose:
        print(f"logged to {path}")
    return 0


def _about(args):
    """-> (the id of the plan or task `--about` names, the line's repository: `--repo`, else that one's)."""
    if args.about is None:
        return None, args.repo
    try:
        tid = names.resolve(args.about)
    except LookupError as e:
        raise UsageError(f"--about: {e}")
    its = tasks.Task(config.tasks_dir() / tid).data.get("repo")
    return tid, args.repo or (its if its and os.path.isdir(its) else None)


def _store(args, message):
    by, job = logs.identity()
    if job:
        if args.about is not None:
            raise UsageError("--about: a worker's line is what its own job does now")
        logs.set_now(job, message)
        if args.kind in SAID:
            print(f"kept only as what this job does now, until its next line: a worker's {args.kind} line reaches nobody. What only Ve can do: "
                  "beacon's ask(kind=\"need_info\"), without beacon the report's OPEN; the rest: evidence and notes")
        elif args.verbose:
            print(f"the job's line now: {message}")
        return 0
    if by == "worker":
        raise UsageError("refused: this process belongs to a worker, but to no job ccbridge knows")
    if args.kind not in SAID:
        raise UsageError(f"--kind: say what the line is, one of {', '.join(SAID)} (progress is not logged)")
    from . import store_intake
    about, repo = _about(args)
    ident = store_intake.line(message, args.kind, args.level, corehome.told(logs.resolve_repo(repo)), by, about=about)
    if args.kind == "needs-ve":
        print(f"needs-ve {ident}: when Ve has done it: ccbridge log --done {ident}")
    elif args.verbose:
        print(f"logged as event {ident}")
    for ln in store_intake.tick_lines():        # the trusted side is here anyway: what waits comes in
        print(ln, file=sys.stderr)
    return 0


def _done(args, message, cfg):
    orch_base.refuse_inside_worker()
    if message or args.kind or args.about is not None:
        raise UsageError("--done ID stands alone: no message, no --kind, no --about")
    if not logs.stored(cfg):
        raise UsageError("--done needs the store (config store is off): in the files a needs-ve line is not open or closed, "
                         "`ccbridge overview` drops it by its age")
    from . import store_intake
    try:
        text, now = store_intake.done(args.done, logs.writer())
    except logs.LogError as e:
        raise UsageError(str(e))
    print(f"{'done' if now else 'was done before'}: {text}")
    return 0


def add_parser(sub):
    p = sub.add_parser("log", help="one line for Ve in plain English, for a reader who knows no internal ids: what "
                       "happened and why it matters; never secrets or raw sample text. Workers may run it (with store=on their "
                       "line is what the job does now)")
    p.add_argument("--repo", metavar="PATH", help="the repo (default: the git top level of the cwd; a worktree "
                   "maps to its main repo)")
    p.add_argument("--level", choices=logs.LEVELS, default="info")
    p.add_argument("--kind", choices=logs.KINDS, help="what the line is; with store=off only "
                   "needs-ve and milestone are kept (nobody reads the others), progress never is")
    p.add_argument("--about", metavar="TASK", help="the plan or task the line is about (an id, or a short name: P3, P3.T2)")
    p.add_argument("--done", type=int, metavar="ID", help="Ve did what this needs-ve line asked for: close it (store=on)")
    p.add_argument("--source", default="claude", metavar="NAME", help="what wrote it (default: claude)")
    p.add_argument("-v", "--verbose", action="store_true", help="print where the line went")
    p.add_argument("message", nargs="*", metavar="MESSAGE", help=f"the line: one sentence, at most {logs.MSG_CHARS} "
                   "characters (longer is refused)")
    p.set_defaults(fn=cmd_log)
    return p
