# -*- coding: utf-8 -*-
"""When a Claude Code pane compacts its conversation: config `pane_autocompact` -> `--autocompact <tokens>`.

The value is Claude Code's window, not the point: it compacts about 33,000 tokens below it (28 automatic compactions of
panes, window 400,000: at 365,000 to 370,000; Claude Code 2.1.358). "183k" gives about 150,000; "auto" leaves the choice
to Claude Code. Panes 1-6 (`termlaunch`) and Eureka's (`eureka_launch`), new and resumed; never a shell, a worker or a job."""
import os
import re
import signal
import subprocess
import tempfile
import threading
import time

from . import config

FLAG = "--autocompact"
AUTO = "auto"
MIN = 100_000                           # Claude Code refuses less
HELP_TIMEOUT = 15                       # seconds
_KNOWS = {}                             # program file (path, inode, size, mtime) -> does its `--help` name FLAG
_FAILED = {}                            # the same -> when its last question without an answer ended (monotonic)
_LOCK = threading.Lock()                # several panes that start together ask once and share the outcome


def check_config(cfg):
    v = cfg["pane_autocompact"]
    text = "" if isinstance(v, bool) or not isinstance(v, (int, str)) else str(v)
    m = re.fullmatch(r"([0-9]{1,9})(k?)", text)
    if text != AUTO and not (m and int(m[1]) * (1000 if m[2] else 1) >= MIN):
        raise SystemExit('ccbridge: pane_autocompact must be "auto", or a whole number of tokens or <n>k, at least 100k')


def _asked(program):
    """Does the program's `--help` name FLAG? None: no answer. Its output goes to a file: a child it leaves behind
    cannot hold a pipe open. Out of time: it ends with its whole process group."""
    from . import termlaunch
    try:
        with tempfile.TemporaryFile() as out:
            p = subprocess.Popen([program, "--help"], env=termlaunch.pane_env()[0], stdin=subprocess.DEVNULL, stdout=out,
                                 stderr=subprocess.DEVNULL, start_new_session=True)
            try:
                p.wait(HELP_TIMEOUT)
            finally:
                if p.returncode is None:        # not reaped yet, so its pid still names this group
                    os.killpg(p.pid, signal.SIGKILL)
                    p.wait()
            out.seek(0)
            text = out.read().decode("utf-8", "replace")
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return bool(re.search(rf"(?<![\w-]){FLAG}(?![\w-])", text)) if p.returncode == 0 else None


def known(program):
    """Does this Claude Code know FLAG (an older one ends at once on an unknown option: a dead pane)? The answer is kept
    for this program file as long as this process lives; an update is asked again. No answer counts only for the calls that waited meanwhile; a later one asks again."""
    began = time.monotonic()
    try:
        path = os.path.realpath(program)
        st = os.stat(path)
    except (OSError, ValueError):
        return False
    key = (path, st.st_ino, st.st_size, st.st_mtime_ns)
    with _LOCK:
        if key not in _KNOWS:
            if began < _FAILED.get(key, began):
                return False
            answer = _asked(program)
            if answer is None:
                _FAILED[key] = time.monotonic()
                return False
            _KNOWS[key] = answer
        return _KNOWS[key]


def pane_args(program, cfg=None):
    """What a pane's command line gets for its Claude Code `program`: [FLAG, value] or []."""
    value = str((config.load() if cfg is None else cfg)["pane_autocompact"])
    return [FLAG, value] if value != AUTO and known(program) else []
