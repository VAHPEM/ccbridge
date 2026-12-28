#!/usr/bin/python3
# -*- coding: utf-8 -*-
"""The trial's stand-in for Claude Code (installed under its name in the machine): writes down who runs it, then is `tests/fake_claude.py`. Without a
prompt it is a pane's: it stays until it is ended."""
import runpy
import sys
import time

LIB = "/usr/local/lib/trial"
sys.path.insert(0, LIB)
import witness  # noqa: E402

witness.note("job" if "-p" in sys.argv else "pane")
if "-p" not in sys.argv:
    print("stand-in: ready", flush=True)
    while True:
        time.sleep(1)
sys.argv[0] = f"{LIB}/fake_claude.py"
runpy.run_path(sys.argv[0], run_name="__main__")
