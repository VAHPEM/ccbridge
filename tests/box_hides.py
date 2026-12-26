# -*- coding: utf-8 -*-
"""Tests that skip because the merge suite's box hides the user's systemd or Docker (`ccbridge/box.py`): counted, and run after the merge.

`why(reason)` marks a reason when this process is in a box, so the skips can be counted (`tests/run_parallel.py`, `conftest.py`: the line
"skipped because of the box: N", which `ccbridge/mergeq_outside.py` reads). `check(report)`, from conftest.py: such a test whose file is not in
`tests/OUTSIDE_BOX` fails, because then nothing would run it. A reason that speaks of systemd or Docker counts in a box also without the mark."""
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
MARK = "[hidden by the box]"
LINE = "skipped because of the box: {}"
SPEAKS = re.compile(r"\b(?:docker|systemd|user manager|user bus|podman)\b", re.I)


def inside():
    from ccbridge import store_public
    return store_public.in_box()


def why(reason):
    """`reason` for a skip; "" stays "" (nothing is missing)."""
    return f"{reason} {MARK}" if reason and inside() else reason


def listed(path=None):
    from ccbridge import mergeq_outside
    with open(path or os.path.join(HERE, "OUTSIDE_BOX"), encoding="utf-8") as fh:
        return mergeq_outside.listed(fh.read())


def check(report, files=None, boxed=None):
    """A skipped `report` (of a test, or of a file's collection) in a box that hides something from it: marked; failed when its file is not listed."""
    if report.outcome != "skipped" or hasattr(report, "wasxfail") or not isinstance(report.longrepr, tuple):
        return
    path, line, reason = report.longrepr
    if MARK not in reason and not SPEAKS.search(reason) or not (inside() if boxed is None else boxed):
        return
    if report.nodeid.split("::")[0] in (listed() if files is None else files):
        report.longrepr = (path, line, reason if MARK in reason else f"{reason} {MARK}")
    else:
        report.outcome = "failed"
        report.longrepr = (f"{report.nodeid} skips because of the box ({reason}), and its file is not in tests/OUTSIDE_BOX: nothing would run it")


def summary(terminalreporter):
    n = sum(MARK in str(getattr(r, "longrepr", "")) for r in terminalreporter.stats.get("skipped", ()))
    if n or inside():           # 0 is said too: `merge status` shows the number of the last suite
        terminalreporter.write_line(LINE.format(n))
