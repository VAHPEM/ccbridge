# -*- coding: utf-8 -*-
"""Reviews whose findings the scenario writes: for the scenarios of the part `merge`. The reviewer is a stand-in that waits; `back` puts the two files
of docs/core/spec/merge.md ("Owns") where a reviewer writes them, and lets it end."""
import json

from batches import folder
from world import until

FAULT = 'echo "DEFECT it is there"'
SOUND = 'echo "FIXED it is not there"'
CRASH = "echo nobody knows; exit 3"


def of(w, t):
    """The reviews of this task, oldest first."""
    return [r for r, d in w.tasks().items() if d.get("review_of") == t]


def begin(w, t, *options):
    """A review made by hand, at its work -> its id."""
    before = of(w, t)
    w.cc("review", "new", t, "--model", "opus", "--model-why", "a stand-in answers", *options)
    r, = [x for x in of(w, t) if x not in before]
    w.working(r)
    return r


def finding(n, demo, severity="high"):
    return {"id": f"F{n}", "severity": severity, "title": f"fault number {n}", "where": "a.py:1", "demo": f"F{n}_demo.sh", "tests": [], "script": demo}


def back(w, r, *found, text=None):
    """The reviewer writes these findings (`text`: that instead of the list) and ends."""
    at = folder(w, r) + "/review"
    w.write(at + "/SUMMARY.md", "what the reviewer read\n")
    for f in found:
        w.write(f"{at}/{f['id']}.md", "why it is a fault\n")
        w.write(f"{at}/{f['demo']}", "#!/bin/sh\n" + f["script"] + "\n")
        w.path(f"{at}/{f['demo']}").chmod(0o755)
    said = [{k: v for k, v in f.items() if k != "script"} for f in found]
    w.write(at + "/findings.json", json.dumps(said) if text is None else text)
    w.let_go(r)
    w.ended(r)


def apply(w, t, r, *options, code=None):
    done = w.cc("review", "apply", t, "--review", r, *options, code=code)
    return done.out + done.err


def started(w, t, n):
    until(lambda: len(of(w, t)) >= n, f"review {n} of the task is made")
