# -*- coding: utf-8 -*-
"""Keep the Mac awake while work runs: ONE `/usr/bin/caffeinate -i -w <board pid>` child (an idle-sleep assertion; the
display may sleep) is held while a job runs or a Terminal pane lives, and released at the first round (`EVERY` s) where
nothing does. `-w` ties it to the board server, so it ends with it. Config `keep_awake` (default true). Driven by
`termnotify.start_loop`'s thread (`Round`). Standard library only."""
import os
import subprocess
import sys
import time

from .. import config, proctree

CAFFEINATE = "/usr/bin/caffeinate"
EVERY = 15.0


def busy():
    """Does a job run or a Claude pane live? A failed look counts as busy (keep awake)."""
    from .. import jobs, termidle
    try:
        return bool(jobs.active_jobs()) or bool(termidle.running_panes())
    except Exception:  # noqa: BLE001
        return True


def wanted():
    try:
        return config.load().get("keep_awake", True) is not False
    except (SystemExit, Exception):  # noqa: BLE001
        return True


class Round:
    def __init__(self, popen=subprocess.Popen, is_busy=busy, want=wanted, clock=time.monotonic, pid=os.getpid):
        self.popen, self.is_busy, self.want, self.clock, self.pid = popen, is_busy, want, clock, pid
        self.child, self.next = None, float("-inf")

    @property
    def held(self):
        return self.child is not None and self.child.poll() is None

    def release(self):
        c, self.child = self.child, None
        if c is not None and c.poll() is None:
            try:
                c.terminate()
                c.wait(timeout=3)
            except Exception as e:  # noqa: BLE001
                print(f"keepawake: {type(e).__name__}: {e}", file=sys.stderr)

    def round(self):
        """One look when due; -> True when a child is held after it. Linux has no `caffeinate`: never one."""
        if proctree._linux():
            return False
        now = self.clock()
        if now < self.next:
            return self.held
        self.next = now + EVERY
        if not (self.want() and self.is_busy()):
            self.release()
            return False
        if not self.held:
            self.child = None
            try:
                self.child = self.popen([CAFFEINATE, "-i", "-w", str(self.pid())], stdin=subprocess.DEVNULL,
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError as e:
                print(f"keepawake: {e}", file=sys.stderr)
        return self.held
