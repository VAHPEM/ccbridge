# -*- coding: utf-8 -*-
"""CLI: `ccbridge log` (logs.py). One of the three commands a worker may run (the others: `ccbridge read`, `ccbridge find`): it calls no `refuse_inside_worker()` for a line, writes only
under `<CCBRIDGE_HOME>/logs/`, and whose line it is, ccbridge finds out itself.

    store=off   a needs-ve or milestone line goes to the day file `ccbridge overview` reads; the other kinds have no reader: not written
    store=on    a worker's line is its job's `now` (one, replaced); any other is an event and must name its kind
    --about ID  the plan or task the line is about: a full id or a short name (P3, P3.T2). It is no part of the message
    --kind idea [--file PATH]   a worker's idea outside its task (`jobsays`): its orchestrator sees it with the job's end
    --kind handoff [--show]     how a worker's session ends (`jobhand`): the form as JSON on standard input
    --done ID   Ve did what the needs-ve line ID asked for (store=on; refused inside a worker). A line about a plan or task: only the
                person it belongs to; one that names neither: both

With config `log_lint` (default on) a line naming an internal id (`logs.lint`) is refused: Ve reads these lines."""
import os
import sys

from . import config, corehome, jobhand, jobsays, logs, names, orch_base, tasks
from .cli_base import UsageError

SAID = tuple(k for k in logs.KINDS if k != "progress")
HANDOFF = "handoff"     # how a worker's session ends (`jobhand`)
IDEA = "idea"           # no line for Ve: a worker's idea for its orchestrator (`jobsays`)


def cmd_log(args):
    message, cfg = " ".join(args.message), config.load()
    if args.done is not None:
        return _done(args, message, cfg)
    if args.kind == IDEA:
        return _idea(args, message)
    if args.kind == HANDOFF:
        return _handoff(args, message)
    if getattr(args, "show", False):
        raise UsageError("--show goes with --kind handoff")
    if getattr(args, "file", None) is not None:
        raise UsageError("--file goes with --kind idea")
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


def _handoff(args, message):
    """A worker's handoff from standard input into its job's inbox, or (`--show`) those of this job's sessions so far."""
    if message or args.about is not None or args.repo or args.file is not None:
        raise UsageError("--kind handoff takes only its JSON on standard input, or --show")
    job = logs.identity()[1] or jobsays.boxed()
    if not job:
        raise UsageError("--kind handoff is for a worker inside a job")
    if getattr(args, "show", False):
        print("\n".join(jobhand.so_far(job, os.environ.get("CLAUDE_CODE_SESSION_ID"))))
        return 0
    try:
        jobhand.put(job, sys.stdin.read(jobhand.MAX_BYTES), os.environ.get("CLAUDE_CODE_SESSION_ID"))
    except logs.LogError as e:
        raise UsageError(str(e))
    except OSError as e:
        raise UsageError(f"cannot keep the handoff ({e.strerror or e}); in a --mast task this is by design: put it in a note")
    print("handoff kept for this session; sent again, it replaces this one")
    return 0


def _idea(args, message):
    """A worker's idea: into its job's inbox; the runner takes it at the job's end. It starts and changes nothing."""
    if args.about is not None or args.repo:
        raise UsageError("--kind idea: it belongs to this job's task, no --about and no --repo")
    job = logs.identity()[1] or jobsays.boxed()
    if not job:
        raise UsageError("--kind idea is for a worker inside a job; an orchestrator parks one with `ccbridge idea park`")
    try:
        k = jobsays.put_idea(job, message, args.file)
    except logs.LogError as e:
        raise UsageError(str(e))
    except OSError as e:
        raise UsageError(f"cannot keep the idea ({e.strerror or e}); in a --mast task this is by design: put it in a note")
    print(f"idea {k} of at most {jobsays.IDEAS} kept: the orchestrator sees it with this job's end; go on with your task")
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
    p.add_argument("--kind", choices=(*logs.KINDS, IDEA, HANDOFF), help="what the line is; idea: a worker's idea outside its task, for its "
                   f"orchestrator, at most {jobsays.IDEA_CHARS} characters, {jobsays.IDEAS} a job; handoff: how a worker's session ends, JSON on standard input; with store=off only "
                   "needs-ve and milestone are kept (nobody reads the others), progress never is")
    p.add_argument("--file", metavar="PATH", help="with --kind idea: the file it is about")
    p.add_argument("--show", action="store_true", help="with --kind handoff: what this job's sessions have left so far")
    p.add_argument("--about", metavar="TASK", help="the plan or task the line is about (an id, or a short name: P3, P3.T2)")
    p.add_argument("--done", type=int, metavar="ID", help="Ve did what this needs-ve line asked for: close it (store=on)")
    p.add_argument("--source", default="claude", metavar="NAME", help="what wrote it (default: claude)")
    p.add_argument("-v", "--verbose", action="store_true", help="print where the line went")
    p.add_argument("message", nargs="*", metavar="MESSAGE", help=f"the line: one sentence, at most {logs.MSG_CHARS} "
                   "characters (longer is refused)")
    p.set_defaults(fn=cmd_log)
    return p
