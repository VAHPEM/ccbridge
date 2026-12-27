# -*- coding: utf-8 -*-
"""CLI: `ccbridge find "question" [path ...]` (find.py). The third command a worker may run (after `ccbridge log` and `ccbridge read`): it
calls no `refuse_inside_worker()`, because it only reads what the worker can read itself, and it writes nothing. LIMIT_S of wall clock for all
of it, counted from the start of this process and kept by an alarm: a wait that does not look at the clock ends, too.

Exit 0: at least one checked place. 1: `not found: <why>` and what to do next. 2: refused, or a wrong call."""
import contextlib
import os
import shutil
import signal
import subprocess
import sys
import threading
import time

from . import bootinfo, find
from .cli_base import UsageError

LIMIT_S = 19.0                  # 20 with the start of Python and the last words
MAX_QUESTION = 1000
NEXT = "next: an Explore subagent on Haiku (model haiku) with the same question"


class Over(BaseException):
    """The time is over. Not an Exception: nothing on the way takes it for a failure of its own."""


def _age():
    """Seconds since this process started; 0 where that cannot be read (macOS)."""
    try:
        with open("/proc/self/stat") as f:
            ticks = int(f.read().rpartition(")")[2].split()[19])
        return max(0.0, time.clock_gettime(time.CLOCK_BOOTTIME) - ticks / os.sysconf("SC_CLK_TCK"))
    except (OSError, ValueError, LookupError, AttributeError):
        return 0.0


def _over(_sig, _frame):
    raise Over()


def _leave(_sig, _frame):
    os.write(1, ("not found: no answer within 20 seconds; %s\n" % NEXT).encode())
    os._exit(1)


@contextlib.contextmanager
def limit(end, over=_over):
    """`over` is called at `end`, wherever the main thread waits then."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    old = signal.signal(signal.SIGALRM, over)
    signal.setitimer(signal.ITIMER_REAL, max(0.01, end - time.monotonic()))
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)


@contextlib.contextmanager
def before(args):
    """Around the gates that `cli.main` asks before any command: for `find` they have the same limit and write nothing, too (boot.json)."""
    if args.command != "find":
        yield
        return
    with limit(time.monotonic() - _age() + LIMIT_S, _leave), bootinfo.writes_nothing():
        yield


def cmd_find(args):
    began = time.monotonic() - _age()
    end = began + LIMIT_S
    question = " ".join(args.question.split())
    if not question or len(question) > MAX_QUESTION:
        raise UsageError("find: a question of 1 to %d characters" % MAX_QUESTION)
    stats, rows, why = {"requests": 0, "prompt_tokens": 0, "completion_tokens": 0}, [], ""
    try:
        with limit(end), bootinfo.writes_nothing():
            if not shutil.which("rg"):
                raise find.NotFound("`rg` (ripgrep) is not installed")
            rows = find.find(question, args.paths, os.getcwd(), end, stats)
    except find.NotFound as e:
        why = str(e)
    except (Over, subprocess.TimeoutExpired):
        why = "no answer within 20 seconds"
    print("\n".join(rows) if rows else "not found: %s; %s" % (" ".join(why.split()), NEXT))
    if args.stats:
        print("requests=%d tokens_in=%d tokens_out=%d seconds=%.1f" % (
            stats["requests"], stats["prompt_tokens"], stats["completion_tokens"], time.monotonic() - began), file=sys.stderr)
    return 0 if rows else 1


def add_parser(sub):
    p = sub.add_parser("find", help="where is ...? The local model looks through this repository; prints at most 5 lines `file:line: text`, each "
                       "checked against the file, or `not found` (exit 1), within 20 seconds. Workers may run it",
                       usage='ccbridge find "question" [path ...]')
    p.add_argument("question", help="in plain words, with the names you know")
    p.add_argument("paths", nargs="*", metavar="path", help="look only there (files or folders of this repository)")
    p.add_argument("--stats", action="store_true", help="also requests, tokens and seconds, on the standard error")
    p.set_defaults(fn=cmd_find)
    return p
