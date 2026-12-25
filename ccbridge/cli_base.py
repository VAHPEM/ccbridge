# -*- coding: utf-8 -*-
"""Shared by the CLI modules: UsageError, EXIT_RUNNING, reading briefs and text arguments, finding claude,
waiting for a job."""
import os
import shutil
import sys
import time
from pathlib import Path

from . import config, jobs
from .orch_trailers import tilde


EXIT_RUNNING = 3


class UsageError(Exception):
    pass


# --- helpers ------------------------------------------------------------------------------------
def find_claude(cfg):
    c = cfg.get("claude") or ""
    if c:
        if os.sep in c or c.startswith("~"):
            return config.expand(c)
        return shutil.which(c) or c
    return shutil.which("claude") or config.expand("~/.local/bin/claude")


def _executable(path):
    return bool(path) and os.path.isfile(path) and os.access(path, os.X_OK)


def read_text_arg(value, what):
    if value == "-":
        return sys.stdin.read()
    try:
        return Path(config.expand(value)).read_text(encoding="utf-8")
    except OSError as e:
        raise UsageError(f"cannot read the {what}: {e}")


def read_brief(args):
    if getattr(args, "prompt", None):
        return args.prompt
    if args.brief:
        return read_text_arg(args.brief, "brief")
    raise UsageError("give the task with --brief FILE (or - for stdin) or --prompt TEXT")


def title_of(text, fallback):
    for line in (text or "").splitlines():
        line = line.strip().lstrip("#").strip()
        if line:
            return tilde(line)[:70]     # before the cut: a cut home path keeps the name in commit messages
    return fallback


def check_mode(mode):
    if mode and mode not in config.PERMISSION_MODES:
        raise UsageError(f"--permission-mode must be one of {', '.join(config.PERMISSION_MODES)}")
    return mode


ID_DESTS = ("task", "plan", "review", "since_review", "from_task", "blocks")   # dests naming a task or plan
NODE_DESTS = ("node", "parent", "problem", "slot", "step")      # dests naming a ledger node (P<n>)


def resolve_refs(args):
    """THE resolver of the CLI layer (`cli.main`, before any handler or gate): a short ref (`P3`, `P3.T2`,
    `ccbridge:P3`, `REQ-38.T1`, ...) in a task / plan argument becomes its dossier id (`names.resolve`); a plan step
    `S<n>` (a plan's node) / a checklist problem `C<n>` (a task's node) becomes beacon's `P<n>`. UsageError (exit 2)
    with the candidates when a name is unknown or ambiguous."""
    from . import names, tasks

    r = getattr(args, "repo", None)          # the command's own repo (`task new --repo`) before the cwd's
    r = os.path.expanduser(r) if isinstance(r, str) and r else None
    r = os.path.abspath(r) if r and os.path.isdir(r) else None

    def one(v):
        try:
            return names.resolve(v, repo=r) if isinstance(v, str) and names.is_short(v) else v
        except names.RefError as e:
            raise UsageError(str(e))
    for k in ID_DESTS:
        v = getattr(args, k, None) if (k, getattr(args, "command", "")) != ("plan", "ab") else None   # ab: a FILE
        if isinstance(v, list):
            setattr(args, k, [one(x) for x in v])
        elif isinstance(v, str):
            setattr(args, k, one(v))
    nodes = [k for k in NODE_DESTS if isinstance(getattr(args, k, None), str)
             and getattr(args, k).strip()[:1].upper() in ("S", "C") and getattr(args, k).strip()[1:2].isdigit()]
    if not nodes:
        return
    target = getattr(args, "plan", None) or getattr(args, "task", None)
    plan = getattr(args, "command", "") == "plan"
    if not plan and isinstance(target, str):
        try:
            plan = tasks.resolve(target).data.get("mode") == "plan"
        except LookupError:
            plan = False
    for k in nodes:
        v = getattr(args, k).strip()
        if v[0].upper() != ("S" if plan else "C"):
            raise UsageError(f"{v}: " + ("a plan's step is S<n> (or P<n>)" if plan
                                         else "a task's checklist problem is C<n> (or P<n>)"))
        setattr(args, k, names.step_id(v) if plan else names.check_id(v))


def wait_for(job, timeout, interval=3.0):
    deadline = time.time() + max(0.0, timeout)
    while job.status() in jobs.ACTIVE and time.time() < deadline:
        time.sleep(max(0.1, min(interval, deadline - time.time())))
    return job.status()
