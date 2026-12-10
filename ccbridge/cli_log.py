# -*- coding: utf-8 -*-
"""CLI: `ccbridge log` (stream "Claude" of the board's Log tab, logs.py). The one command a worker may run:
it calls no `refuse_inside_worker()`, writes only under `<CCBRIDGE_HOME>/logs/`, and `by` is ccbridge's own."""
from . import logs
from .cli_base import UsageError


def cmd_log(args):
    try:
        path = logs.write(" ".join(args.message), repo=args.repo, level=args.level, source=args.source)
    except logs.LogError as e:
        raise UsageError(str(e))
    except OSError as e:
        raise UsageError(f"cannot write the log ({e.strerror or e}: {logs.root()}). In a --mast task this is by design: "
                         "its sandbox denies writes there; carry on without it")
    if args.verbose:
        print(f"logged to {path}")
    return 0


def add_parser(sub):
    p = sub.add_parser("log", help="append one line to the board's Log tab (stream Claude): a decision with its "
                       "reason, a measurement, a failure and what was tried; never secrets or raw sample text. "
                       "Workers may run it")
    p.add_argument("--repo", metavar="PATH", help="the repo (default: the git top level of the cwd; a worktree "
                   "maps to its main repo)")
    p.add_argument("--level", choices=logs.LEVELS, default="info")
    p.add_argument("--source", default="claude", metavar="NAME", help="what wrote it (default: claude)")
    p.add_argument("-v", "--verbose", action="store_true", help="print the day file's path")
    p.add_argument("message", nargs="+", metavar="MESSAGE", help=f"the line: one sentence, at most {logs.MSG_CHARS} "
                   "characters (longer is refused)")
    p.set_defaults(fn=cmd_log)
    return p
