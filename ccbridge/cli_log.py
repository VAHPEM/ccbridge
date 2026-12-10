# -*- coding: utf-8 -*-
"""CLI: `ccbridge log` (stream "Claude" of the board's Log tab, logs.py). The one command a worker may run:
it calls no `refuse_inside_worker()`, writes only under `<CCBRIDGE_HOME>/logs/`, and `by` is ccbridge's own.
With config `log_lint` (default on) a line naming an internal id (`logs.lint`) is refused: Ve reads these lines."""
from . import config, logs
from .cli_base import UsageError


def cmd_log(args):
    message = " ".join(args.message)
    cfg = config.load()
    if cfg.get("log_lint", config.DEFAULTS.get("log_lint", True)) is not False:
        bad = logs.lint(message)
        if bad:
            raise UsageError(f"refused: the line names the internal id {bad!r}; write for a reader who knows no "
                             "internal ids: say in plain English what happened and why it matters")
    try:
        path = logs.write(message, repo=args.repo, level=args.level, source=args.source, cfg=cfg,
                          kind=getattr(args, "kind", "progress"))
    except logs.LogError as e:
        raise UsageError(str(e))
    except OSError as e:
        raise UsageError(f"cannot write the log ({e.strerror or e}: {logs.root()}). In a --mast task this is by design: "
                         "its sandbox denies writes there; carry on without it")
    if args.verbose:
        print(f"logged to {path}")
    return 0


def add_parser(sub):
    p = sub.add_parser("log", help="append one line to the board's Log tab (stream Claude) in plain English for a "
                       "reader who knows no internal ids: what happened and why it matters (a merge, a decision with "
                       "its reason, a problem and what was tried); never secrets or raw sample text. Workers may run it")
    p.add_argument("--repo", metavar="PATH", help="the repo (default: the git top level of the cwd; a worktree "
                   "maps to its main repo)")
    p.add_argument("--level", choices=logs.LEVELS, default="info")
    p.add_argument("--kind", choices=logs.KINDS, default="progress", help="what the line is (default: progress, "
                   "hidden in the Log tab's default view; merge, decision, problem, milestone, needs-ve are shown)")
    p.add_argument("--source", default="claude", metavar="NAME", help="what wrote it (default: claude)")
    p.add_argument("-v", "--verbose", action="store_true", help="print the day file's path")
    p.add_argument("message", nargs="+", metavar="MESSAGE", help=f"the line: one sentence, at most {logs.MSG_CHARS} "
                   "characters (longer is refused)")
    p.set_defaults(fn=cmd_log)
    return p
