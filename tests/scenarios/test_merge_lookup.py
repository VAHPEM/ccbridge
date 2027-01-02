# -*- coding: utf-8 -*-
"""When an approval is looked up, and what cannot be looked up (docs/core/spec/merge.md, MERGE-45 and 46)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import world  # noqa: E402
from batches import ready, rev, suite, told  # noqa: E402
from clicks import CLICKS, approve, content, head, parked  # noqa: E402
from marks import checks  # noqa: E402
from merges import GATES, Gate, landed, runner  # noqa: E402
from world import HOME, until  # noqa: E402


def lands(w, title):
    until(lambda: w.tick() and landed(w, title), f"{title} lands after the click")


@checks("MERGE-45")
def test_approvals_switched_on_during_the_tests_take_the_risky_entry_out():
    with world.World(config=dict(CLICKS, approvals={})) as w:
        suite(w)
        first, t, other = ready(w, "First"), ready(w, "Alpha", **{"risky/a.txt": "mine\n"}), ready(w, "Good")
        held, gate = Gate(w, "First"), Gate(w, "Alpha")
        w.cc("merge", "enqueue", first)
        until(held.runs, "the first batch is at its tests")
        w.cc("merge", "enqueue", t)
        w.cc("merge", "enqueue", other)
        held.answer(0)
        until(gate.runs, "both are at their tests")
        w.settings(approvals={"repo": True})
        gate.answer(0)
        until(lambda: landed(w, "Good"), "the other one lands")
        parked(w, t)
        assert content(w, "risky/a.txt") is None and not landed(w, "Alpha"), "main has work that nobody approved"


# A git that cannot read what a commit changes, as with a damaged repository, as soon as the scenario says so.
GIT = f"""#!/bin/sh
if [ -e {GATES}/damaged ]; then
  for a in "$@"; do case "$a" in diff|diff-tree) echo "fatal: unable to read tree" >&2; exit 128;; esac; done
fi
exec /usr/bin/git "$@"
"""


@checks("MERGE-46")
def test_what_cannot_be_looked_up_is_no_approval():
    with world.World(config=CLICKS) as w:
        suite(w)
        before = rev(w)
        t = ready(w, "Alpha", **{"risky/a.txt": "mine\n"})
        gate = Gate(w, "Alpha")
        w.cc("merge", "enqueue", t)
        approve(w, t)
        until(lambda: w.tick() and gate.runs(), "its tests run after the click")
        version = head(w, t)
        w.store_away()
        gate.answer(0)
        said = w.cc("approval", "check", f"merge:{t}", version, code=2)
        assert said.err.strip() and rev(w) == before, "main moved while nobody could tell of an approval"
        w.store_back()
        lands(w, "Alpha")


@checks("MERGE-46")
def test_with_only_the_approvals_unreadable_the_entry_waits():
    """Everything else of the store answers, so nothing but the question for the approval can hold the merge."""
    with world.World(config=CLICKS) as w:
        suite(w)
        before = rev(w)
        t = ready(w, "Alpha", **{"risky/a.txt": "mine\n"})
        gate = Gate(w, "Alpha")
        w.cc("merge", "enqueue", t)
        approve(w, t)
        until(lambda: w.tick() and gate.runs(), "its tests run after the click")
        w.sql("ALTER TABLE approvals RENAME TO approvals_gone")
        gate.answer(0)
        until(lambda: not runner(w), "the worker ends")
        assert rev(w) == before, "main moved while nobody could tell of an approval"
        w.sql("ALTER TABLE approvals_gone RENAME TO approvals")
        lands(w, "Alpha")


@checks("MERGE-46")
def test_a_change_that_cannot_be_read_is_refused():
    with world.World(config=CLICKS) as w:
        suite(w)
        first, t = ready(w, "First"), ready(w, "Alpha", **{"risky/a.txt": "mine\n"})
        gate = Gate(w, "First")
        w.path(w.write(HOME + "/bin/git", GIT)).chmod(0o755)
        w.cc("merge", "enqueue", first)
        until(gate.runs, "the first batch is at its tests")
        w.cc("merge", "enqueue", t)
        w.write(GATES + "/damaged", "")
        gate.answer(0)
        until(lambda: told(w, t), "the entry has a result")
        until(lambda: not runner(w), "the worker ends")
        assert "refused" in told(w, t)[-1] and "cannot be told" in told(w, t)[-1], told(w, t)
        assert content(w, "risky/a.txt") is None
