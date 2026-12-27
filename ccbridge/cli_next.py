# -*- coding: utf-8 -*-
"""CLI side of the rules that start the next step (`next_step`): `task new --review-focus` / `--hold-merge`, and `hand`:
every writing command on a task holds the rules off it while it runs."""
import contextlib

from . import next_step, tasks
from .cli_base import UsageError, read_text_arg

# (command, subcommand or None): the commands that change or start something of `args.task`
BY_HAND = {("review", "new"), ("review", "apply"), ("review", "skip"), ("merge", "enqueue"), ("merge", "hold"), ("problem", "add"),
           ("problem", "set-verify"), ("answer", None), ("verify", None), ("accept", None), ("reject", None),
           ("reopen", None), ("lead", None), ("pick", None), ("task", "continue"), ("task", "finish"),
           ("task", "abandon"), ("task", "hold"), ("task", "ask-ve"), ("task", "round"), ("task", "join-main"),
           ("plan", "propose"), ("plan", "done")}


def add_args(p):
    p.add_argument("--review-focus", metavar="TEXT", help="what its reviewers hunt for, when a review starts by itself")
    p.add_argument("--review-focus-file", metavar="F", help="the focus from a file ('-' = stdin)")
    p.add_argument("--hold-merge", metavar="REASON", help="no rule merges it (it must not reach main, or waits for another task); "
                   "`merge hold <task> --clear` ends that")
    return p


def fields(args):
    """`task new`'s extra task.json fields."""
    text, path = (getattr(args, k, None) for k in ("review_focus", "review_focus_file"))
    if text and path:
        raise UsageError("give --review-focus or --review-focus-file, not both")
    focus = (read_text_arg(path, "review focus") if path else text or "").strip()
    held = getattr(args, "hold_merge", None)
    if held is not None and not held.split():
        raise UsageError("--hold-merge needs the reason")
    return dict({"review_focus": focus} if focus else {}, **({"hold_merge": " ".join(held.split())} if held else {}))


def hand(args):
    cmd = getattr(args, "command", None)
    sub = getattr(args, f"{cmd}_cmd", None) if cmd in ("review", "merge", "problem", "task", "plan") else None
    ref = getattr(args, "plan" if (cmd, sub) == ("plan", "done") else "task", None)
    if (cmd, sub) not in BY_HAND or not isinstance(ref, str):
        return contextlib.nullcontext()
    try:
        return next_step.by_hand(tasks.resolve(ref), " ".join(x for x in (cmd, sub) if x))
    except LookupError:         # the command itself says so
        return contextlib.nullcontext()
