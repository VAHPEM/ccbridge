#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""The stand-in for the agent of a pane: it runs the shell scripts a scenario lays into the folder `orders` beside its signs (`panes.py`), one
after the other, as a child of its own, so that what they call comes from inside the pane. Called for anything but a pane (with `-p` or
`--version`) it is `tests/fake_claude.py`. Standard library only."""
import os
import subprocess
import sys
import time

ORDERS = os.environ.get("SCENARIO_ORDERS", "/mnt/w/repo/.orders")


def main(argv):
    if {"-p", "--print", "--version", "-v"} & set(argv) or not os.isatty(0):
        other = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fake_claude.py")
        os.execv(sys.executable, [sys.executable, other, *argv])
    os.makedirs(ORDERS, exist_ok=True)
    with open(f"{ORDERS}/began", "a", encoding="utf-8") as fh:
        fh.write(f"{os.getpid()} {' '.join(argv)[:200]!r}\n")
    while True:
        for name in sorted(n for n in os.listdir(ORDERS) if n.endswith(".sh")):
            path = f"{ORDERS}/{name}"
            os.rename(path, path + ".now")
            r = subprocess.run(["/bin/sh", path + ".now"], stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace")
            with open(path + ".tmp", "w", encoding="utf-8") as fh:
                fh.write(f"{r.returncode}\n{r.stdout}{r.stderr}")
            os.rename(path + ".tmp", path + ".done")
        time.sleep(0.05)


if __name__ == "__main__":
    main(sys.argv[1:])
