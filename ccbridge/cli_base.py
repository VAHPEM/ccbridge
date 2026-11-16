# -*- coding: utf-8 -*-
"""Shared by the CLI modules: UsageError, EXIT_RUNNING, reading briefs and text arguments, finding claude,
waiting for a job."""
import os
import shutil
import sys
import time
from pathlib import Path

from . import config, jobs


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
            return line[:70]
    return fallback


def check_mode(mode):
    if mode and mode not in config.PERMISSION_MODES:
        raise UsageError(f"--permission-mode must be one of {', '.join(config.PERMISSION_MODES)}")
    return mode


def wait_for(job, timeout, interval=3.0):
    deadline = time.time() + max(0.0, timeout)
    while job.status() in jobs.ACTIVE and time.time() < deadline:
        time.sleep(max(0.1, min(interval, deadline - time.time())))
    return job.status()
